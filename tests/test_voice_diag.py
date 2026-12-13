"""Preuve (`brain-voice-diag-1.0`, 12/12/2026) : estimation de durée et « ⏳ Tâche longue », espace Fidia Brain
lui-même (garde-fous et redémarrage détaché), 🩺 diagnostic en lecture seule, ✨ assistant de formulation,
service vocal partagé, profils utilisateurs et liens relatifs (reverse-proxy).

Tout vit dans un dossier temporaire sous var/tests ; moteurs factices ; aucun service n'est redémarré
(le lanceur du redémarrage est remplacé) ; aucune unité systemd n'est lancée.
"""
import json
import os
import sqlite3
import sys
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from unittest import mock

import yaml

from helpers import NOON, ROOT, BrainTestCase, FakeClock, git

from autopilot import diagnostic as diag
from autopilot import estimate
from autopilot import prompt_helper as ph
from autopilot import runner as runner_mod
from autopilot import webconsole as wc
from autopilot.config import TZ
from autopilot.create_project import create_project
from autopilot.registry import Registry
from autopilot.runner import Runner
from autopilot.sandbox import RunResult
from autopilot.taskqueue import Queue

sys.path.insert(0, str(ROOT))
import user_profiles  # noqa: E402
import voice_service  # noqa: E402

from test_web_console import WebConsoleCase  # noqa: E402

LONG_MISSION = """Refonte complète de l'écran de tableau de bord et migration de la base SQLite.
- Ajouter une nouvelle page /api/stats et son endpoint
- Réécrire app.py, index.html, static/app.js et autopilot/runner.py
- Ajouter des tests unitaires et des tests Chromium
- Redémarrer le service fidia-brain après validation
- Mettre à jour GUIDE_UTILISATION.md et STATE.md
""" * 3


# ====================================================================== estimation de durée
class EstimateTest(unittest.TestCase):
    def test_tranches_officielles_et_normalisation(self):
        self.assertEqual(estimate.TRANCHES, ("5-10 min", "10-15 min", "30 min", "1h", "+1h"))
        self.assertEqual(estimate.normalize_tranche("1 H"), "1h")
        self.assertEqual(estimate.normalize_tranche("5–10 min"), "5-10 min")
        self.assertEqual(estimate.normalize_tranche("plus d'1h"), "+1h")
        self.assertIsNone(estimate.normalize_tranche("demain"))

    def test_petite_correction_courte_et_gros_chantier_long(self):
        small = estimate.rule_estimate("Corrige la faute d'orthographe du libellé du bouton Enregistrer")
        self.assertEqual(small["tranche"], "5-10 min")
        self.assertFalse(small["tache_longue_conseillee"])
        big = estimate.rule_estimate(LONG_MISSION)
        self.assertEqual(big["tranche"], "+1h")
        self.assertTrue(big["tache_longue_conseillee"])
        for k in ("Périmètre", "Tests", "Redémarrage"):
            self.assertIn(k, big["justification"])
        self.assertIn("oui", big["justification"].split("Redémarrage")[1])

    def test_lecture_avis_ia(self):
        ai = estimate.parse_ai_estimate('Voici : {"tranche": "1 h", "justification": "deux écrans et des tests"}')
        self.assertEqual((ai["tranche"], ai["source"]), ("1h", "IA"))
        self.assertIsNone(estimate.parse_ai_estimate("je ne sais pas"))
        self.assertIsNone(estimate.parse_ai_estimate('{"tranche": "3 jours"}'))

    def test_delai_etendu_jamais_plus_court_que_le_normal(self):
        project = {"task_timeout_s": 3600, "verify_timeout_s": 600}
        self.assertEqual(estimate.task_timeouts(project, "1h", False), (3600, 600))
        self.assertEqual(estimate.task_timeouts(project, "30 min", True), (3600, 1800))
        self.assertEqual(estimate.task_timeouts(project, "1h", True), (7200, 1800))
        self.assertEqual(estimate.task_timeouts(project, "+1h", True), (14400, 1800))
        self.assertEqual(estimate.task_timeouts({"task_timeout_s": 60}, None, True)[0], 3600)


class QueueMigrationTest(BrainTestCase):
    def test_ancienne_base_migree_sans_perte(self):
        db = self.cfg.var_dir / "old.sqlite"
        with sqlite3.connect(db) as c:
            c.executescript("CREATE TABLE tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, title TEXT NOT NULL,"
                            " prompt TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', priority INTEGER NOT NULL DEFAULT 100,"
                            " attempts INTEGER NOT NULL DEFAULT 0, verify_cmd TEXT, engine_used TEXT, last_error TEXT,"
                            " created_at REAL, updated_at REAL);"
                            "INSERT INTO tasks(project_id,title,prompt) VALUES('p','ancienne','ancienne');")
        q = Queue(db)
        old = q.list("p")[0]
        self.assertEqual((old.title, old.duration_est, old.long_task), ("ancienne", None, 0))
        tid = q.add("p", "nouvelle", duration_est="1h", duration_why="deux écrans", long_task=True)
        t = q.get(tid)
        self.assertEqual((t.duration_est, t.duration_why, t.long_task), ("1h", "deux écrans", 1))
        q.update(tid, title="renommée", long_task=False, status="done")   # status : non modifiable par update
        t = q.get(tid)
        self.assertEqual((t.title, t.long_task, t.status), ("renommée", 0, "pending"))


class LongTaskRunnerTest(BrainTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        create_project(self.cfg, "proj")
        q = Queue(self.cfg.db_path)
        for t in q.list("proj"):          # mission d'initialisation créée d'office : hors sujet ici
            q.set_status(t.id, "cancelled")
        self.seen = []
        real = runner_mod.sandbox.run

        def spy(cmd, cwd, **kw):
            self.seen.append(kw.get("timeout"))
            return real(cmd, cwd, **kw)
        self._p = mock.patch.object(runner_mod.sandbox, "run", side_effect=spy)
        self._p.start()

    def tearDown(self):
        self._p.stop()
        super().tearDown()

    def run_one(self, **task):
        Queue(self.cfg.db_path).add("proj", "Mission", **task)
        Runner(self.cfg, until_empty=True, clock=self.clock, sleep=self.clock.sleep, idle_sleep=1).run()
        return Queue(self.cfg.db_path).list("proj")[-1]

    def test_delai_normal_hors_tache_longue(self):
        t = self.run_one(duration_est="1h")
        self.assertEqual(t.status, "done")
        self.assertEqual(self.seen[0], 60)          # task_timeout_s du registre de test

    def test_tache_longue_delai_etendu_selon_la_tranche(self):
        t = self.run_one(duration_est="1h", long_task=True)
        self.assertEqual(t.status, "done")
        self.assertEqual(self.seen[0], 7200)
        self.assertEqual(self.seen[1], 1800)        # vérification : au moins 30 min
        self.assertIn("Durée estimée : 1h", self.prompt("fake", 0))
        self.assertIn("Tâche longue", self.prompt("fake", 0))

    def test_tache_longue_toujours_bornee_par_le_creneau_protege(self):
        self.clock.t = datetime(2026, 12, 12, 22, 0, tzinfo=TZ).timestamp()   # 1 h 25 avant 23:25
        self.run_one(duration_est="+1h", long_task=True)
        self.assertLessEqual(self.seen[0], 85 * 60 - 60)


# ====================================================================== Fidia Brain lui-même
class SelfProjectTest(BrainTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        self.brain = self.tmp / "brainself"
        (self.brain / "tests").mkdir(parents=True)
        (self.brain / "autopilot").mkdir()
        (self.brain / "var").mkdir()
        (self.brain / "app.py").write_text("print('v1')\n")
        (self.brain / "STATE.md").write_text("# STATE\n")
        (self.brain / "tests" / "test_ok.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n")
        git(self.brain, "init", "-q", "-b", "master")
        git(self.brain, "add", "-A")
        git(self.brain, "commit", "-q", "-m", "init")
        reg = Registry(self.cfg.registry_path)
        with reg.edit() as d:
            d["protected"].append({"path": str(self.brain), "reason": "Brain lui-même"})
            d["projects"].append({"id": "brainself", "title": "Brain", "path": str(self.brain), "branch": "master",
                                  "self_project": True,
                                  "allowed_paths": [str(self.brain / x) for x in ("app.py", "index.html", "autopilot", "tests", "STATE.md")]})
        self.launched = []
        self._l = mock.patch.object(Runner, "restart_launcher", staticmethod(lambda cmd: self.launched.append(cmd)))
        self._l.start()

    def tearDown(self):
        self._l.stop()
        super().tearDown()

    def runner(self):
        return Runner(self.cfg, until_empty=True, clock=self.clock, sleep=self.clock.sleep, idle_sleep=1)

    def test_isolement_brain_seul_retire_des_proteges(self):
        reg = Registry(self.cfg.registry_path)
        project = reg.get("brainself")
        prot = reg.protected_paths()
        eff = runner_mod.effective_protected(project, prot)
        self.assertNotIn(str(self.brain), eff)
        self.assertIn(str(self.protected), eff)
        pdir, allowed = runner_mod.check_isolation(project, prot)
        self.assertEqual(pdir, self.brain)
        alpha = create_project(self.cfg, "alpha")
        self.assertIn(str(self.brain), runner_mod.effective_protected(reg.get("alpha"), prot))
        rw, ro = runner_mod.sandbox_paths(project, pdir, allowed)
        for name in (".git", "var", "projects.yaml", "ops"):
            self.assertIn(str(self.brain / name), ro)
        self.assertIn(str(self.brain / "var" / "tests"), rw)
        self.assertTrue(alpha)

    def test_mission_validee_sur_app_py_redemarre_en_detache(self):
        Queue(self.cfg.db_path).add("brainself", "Changer le message")
        self.set_plan("fake", [{"write": {"app.py": "print('v2')\n"}}])
        self.runner().run()
        t = Queue(self.cfg.db_path).list("brainself")[0]
        self.assertEqual(t.status, "done", t.last_error)
        self.assertEqual(len(self.launched), 1)
        cmd = self.launched[0]
        self.assertEqual(cmd[:2], ["sh", "-c"])
        self.assertEqual(cmd[2], "nohup sh -c 'sleep 3 && systemctl restart fidia-brain' >/dev/null 2>&1 &")
        self.assertIn("Fidia Brain lui-même", self.prompt("fake", 0))
        self.assertIn("brain: tâche", git(self.brain, "log", "-1", "--format=%s"))

    def test_pas_de_redemarrage_si_seuls_les_tests_changent(self):
        Queue(self.cfg.db_path).add("brainself", "Ajouter un test")
        self.set_plan("fake", [{"write": {"tests/test_new.py": "import unittest\nclass U(unittest.TestCase):\n    def test_u(self):\n        pass\n"}}])
        self.runner().run()
        self.assertEqual(Queue(self.cfg.db_path).list("brainself")[0].status, "done")
        self.assertEqual(self.launched, [])

    def test_redemarrage_reporte_pendant_le_creneau_protege(self):
        r = self.runner()
        self.clock.t = datetime(2026, 12, 12, 23, 30, tzinfo=TZ).timestamp()
        task = Queue(self.cfg.db_path).get(Queue(self.cfg.db_path).add("brainself", "x"))
        self.assertEqual(r.restart_self(["index.html"], task), "reporté")
        self.assertEqual(self.launched, [])
        self.assertTrue(Queue(self.cfg.db_path).kv_get("self_restart_pending"))
        self.clock.t = NOON
        self.assertEqual(r.restart_self(["autopilot/runner.py"], task), "lancé")
        self.assertEqual(len(self.launched), 1)

    def test_hors_perimetre_bloque_sans_commit(self):
        Queue(self.cfg.db_path).add("brainself", "Toucher la file")
        head = git(self.brain, "rev-parse", "HEAD")
        self.set_plan("fake", [{"write": {"brain_extra.py": "x = 1\n"}}])
        self.runner().run()
        self.assertEqual(Queue(self.cfg.db_path).list("brainself")[0].status, "blocked")
        self.assertEqual(git(self.brain, "rev-parse", "HEAD"), head)
        self.assertEqual(self.launched, [])

    def test_dossier_non_propre_refuse(self):
        (self.brain / "app.py").write_text("print('travail humain en cours')\n")
        Queue(self.cfg.db_path).add("brainself", "x")
        self.runner().run()
        t = Queue(self.cfg.db_path).list("brainself")[0]
        self.assertEqual(t.status, "blocked")
        self.assertIn("non enregistrées", t.last_error)
        self.assertEqual(self.calls("fake"), 0)


class RealBrainRegistryTest(unittest.TestCase):
    def test_fidia_brain_declare(self):
        data = yaml.safe_load((ROOT / "projects.yaml").read_text(encoding="utf-8"))
        fb = next((p for p in data["projects"] if p["id"] == "fidia-brain"), None)
        self.assertIsNotNone(fb, "fidia-brain doit être déclaré dans projects.yaml")
        self.assertEqual(fb["title"], "Fidia Brain — Console & Autopilote")
        self.assertEqual(fb["path"], "/srv/fidia-brain")
        self.assertEqual(fb["app_url"], "https://fidia.cloud/brain/")
        self.assertTrue(fb["self_project"])
        self.assertEqual(fb["branch"], "master")
        for a in fb["allowed_paths"]:
            self.assertTrue(a.startswith("/srv/fidia-brain/"), a)
        for forbidden in ("var", "projects.yaml", ".git"):
            self.assertNotIn(f"/srv/fidia-brain/{forbidden}", fb["allowed_paths"])
        self.assertIn("/srv/fidia-brain", [p["path"] for p in data["protected"]])


# ====================================================================== console web (API)
class VoiceDiagWebTest(WebConsoleCase):
    def _brainself(self):
        brain = self.tmp / "brainself"
        brain.mkdir()
        (brain / "PROJECT.md").write_text("# Brain\nObjectif BRAIN-CTX.\n")
        git(brain, "init", "-q", "-b", "master")
        git(brain, "add", "-A")
        git(brain, "commit", "-q", "-m", "init")
        with Registry(self.cfg.registry_path).edit() as d:
            d["protected"].append({"path": str(brain), "reason": "Brain"})
            d["projects"].append({"id": "brainself", "title": "Brain", "path": str(brain), "branch": "master",
                                  "self_project": True, "allowed_paths": [str(brain / "app.py")]})
        return brain

    def test_mission_ajoutee_avec_estimation_puis_modifiee(self):
        code, d = self.post("/autopilot/tasks", {"action": "add", "project_id": "alpha", "title": "Petit libellé",
                                                 "description": "Corrige le libellé du bouton"})
        self.assertEqual(code, 200, d)
        self.assertEqual(d["estimate"]["duration_est"], "5-10 min")
        tid = d["task_id"]
        code, d = self.post("/autopilot/tasks", {"action": "edit", "project_id": "alpha", "task_id": tid, "title": "Gros chantier",
                                                 "description": LONG_MISSION, "duration_est": "1h", "long_task": True})
        self.assertEqual(code, 200, d)
        t = Queue(self.cfg.db_path).get(tid)
        self.assertEqual((t.title, t.duration_est, t.long_task), ("Gros chantier", "1h", 1))
        code, d = self.post("/autopilot/tasks", {"action": "add", "project_id": "alpha", "title": "x",
                                                 "duration_est": "3 jours"})
        self.assertEqual(code, 400)
        code, d = self.post("/autopilot/tasks", {"action": "add", "project_id": "alpha", "title": "court mais long",
                                                 "long_task": True})
        self.assertEqual(d["estimate"]["duration_est"], "30 min")     # Tâche longue = au moins 30 min
        Queue(self.cfg.db_path).set_status(tid, "done")
        code, d = self.post("/autopilot/tasks", {"action": "edit", "project_id": "alpha", "task_id": tid, "title": "y"})
        self.assertEqual(code, 409)
        code, st = self.get("/autopilot/projects/alpha")
        self.assertIn("duration_est", st["tasks"][0])

    def test_estimation_par_regles_puis_par_ia(self):
        code, d = self.post("/autopilot/estimate", {"title": "Refonte", "description": LONG_MISSION})
        self.assertEqual(code, 200)
        self.assertEqual(d["estimate"]["tranche"], "+1h")
        self.assertEqual(d["long_timeout_txt"], "4 h 00")
        self.set_plan("fake", [{"stdout": '{"tranche": "30 min", "justification": "un écran et ses tests"}'}])
        code, d = self.post("/autopilot/estimate", {"title": "Écran", "description": "un écran", "ai": True, "engine": "fake"})
        self.assertEqual(code, 200, d)
        self.assertEqual((d["estimate"]["tranche"], d["estimate"]["source"]), ("30 min", "IA"))
        self.set_plan("fake", [{"stdout": "aucune idée"}])
        code, d = self.post("/autopilot/estimate", {"title": "Écran", "ai": True, "engine": "fake"})
        self.assertEqual(d["estimate"]["source"], "règles")
        self.assertIsNone(d["ai"])

    def test_espace_fidia_brain_atelier_lecture_seule(self):
        brain = self._brainself()
        sp = wc.space("brainself")
        self.assertTrue(sp["self_project"] and sp["atelier_readonly"])
        self.assertEqual(sp["kind"], "project")
        ex = wc.chat_execution(sp, "fake")
        self.assertEqual(ex["project_writable"], [])
        self.assertIn(str(brain), ex["readonly"])
        self.assertTrue(ex["sandbox"])
        self.assertIn("ATELIER EN LECTURE SEULE", wc.chat_prompt(sp, "bonjour", []))
        tid = Queue(self.cfg.db_path).add("brainself", "x")
        code, d = self.post("/autopilot/compete", {"project_id": "brainself", "task_id": tid})
        self.assertEqual((code, d["error"]), (400, "MATCH_IMPOSSIBLE"))

    def test_prompt_helper_mission_structuree_et_lecture_seule(self):
        self.set_plan("fake", [{"stdout": json.dumps({
            "titre": "Bouton copier", "a_faire": ["Ajouter un bouton 📋 sous chaque réponse"],
            "ne_pas_casser": ["l'envoi des messages"], "tests": ["test du bouton"], "duree": "10-15 min",
            "justification": "un composant et un test", "prompt": ""}, ensure_ascii=False)}])
        before = sorted(p.name for p in self.alpha.iterdir())
        n_tasks = len(Queue(self.cfg.db_path).list("alpha"))
        code, d = self.post("/prompt-helper", {"mode": "mission", "text": "euh un bouton pour copier", "project": "alpha",
                                               "engine": "fake"})
        self.assertEqual(code, 200, d)
        self.assertEqual(d["title"], "Bouton copier")
        for rubric in ("Ce qu'il faut faire", "Ce qu'il ne faut pas casser", "Tests"):
            self.assertIn(rubric, d["prompt"])
        self.assertEqual(d["estimate"]["tranche"], "10-15 min")
        self.assertEqual(d["user"], "Clément")
        sent = self.prompt("fake", 0)
        self.assertIn("ALPHA-SECRET", sent)                       # extrait de PROJECT.md du projet
        self.assertIn("seul le F en majuscule", sent)
        self.assertEqual(sorted(p.name for p in self.alpha.iterdir()), before)
        self.assertEqual(len(Queue(self.cfg.db_path).list("alpha")), n_tasks)   # aucune mission créée
        self.assertFalse(any((self.cfg.var_dir / wc.FREE_DIR_NAME).iterdir()))

    def test_prompt_helper_atelier_ajustement_et_refus(self):
        self.set_plan("fake", [{"stdout": '{"objectif": "Suivre les RDV", "contexte": "", "questions": ["Pour qui ?"], "prompt": "Objectif : suivre"}'}])
        code, d = self.post("/prompt-helper", {"mode": "atelier", "text": "", "previous": "Objectif : A",
                                               "adjust": "plutôt pour l'équipe", "engine": "fake"})
        self.assertEqual(code, 200, d)
        self.assertEqual(d["structured"]["questions"], ["Pour qui ?"])
        self.assertIn("AJUSTEMENT DEMANDÉ", self.prompt("fake", 0))
        self.assertEqual(self.post("/prompt-helper", {"mode": "roman", "text": "x"})[0], 400)
        self.assertEqual(self.post("/prompt-helper", {"mode": "chat", "text": "   ", "engine": "fake"})[0], 400)
        code, d = self.post("/prompt-helper", {"mode": "chat", "text": "x", "user": "inconnu", "engine": "fake"})
        self.assertEqual((code, d["error"]), (403, "PROFIL"))
        with mock.patch.object(wc, "sacred_window", return_value=(True, 600.0, 0.0)):
            self.assertEqual(self.post("/prompt-helper", {"mode": "chat", "text": "x", "engine": "fake"})[0], 409)

    def test_voix_profils_et_statique(self):
        code, d = self.post("/voice/speak", {"text": "## Titre 🚀\n**Bonjour** `code_x` [lien](https://a.b)", "rate": 9})
        self.assertEqual(code, 200)
        self.assertEqual(d["lang"], "fr-FR")
        self.assertEqual(d["rate"], voice_service.RATE_MAX)
        self.assertNotIn("**", d["text"])
        self.assertNotIn("🚀", d["text"])
        self.assertEqual(self.post("/voice/speak", {"text": ""})[0], 400)
        code, d = self.get("/profiles")
        self.assertEqual(d["default"], "clement")
        port = self.srv.server_address[1]
        for prefix in ("/brain/", "/"):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{prefix}static/voice-widget.js") as r:
                self.assertEqual(r.status, 200)
                self.assertIn("javascript", r.headers["Content-Type"])
                self.assertIn(b"FidiaVoice", r.read())
        for bad in ("/brain/static/../app.py", "/brain/static/.hidden.js", "/brain/static/app.py", "/brain/static/nope.js"):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(f"http://127.0.0.1:{port}{bad}")
            self.assertEqual(cm.exception.code, 404, bad)

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(NoRedirect)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            opener.open(f"http://127.0.0.1:{port}/brain")
        self.assertEqual((cm.exception.code, cm.exception.headers["Location"]), (301, "/brain/"))

    def test_diagnostic_api_lecture_seule(self):
        before = sorted(str(p.relative_to(self.tmp)) for p in self.tmp.rglob("*"))
        code, d = self.get("/diagnostic?tests=0")
        self.assertEqual(code, 200, d)
        self.assertIn(d["level"], ("ok", "attention", "action"))
        self.assertIn(d["label"], ("🟢 Tout est sain", "🟠 Points d'attention", "🔴 Action requise"))
        ids = [p["id"] for p in d["projects"]]
        self.assertEqual(ids[-1], "fidia-horizon")
        self.assertIn("alpha", ids)
        self.assertFalse(d["projects"][-1]["editable"])
        self.assertEqual({e["name"] for e in d["engines"]["engines"]}, {"claude", "codex", "gemini"})
        self.assertIn("Diagnostic Fidia Brain", d["report_text"])
        after = sorted(str(p.relative_to(self.tmp)) for p in self.tmp.rglob("*"))
        self.assertEqual(before, after, "le diagnostic ne doit rien écrire")

    def test_page_liens_relatifs_et_libelles(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('<script src="static/voice-widget.js"></script>', html)
        self.assertIn("const API_BASE = APP_BASE + 'api';", html)
        self.assertNotIn("'/brain/api'", html)
        for label in ("🩺 Diagnostic", "🔄 Relancer", "📋 Copier le rapport", "🛠️ Créer une mission de correction",
                      "⏳ Tâche longue (ne pas couper trop tôt)", "✨ M'aider à formuler", "✅ Utiliser ce prompt",
                      "🎙️ Ajuster à la voix", "🎙️ Parler", "🎧 Discussion vocale", "⏹️ Interrompre",
                      "⏱️ Estimer la durée", "✏️ Modifier"):
            self.assertIn(label, html, label)
        for opt in estimate.TRANCHES:
            self.assertIn(f"<option>{opt}</option>", html)


# ====================================================================== modules partagés
class DiagnosticUnitTest(BrainTestCase):
    def test_port_expose_sur_toutes_les_interfaces(self):
        ss = "LISTEN 0 5 0.0.0.0:8765 0.0.0.0:*\nLISTEN 0 5 127.0.0.1:9144 0.0.0.0:*\n"
        self.assertEqual(diag.listen_addresses(8765, ss), ["0.0.0.0"])
        h = diag.server_health(service_state=lambda u: "active", ss_output=ss)
        self.assertTrue(h["port"]["exposed"])
        self.assertTrue(any(f["level"] == "action" and "8765" in f["title"] for f in h["findings"]))
        ok = diag.server_health(service_state=lambda u: "active", ss_output="LISTEN 0 5 127.0.0.1:8765 0.0.0.0:*\n")
        self.assertFalse(ok["port"]["exposed"])
        self.assertFalse(any("8765" in f["title"] for f in ok["findings"]))
        down = diag.server_health(service_state=lambda u: "failed" if u == "caddy" else "active", ss_output="")
        self.assertTrue(any(f["level"] == "action" and "Caddy" in f["title"] for f in down["findings"]))

    def test_meminfo_et_niveau_global(self):
        m = diag.meminfo("MemTotal: 1000 kB\nMemAvailable: 250 kB\n")
        self.assertEqual(m["used_pct"], 75.0)
        create_project(self.cfg, "alpha")
        r = diag.collect(self.cfg, with_tests=False, now=NOON, service_state=lambda u: "failed",
                         ss_output="LISTEN 0 5 127.0.0.1:8765 0.0.0.0:*\n")
        self.assertEqual((r["level"], r["label"]), ("action", "🔴 Action requise"))
        alpha = next(p for p in r["projects"] if p["id"] == "alpha")
        self.assertTrue(alpha["docs"]["PROJECT.md"] and alpha["docs"]["STATE.md"])
        self.assertEqual(alpha["git"]["branch"], "brain/alpha")

    def test_tests_en_echec_proposent_une_mission(self):
        create_project(self.cfg, "alpha")
        entry = next(e for e in diag.project_entries(self.cfg) if e["id"] == "alpha")
        fake = lambda *a, **k: RunResult(exit_code=1, output="FAILED (failures=1)", timed_out=False, duration=0.2)
        with mock.patch.object(diag.sandbox, "systemd_available", return_value=True):
            diag._TEST_CACHE.clear()
            h = diag.project_health(entry, None, True, run=fake)
        self.assertEqual(h["tests"]["status"], "echec")
        f = next(x for x in h["findings"] if x["title"] == "Tests en échec")
        self.assertEqual(f["mission"]["project_id"], "alpha")
        self.assertIn("Ce qu'il ne faut pas casser", f["mission"]["description"])
        horizon = next(e for e in diag.project_entries(self.cfg) if e["id"] == "fidia-horizon")
        hh = diag.project_health(horizon, None, True, run=fake)
        self.assertIn("vitrine protégée", hh["tests"]["label"])
        self.assertTrue(all(x["mission"] is None for x in hh["findings"]))


class VoiceServiceTest(unittest.TestCase):
    def test_nettoyage_markdown_emojis_code(self):
        t = voice_service.clean_for_speech("## 🚀 Titre\n\n- puce ✅\n- **gras**\n\n```py\nprint(1)\n```\n| a | b |\n|---|---|\nVoir https://x.y/z.")
        self.assertEqual(t, "Titre. puce. gras. (bloc de code non lu) a, b. Voir (lien).")
        self.assertEqual(voice_service.clean_for_speech("🎉🎉"), "")

    def test_decoupage_en_phrases(self):
        cs = voice_service.chunks("Première phrase. " + "mot " * 120 + "fin.")
        self.assertEqual(cs[0], "Première phrase.")
        self.assertTrue(all(len(c) <= voice_service.CHUNK_MAX for c in cs))


class ProfilesTest(BrainTestCase):
    def test_clement_par_defaut_et_alias(self):
        f = self.tmp / "users.yaml"
        f.write_text((ROOT / "users.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        for name in (None, "", "Clem", "CLÉMENT", "clement"):
            p = user_profiles.resolve(name, f)
            self.assertEqual(p["id"], "clement", name)
            self.assertEqual(user_profiles.engine_env(p, "gemini"), {})   # clés du serveur, rien à saisir
        with self.assertRaises(user_profiles.ProfileError):
            user_profiles.resolve("Mallory", f)
        p = user_profiles.resolve("clem", f)
        self.assertEqual(user_profiles.model_for(p, "gemini", "gemini-4-neon-high"), "gemini-4-neon-high")
        with self.assertRaises(user_profiles.ProfileError):
            user_profiles.model_for(p, "gemini", "x; rm -rf /")

    def test_autre_profil_cle_dediee_par_variable(self):
        f = self.tmp / "users.yaml"
        f.write_text(yaml.safe_dump({"default": "clement", "profiles": {
            "clement": {"display": "Clément", "use_server_keys": True},
            "joris": {"display": "Joris", "default_engine": "claude", "api_key_env": "JORIS_KEY_TEST",
                      "models": {"claude": "claude-sonnet-5-5"}}}}), encoding="utf-8")
        j = user_profiles.resolve("Joris", f)
        self.assertEqual(user_profiles.model_for(j, "claude"), "claude-sonnet-5-5")
        with self.assertRaises(user_profiles.ProfileError):
            user_profiles.engine_env(j, "claude")
        with mock.patch.dict(os.environ, {"JORIS_KEY_TEST": "sk-test"}):
            self.assertEqual(user_profiles.engine_env(j, "claude"), {"ANTHROPIC_API_KEY": "sk-test"})
        pub = user_profiles.public(j)
        self.assertNotIn("api_key_env", pub)
        self.assertNotIn("JORIS_KEY_TEST", json.dumps(pub))
        self.assertTrue(pub["dedicated_key"])

    def test_fichier_absent_profil_integre(self):
        self.assertEqual(user_profiles.resolve(None, self.tmp / "absent.yaml")["display"], "Clément")


class PromptHelperUnitTest(unittest.TestCase):
    def test_reponse_non_json_sert_de_prompt(self):
        d = ph.parse("chat", "Voici une question claire.")
        self.assertTrue(d["raw_fallback"])
        self.assertEqual(d["prompt"], "Voici une question claire.")

    def test_mission_sans_rubriques_reconstruite(self):
        d = ph.parse("mission", '{"titre": "T", "a_faire": ["A"], "ne_pas_casser": [], "tests": [], "prompt": "fais A"}')
        self.assertIn("Ce qu'il ne faut pas casser", d["prompt"])
        self.assertEqual(d["estimate"]["source"], "règles")

    def test_style_fidia(self):
        p = ph.build_prompt("atelier", "idée")
        self.assertIn("Fidia", p)
        self.assertIn("jamais « FIDIA »", p)


if __name__ == "__main__":
    unittest.main()
