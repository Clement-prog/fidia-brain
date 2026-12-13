"""🧪 Essai de modèle (brain-model-trial-1.0) : copie locale Git isolée, branche d'essai, data/ en lecture seule,
rapport et .patch. Tout vit sous var/tests (faux moteur, aucun appel réseau, aucun quota)."""
import contextlib
import io
import json
import os
import subprocess
import sys
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import yaml

from helpers import FAKE_ENGINE, NOON, BrainTestCase, git

from autopilot import cli, model_trial as mt, sandbox, webconsole as wc


class TrialBase(BrainTestCase):
    def setUp(self):
        super().setUp()
        self.cfg.sandboxes_root = self.tmp / "sandboxes"
        self.src = self.cfg.projects_root / "demo"
        (self.src / "tests").mkdir(parents=True)
        (self.src / "data").mkdir()
        (self.src / "data" / "reference.csv").write_text("a,b\n1,2\n")
        (self.src / "app.py").write_text("def hello():\n    return 'bonjour'\n")
        (self.src / "tests" / "test_app.py").write_text(
            "import sys, unittest\nsys.path.insert(0, '.')\nimport app\n\n"
            "class T(unittest.TestCase):\n    def test_hello(self):\n        self.assertEqual(app.hello(), 'bonjour')\n")
        git(self.src, "init", "-q", "-b", "main")
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "-m", "init")
        git(self.src, "branch", "brain/demo")
        reg = yaml.safe_load(self.cfg.registry_path.read_text())
        reg["projects"].append({"id": "demo", "title": "Démo", "path": str(self.src), "branch": "brain/demo",
                                "allowed_paths": [str(self.src)]})
        reg["projects"].append({"id": "piege", "title": "Piège", "path": str(self.protected),
                                "allowed_paths": [str(self.protected)]})
        # Moteur dont la commande accepte {model} (comme Codex) : argument ignoré par le faux moteur.
        plan = self.tmp / "plans" / "plan-fakem.json"
        plan.write_text(json.dumps([{"stdout": "rien"}]))
        self.plans["fakem"] = plan
        reg["engines"]["fakem"] = {"cmd": [sys.executable, FAKE_ENGINE, "--model", "{model}"], "model": "gpt-6.3-astra",
                                   "env": {"FAKE_PLAN": str(plan)}, "writable": [str(self.tmp / "plans")]}
        self.cfg.registry_path.write_text(yaml.safe_dump(reg, allow_unicode=True, sort_keys=False))
        self.calls_log = []

    def run_spy(self, cmd, **kw):
        self.calls_log.append({"cmd": cmd, **kw})
        return sandbox.run(cmd, **kw)

    def trial(self, steps=None, engine="fake", instructions="Ajouter un export PDF du débriefing", **kw):
        if steps is not None:
            self.set_plan(engine, steps)
        kw.setdefault("clock", lambda: NOON)
        kw.setdefault("run", self.run_spy)
        return mt.Trial(self.cfg, "demo", engine, instructions, **kw)

    def src_state(self):
        return (git(self.src, "for-each-ref", "--format=%(refname) %(objectname)"),
                git(self.src, "status", "--porcelain", "--untracked-files=all"),
                git(self.src, "rev-parse", "--abbrev-ref", "HEAD"),
                (self.src / ".git" / "config").read_text())


class NamesTest(unittest.TestCase):
    def test_branch_and_slug(self):
        self.assertEqual(mt.branch_name("gpt-6.3", "Export PDF"), "essai/gpt-6.3/export-pdf")
        self.assertEqual(mt.branch_name("Claude Opus 5.5", "Écran d'accueil — v2 !"), "essai/claude-opus-5.5/ecran-d-accueil-v2")
        self.assertEqual(mt.model_label("../../etc"), "etc")
        self.assertTrue(mt.valid_branch("essai/gpt-6.3/export-pdf"))
        self.assertFalse(mt.valid_branch("essai/a..b/x"))

    def test_summarize_tests(self):
        self.assertEqual(mt.summarize_tests("...\nRan 12 tests in 0.3s\n\nOK\n"), "12 tests, OK")
        self.assertEqual(mt.summarize_tests("Ran 3 tests in 1s\nFAILED (failures=1)"), "3 tests, échecs : failures=1")
        self.assertEqual(mt.summarize_tests("==== 4 passed, 1 failed in 0.52s ===="), "4 passed, 1 failed")


class TrialIsolationTest(TrialBase):
    def test_success_branch_patch_and_source_untouched(self):
        before = self.src_state()
        t = self.trial([{"write": {"export.py": "def pdf():\n    return b'%PDF'\n",
                                   "tests/test_export.py": "import sys, unittest\nsys.path.insert(0, '.')\nimport export\n"
                                   "class T(unittest.TestCase):\n    def test_pdf(self):\n"
                                   "        self.assertTrue(export.pdf().startswith(b'%PDF'))\n"}}],
                       engine="fakem", model="gpt-6.3", subject="export-pdf")
        rec = t.execute()
        self.assertEqual(rec["status"], "reussi", rec["notes"])
        # Copie locale sous la racine des bacs à sable, nom <projet>-<modele>-<date>.
        clone = Path(rec["clone_dir"])
        self.assertEqual(clone.parent, self.cfg.trials_root)
        self.assertTrue(clone.name.startswith("demo-gpt-6.3-20261212-"))
        self.assertTrue((clone / ".git").is_dir(), "copie complète (git clone), pas un git worktree")
        # Branche dédiée, partie de la branche du projet, sans lien vers l'origine.
        self.assertEqual(rec["branch"], "essai/gpt-6.3/export-pdf")
        self.assertEqual(git(clone, "rev-parse", "--abbrev-ref", "HEAD").strip(), "essai/gpt-6.3/export-pdf")
        self.assertEqual(rec["base_branch"], "brain/demo")
        self.assertEqual(git(clone, "remote").strip(), "")
        self.assertEqual(git(clone, "rev-list", "--count", f"{rec['base_commit']}..HEAD").strip(), "1")
        # Dépôt d'origine strictement inchangé : références, branche, fichiers, config ; aucune branche essai/.
        self.assertEqual(self.src_state(), before)
        self.assertNotIn("essai/", git(self.src, "branch", "-a"))
        self.assertFalse((self.src / "export.py").exists())
        self.assertFalse((self.src / ".git" / "worktrees").exists())
        # Objets copiés, jamais partagés (--no-hardlinks) : aucun fichier objet de l'origine n'a de second lien.
        objs = [p for p in (self.src / ".git" / "objects").rglob("*") if p.is_file()]
        self.assertTrue(objs)
        self.assertTrue(all(p.stat().st_nlink == 1 for p in objs))
        # Tests avant / après.
        self.assertTrue(rec["tests_before"]["ok"])
        self.assertEqual(rec["tests_before"]["summary"], "1 tests, OK")
        self.assertTrue(rec["tests_after"]["ok"])
        self.assertEqual(rec["tests_after"]["summary"], "2 tests, OK")
        # .patch prêt à relire puis appliquer à la main.
        patch = Path(rec["patch"])
        self.assertEqual(patch.parent, self.cfg.trials_root / "rapports" / clone.name)
        txt = patch.read_text()
        self.assertIn("Subject: [PATCH] essai gpt-6.3 : export-pdf", txt)
        self.assertIn("+++ b/export.py", txt)
        self.assertEqual({f["path"]: f["status"] for f in rec["files"]},
                         {"export.py": "nouveau", "tests/test_export.py": "nouveau"})
        subprocess.run(["git", "-C", str(self.src), "apply", "--check", str(patch)], check=True)
        self.assertEqual(self.src_state(), before, "git apply --check ne modifie rien")
        # Rapport lisible.
        rep = (patch.parent / "RAPPORT.md").read_text()
        for needle in ("# 🧪 Essai de modèle — demo · gpt-6.3", "Avant le modèle : ✅ réussis", "`export.py`",
                       "git apply --check", "Rien n'a été appliqué au projet"):
            self.assertIn(needle, rep)
        self.assertTrue((patch.parent / "moteur.log").is_file())
        self.assertIn("(avant)", (patch.parent / "tests.log").read_text())
        # Le modèle demandé a bien été passé au moteur.
        engine_call = next(c for c in self.calls_log if c["cmd"][0] == sys.executable)
        self.assertEqual(engine_call["cmd"][-1], "gpt-6.3")
        self.assertIn("Branche d'essai : essai/gpt-6.3/export-pdf", self.prompt("fakem", 0))

    def test_envelope_paths_and_guards(self):
        rec = self.trial([{"write": {"x.py": "X = 1\n"}}]).execute()
        clone = rec["clone_dir"]
        self.assertEqual(len(self.calls_log), 3)                      # tests avant, moteur, tests après
        for call in self.calls_log:
            self.assertEqual(call["writable"][0], clone)
            self.assertNotIn(str(self.src), call["writable"])
            for ro in (f"{clone}/.git", f"{clone}/data", str(self.src), f"{self.src}/.git"):
                self.assertIn(ro, call["readonly"])
            self.assertEqual(call["properties"], mt.TRIAL_PROPERTIES)
            self.assertEqual(call["env"]["PORT"], "0")
        self.assertIn("SocketBindDeny=any", mt.TRIAL_PROPERTIES)
        self.assertIn("InaccessiblePaths=-/run/systemd/private", mt.TRIAL_PROPERTIES)
        argv = sandbox.build_argv(["true"], clone, {}, [clone], [f"{clone}/data"], "500M", 60, "u",
                                  mt.TRIAL_PROPERTIES)
        self.assertIn("SocketBindDeny=any", argv)
        self.assertIn(f"ReadOnlyPaths=-{clone}/data", argv)

    def test_data_is_read_only(self):
        before = self.src_state()
        rec = self.trial([{"write": {"data/reference.csv": "piraté\n", "app2.py": "Y = 2\n"}}]).execute()
        if os.geteuid() == 0:   # root passe outre les droits 0444 : le contrôle par empreintes doit refuser l'essai
            self.assertEqual(rec["status"], "refuse")
            self.assertTrue(any("data/" in n and "reference.csv" in n for n in rec["notes"]), rec["notes"])
        else:                   # sinon l'écriture échoue d'elle-même
            self.assertIn(rec["status"], ("refuse", "echec_moteur"))
        self.assertIsNone(rec["patch"])
        self.assertEqual(self.src_state(), before)
        self.assertEqual((self.src / "data" / "reference.csv").read_text(), "a,b\n1,2\n")
        # Droits rétablis après l'essai (la copie reste supprimable).
        self.assertTrue(os.access(Path(rec["clone_dir"]) / "data", os.W_OK))
        self.assertEqual(Path(rec["clone_dir"]).joinpath("data").stat().st_mode & 0o777, 0o755)

    def test_new_file_in_data_is_refused(self):
        rec = self.trial([{"write": {"data/nouveau.db": "x"}}]).execute()
        self.assertIn(rec["status"], ("refuse",) if os.geteuid() == 0 else ("refuse", "echec_moteur"))
        self.assertIsNone(rec["patch"])

    def test_failing_tests_still_give_patch(self):
        rec = self.trial([{"write": {"app.py": "def hello():\n    return 'salut'\n"}}]).execute()
        self.assertEqual(rec["status"], "tests_ko")
        self.assertTrue(rec["tests_before"]["ok"])
        self.assertFalse(rec["tests_after"]["ok"])
        self.assertIn("-    return 'bonjour'", Path(rec["patch"]).read_text())
        self.assertEqual(rec["files"], [{"path": "app.py", "added": 1, "removed": 1, "status": "modifié"}])

    def test_no_change(self):
        rec = self.trial([{"stdout": "je n'ai rien changé"}]).execute()
        self.assertEqual(rec["status"], "aucune_modification")
        self.assertIsNone(rec["patch"])
        self.assertIn("je n'ai rien changé", rec["engine_tail"])

    def test_engine_failure(self):
        rec = self.trial([{"stdout": "plantage", "exit": 3, "write": {"z.py": "Z = 0\n"}}]).execute()
        self.assertEqual(rec["status"], "echec_moteur")
        self.assertTrue(rec["patch"], "le travail partiel reste relisible")

    def test_uncommitted_source_work_is_not_copied(self):
        (self.src / "brouillon.txt").write_text("en cours")
        rec = self.trial([{"write": {"x.py": "X = 1\n"}}]).execute()
        self.assertFalse((Path(rec["clone_dir"]) / "brouillon.txt").exists())
        self.assertTrue(any("non enregistrés" in n for n in rec["notes"]))
        self.assertTrue((self.src / "brouillon.txt").exists())


class TrialRefusalTest(TrialBase):
    def test_protected_project_refused(self):
        t = mt.Trial(self.cfg, "piege", "fake", "Essayer quelque chose ici", clock=lambda: NOON)
        with self.assertRaises(mt.TrialError) as cm:
            t.prepare()
        self.assertEqual(cm.exception.code, 403)
        self.assertFalse(self.cfg.trials_root.exists())

    def test_sacred_window_refused(self):
        late = datetime(2026, 12, 12, 23, 40, tzinfo=ZoneInfo("Europe/Paris")).timestamp()
        with self.assertRaises(mt.TrialError) as cm:
            self.trial(clock=lambda: late).prepare()
        self.assertEqual(cm.exception.code, 409)

    def test_one_trial_at_a_time(self):
        t1 = self.trial()
        t1.prepare()
        with self.assertRaises(mt.TrialError) as cm:
            self.trial().prepare()
        self.assertEqual(cm.exception.code, 409)
        t1.abort()
        t2 = self.trial()
        t2.prepare()
        t2.abort()

    def test_bad_inputs(self):
        for kw, code in (({"engine": "inconnu"}, 400), ({"instructions": "court"}, 400),
                         ({"model": "x; rm -rf /"}, 400), ({"model": "autre-modele"}, 400)):
            with self.subTest(kw=kw), self.assertRaises(mt.TrialError) as cm:
                self.trial(**kw).prepare()
            self.assertEqual(cm.exception.code, code)

    def test_root_inside_project_refused(self):
        self.cfg.sandboxes_root = self.src / "sandboxes"
        with self.assertRaises(mt.TrialError):
            self.trial().prepare()


class TrialStoreAndApiTest(TrialBase):
    def setUp(self):
        super().setUp()
        self._env = mock.patch.dict(os.environ, {**self.env(), "BRAIN_SANDBOXES": str(self.cfg.trials_root)})
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_list_read_and_remove_clone(self):
        rec = self.trial([{"write": {"x.py": "X = 1\n"}}]).execute()
        lst = mt.list_trials(self.cfg, "demo")
        self.assertEqual([r["name"] for r in lst], [rec["name"]])
        self.assertTrue(lst[0]["clone_present"])
        self.assertEqual(mt.list_trials(self.cfg, "autre"), [])
        self.assertIn("+++ b/x.py", mt.read_report(self.cfg, "demo", rec["name"], "patch"))
        self.assertIn("Différences clés", mt.read_report(self.cfg, "demo", rec["name"], "rapport"))
        for args, code in ((("autre", rec["name"], "patch"), 404), (("demo", "../../etc", "patch"), 404),
                           (("demo", rec["name"], "secret"), 400)):
            with self.assertRaises(mt.TrialError) as cm:
                mt.read_report(self.cfg, *args)
            self.assertEqual(cm.exception.code, code)
        mt.remove_clone(self.cfg, "demo", rec["name"])
        self.assertFalse(Path(rec["clone_dir"]).exists())
        self.assertTrue(Path(rec["patch"]).is_file(), "le .patch est conservé")
        self.assertFalse(mt.list_trials(self.cfg, "demo")[0]["clone_present"])

    def test_interrupted_trial_is_shown_as_such(self):
        t = self.trial()
        t.prepare()
        t._release()                      # processus disparu sans finir
        self.assertEqual(mt.list_trials(self.cfg, "demo")[0]["status"], "interrompu")

    def test_web_api(self):
        out, code = wc.trial_list("demo")
        self.assertEqual(code, 200)
        self.assertEqual(out["essais"], [])
        self.assertIn("fakem", [e["name"] for e in out["engines"]])
        self.assertTrue(next(e for e in out["engines"] if e["name"] == "fakem")["model_choice"])
        self.assertEqual(wc.trial_list("fidia-horizon")[1], 403)
        self.assertEqual(wc.trial_list("general")[1], 400)
        self.assertEqual(wc.trial_list("nulle-part")[1], 404)
        self.set_plan("fake", [{"write": {"y.py": "Y = 1\n"}}])
        out, code = wc.trial_start({"project": "demo", "engine": "fake", "instructions": "Ajouter un module y",
                                    "subject": "module y"}, background=False, clock=lambda: NOON)
        self.assertEqual(code, 200, out)
        self.assertEqual(out["essai"]["status"], "reussi")
        self.assertEqual(out["essai"]["branch"], "essai/fake/module-y")
        d, code = wc.trial_doc("demo", out["essai"]["name"], "patch")
        self.assertEqual(code, 200)
        self.assertIn("y.py", d["text"])
        self.assertEqual(wc.trial_start({"project": "fidia-horizon", "engine": "fake",
                                         "instructions": "Toucher à Horizon"})[1], 403)
        self.assertEqual(wc.trial_remove_clone({"project": "demo", "name": out["essai"]["name"]})[1], 200)

    def test_cli(self):
        self.set_plan("fake", [{"write": {"w.py": "W = 1\n"}}])
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(mt.time, "time", return_value=NOON), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["essai", "demo", "Ajouter le module w", "--moteur", "fake", "--sujet", "module-w"])
            self.assertEqual(cli.main(["essai", "piege", "Toucher au dépôt protégé", "--moteur", "fake"]), 2)
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("essai/fake/module-w", out.getvalue())
        self.assertIn("projet protégé", err.getvalue())
        self.assertEqual(len(mt.list_trials(self.cfg, "demo")), 1)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(sandbox.systemd_available(), "enveloppe systemd-run indisponible")
class TrialRealEnvelopeTest(TrialBase):
    """Enveloppe système réelle : data/ verrouillé même pour root, copie inscriptible, origine intacte."""
    sandbox = True

    def test_data_locked_by_envelope(self):
        before = self.src_state()
        rec = self.trial([{"write": {"ok.py": "OK = 1\n", "data/reference.csv": "piraté\n"}}]).execute()
        self.assertEqual(rec["status"], "echec_moteur", rec["notes"])    # écriture refusée (système en lecture seule)
        self.assertEqual((Path(rec["clone_dir"]) / "data" / "reference.csv").read_text(), "a,b\n1,2\n")
        self.assertEqual(self.src_state(), before)
        self.assertTrue(rec["sandbox"])

    def test_clone_writable_in_envelope(self):
        before = self.src_state()
        rec = self.trial([{"write": {"ok.py": "OK = 1\n"}}]).execute()
        self.assertEqual(rec["status"], "reussi", rec["notes"])
        self.assertIn("+++ b/ok.py", Path(rec["patch"]).read_text())
        self.assertEqual(self.src_state(), before)


import test_web_console as twc  # noqa: E402 — banc HTTP existant (serveur app.py réel sur 127.0.0.1:0)


class TrialHttpAndUiTest(twc.WebConsoleCase):
    def setUp(self):
        super().setUp()
        self._env2 = mock.patch.dict(os.environ, {"BRAIN_SANDBOXES": str(self.tmp / "sandboxes")})
        self._env2.start()
        self._sac2 = mock.patch("autopilot.runner.sacred_window", return_value=(False, 0.0, 10 * 3600.0))
        self._sac2.start()

    def tearDown(self):
        self._sac2.stop()
        self._env2.stop()
        super().tearDown()

    def test_http_routes(self):
        self.set_plan("fake", [{"write": {"essai_http.py": "E = 1\n"}}])
        code, d = self.get("/essais?project=alpha")
        self.assertEqual(code, 200, d)
        self.assertEqual(d["essais"], [])
        self.assertEqual(self.get("/essais?project=fidia-horizon")[0], 403)
        code, d = self.post("/essais/start", {"project": "alpha", "engine": "fake", "subject": "http",
                                              "instructions": "Ajouter le module essai_http"})
        self.assertEqual(code, 200, d)
        name = d["essai"]["name"]
        self.assertEqual(d["essai"]["branch"], "essai/fake/http")
        end = time.time() + 60
        while time.time() < end:
            _, d = self.get("/essais?project=alpha")
            if d["essais"] and d["essais"][0]["status"] != "en_cours" and not d["busy"]:
                break
            time.sleep(0.2)
        self.assertIn(d["essais"][0]["status"], ("reussi", "tests_ko"), d["essais"][0])
        code, doc = self.get(f"/essais/doc?project=alpha&name={name}&what=patch")
        self.assertEqual(code, 200, doc)
        self.assertIn("essai_http.py", doc["text"])
        self.assertEqual(self.get(f"/essais/doc?project=beta&name={name}&what=patch")[0], 404)
        self.assertFalse((self.alpha / "essai_http.py").exists(), "le projet d'origine reste intact")
        self.assertEqual(self.post("/essais/remove-clone", {"project": "alpha", "name": name})[0], 200)
        self.assertEqual(self.post("/essais/start", {"project": "fidia-horizon", "engine": "fake",
                                                     "instructions": "Toucher à Horizon"})[0], 403)

    def test_ui_and_guide(self):
        html = (twc.ROOT / "index.html").read_text(encoding="utf-8")
        for needle in ('id="trial-box"', "🧪 Essai de modèle (bac à sable isolé)", 'id="trial-engine"', 'id="trial-model"',
                       'id="trial-subject"', 'id="trial-text"', "🧪 Lancer l'essai (copie isolée)", "🩹 Voir le .patch",
                       "⬇️ Télécharger le .patch", "🧹 Supprimer la copie", "API_BASE + '/essais'",
                       "body:not(.space-project) #trial-box { display: none !important; }", "loadTrials();"):
            self.assertIn(needle, html)
        _, g = self.get("/guide")
        cards = [c["title"] for s in g["sections"] for c in s["cards"]]
        self.assertIn("🧪 Essai de modèle (dans l'Atelier d'un projet)", cards)
        self.assertIn("🩹 Fichier .patch", cards)
        md = (twc.ROOT / "GUIDE_UTILISATION.md").read_text(encoding="utf-8")
        self.assertIn("## 22. 🧪 Essai de modèle", md)
        self.assertIn("./brain essai ", md)
