"""Preuve : 3 moteurs (adaptateur Gemini), relais STATE.md, métriques, conseiller, compétition (faux moteurs)."""
import json
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path

import yaml
from helpers import NOON, ROOT, BrainTestCase, FakeClock, git

from autopilot import compete, engines, handoff, metrics, sandbox
from autopilot.config import TZ
from autopilot.create_project import create_project
from autopilot.registry import Registry
from autopilot.runner import Runner, RunnerBusy, single_worker_lock
from autopilot.taskqueue import Queue

CODEX_LIMIT = "ERROR: You've hit your usage limit. Try again in 2 hours 3 minutes."
OK_TEST = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n"
KO_TEST = "import unittest\nclass T(unittest.TestCase):\n    def test_ko(self):\n        self.fail('non')\n"


class EnginesAdapterTest(unittest.TestCase):
    GEM = {"cmd": ["agy", "--model", "{model}", "-C", "{project_dir}"], "model": "gemini-x", "io": "stream-json"}

    def test_placeholders_modele_et_dossier(self):
        cmd, _, _ = engines.build(self.GEM, "/srv/projects/p")
        self.assertEqual(cmd, ["agy", "--model", "gemini-x", "-C", "/srv/projects/p"])

    def test_codex_du_registre_reel(self):
        spec = yaml.safe_load((ROOT / "projects.yaml").read_text())["engines"]["codex"]
        cmd, env, _ = engines.build(spec, "/srv/projects/p")
        self.assertIn("gpt-6.3-astra", cmd)
        self.assertIn("--skip-git-repo-check", cmd)
        self.assertEqual(cmd[cmd.index("--config") + 1], 'approval_policy="never"')
        self.assertEqual(cmd[cmd.index("-C") + 1], "/srv/projects/p")

    def test_gemini_du_registre_reel(self):
        spec = yaml.safe_load((ROOT / "projects.yaml").read_text())["engines"]["gemini"]
        cmd, _, _ = engines.build(spec, "/x")
        self.assertEqual(engines.io_mode(spec), "stream-json")
        for flag in ("--dangerously-skip-permissions", "--disable-slash-commands", "--input-format", "--output-format"):
            self.assertIn(flag, cmd)
        self.assertIn("GEMINI_API_KEY", engines.unset_env(spec))

    def test_ndjson_aller_retour(self):
        line = engines.encode_prompt(self.GEM, "Bonjour « accents »")
        self.assertEqual(json.loads(line), {"event": "user", "message": {"content": "Bonjour « accents »"}})
        raw = '{"event":"init"}\nbruit\n{"event":"result","result":{"response":"Fini"}}\n'
        self.assertEqual(engines.decode_output(self.GEM, raw), ("Fini", False))
        txt, failed = engines.decode_output(self.GEM, '{"event":"result","result":{"error":"429 quota exceeded"}}')
        self.assertTrue(failed)
        self.assertIn("429 quota exceeded", txt)
        self.assertTrue(engines.decode_output(self.GEM, "")[1])
        self.assertEqual(engines.decode_output({"cmd": ["x"]}, "brut"), ("brut", False))  # mode texte inchangé

    def test_info_version(self):
        inf = engines.info("py", {"cmd": [sys.executable]})
        self.assertTrue(inf.installed)
        self.assertIn("Python", inf.version)
        self.assertFalse(engines.info("absent", {"cmd": ["/nulle/part/moteur"]}).installed)

    def test_parse_mb(self):
        self.assertEqual([sandbox.parse_mb(v) for v in ("2500M", "4G", "1.5G", 2048)], [2500, 4096, 1536, 2048])


class MetricsAndAdviceTest(BrainTestCase):
    def test_classification(self):
        self.assertEqual(metrics.classify("Corriger le plantage à l'import"), "bug")
        self.assertEqual(metrics.classify("Ajouter des tests unitaires"), "tests")
        self.assertEqual(metrics.classify("Page HTML avec un bouton"), "interface")
        self.assertEqual(metrics.classify("Rédiger le README et le guide"), "doc")
        self.assertEqual(metrics.classify("Bonjour"), "general")

    def _runs(self, engine, cat, done, fail, rl=0):
        m = metrics.Metrics(self.cfg.metrics_path)
        for _ in range(done):
            m.record(engine, cat, "done", attempt=1, duration_s=100)
        for _ in range(fail):
            m.record(engine, cat, "fail", attempt=1, duration_s=100)
        for _ in range(rl):
            m.record(engine, cat, "rate_limited", attempt=1)
        return m

    def test_conseil_net_et_quota_actif_ecarte(self):
        self._runs("claude", "bug", 9, 1)
        m = self._runs("codex", "bug", 3, 7, rl=4)
        adv = metrics.advise(m.runs(), "bug", ["claude", "codex", "gemini"], {"gemini": "quota atteint"})
        self.assertEqual(adv.ranking[0][0], "claude")
        self.assertIsNone(adv.duel)
        self.assertEqual(adv.unavailable, [("gemini", "quota atteint")])
        self.assertIn("9/10", adv.ranking[0][2])

    def test_duel_si_historique_mince(self):
        adv = metrics.advise([], "tests", ["claude", "codex"], {})
        self.assertEqual(set(adv.duel), {"claude", "codex"})
        self.assertIn("mince", adv.why_duel)

    def test_duel_si_scores_proches(self):
        self._runs("claude", "donnees", 8, 2)
        m = self._runs("codex", "donnees", 8, 2)
        self.assertIn("proches", metrics.advise(m.runs(), "donnees", ["claude", "codex"], {}).why_duel)

    def test_cli_advise(self):
        create_project(self.cfg, "proj", engines=["fake", "fake2"])
        out = subprocess.run([str(ROOT / "brain"), "advise", "--projet", "proj", "--tache", "Corriger un bug"],
                             capture_output=True, text=True, env=self.env())
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("correction de bug", out.stdout)
        self.assertIn("DUEL", out.stdout)


class RunnerHandoffTest(BrainTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()

    def runner(self, **kw):
        return Runner(self.cfg, until_empty=True, clock=self.clock, sleep=self.clock.sleep, idle_sleep=1, **kw)

    def test_moteur_ndjson_type_gemini(self):
        with Registry(self.cfg.registry_path).edit() as d:
            d["engines"]["fake"]["io"] = "stream-json"
            d["engines"]["fake"]["env"]["FAKE_IO"] = "stream-json"
        create_project(self.cfg, "proj", tasks=["Tâche"])
        self.set_plan("fake", [{"write": {"livrable.txt": "ok"}, "stdout": "Réponse Gemini"}])
        self.runner().run()
        self.assertEqual(Queue(self.cfg.db_path).list("proj")[0].status, "done")
        self.assertIn("=== TÂCHE #", self.prompt("fake", 0))  # le prompt a bien été décodé du NDJSON
        log = next((self.cfg.logs_dir / "proj").glob("tache-*-essai-1.log")).read_text()
        self.assertIn("Réponse Gemini", log)
        self.assertNotIn('"event"', log)

    def test_gemini_quota_dans_evenement_result(self):
        with Registry(self.cfg.registry_path).edit() as d:
            d["engines"]["fake"]["io"] = "stream-json"
            d["engines"]["fake"]["env"]["FAKE_IO"] = "stream-json"
        create_project(self.cfg, "proj", engines=["fake", "fake2"], tasks=["Tâche"])
        self.set_plan("fake", [{"stdout": "RESOURCE_EXHAUSTED: quota exceeded", "exit": 0}])
        self.set_plan("fake", [{"stdout": "RESOURCE_EXHAUSTED: quota exceeded", "exit": 1}])
        self.set_plan("fake2", [{"write": {"a.txt": "1"}}])
        self.runner().run()
        q = Queue(self.cfg.db_path)
        self.assertEqual(q.list("proj")[0].engine_used, "fake2")
        self.assertIsNotNone(q.engine_limit("fake"))

    def test_relais_factuel_ecrit_et_commite(self):
        create_project(self.cfg, "proj", tasks=["Tâche"])
        self.set_plan("fake", [{"write": {"livrable.txt": "ok"}, "stdout": "J'ai créé livrable.txt"}])
        self.runner().run()
        pdir = self.cfg.projects_root / "proj"
        state = (pdir / "STATE.md").read_text()
        self.assertIn(handoff.START, state)
        self.assertIn("moteur **fake**", state)
        self.assertIn("livrable.txt", state)
        self.assertIn("VALIDÉE", state)
        self.assertIn("n'a pas rédigé son bloc", state)  # le moteur a oublié son relais : le runner le signale
        self.assertEqual(git(pdir, "status", "--porcelain").strip(), "")  # relais inclus dans le commit
        self.assertIn("PASSAGE DE RELAIS OBLIGATOIRE", self.prompt("fake", 0))

    def test_relais_du_moteur_reconnu(self):
        create_project(self.cfg, "proj", tasks=["Tâche"])
        pdir = self.cfg.projects_root / "proj"
        tid = Queue(self.cfg.db_path).list("proj")[0].id
        state = (pdir / "STATE.md").read_text() + f"\n### Relais — tâche #{tid}\n- **Fait** : tout\n"
        self.set_plan("fake", [{"write": {"STATE.md": state}}])
        self.runner().run()
        self.assertNotIn("n'a pas rédigé", (pdir / "STATE.md").read_text())

    def test_relais_conserve_les_8_derniers(self):
        create_project(self.cfg, "proj", tasks=[f"T{i}" for i in range(10)])
        self.set_plan("fake", [{"write": {f"f{i}.txt": "x"}} for i in range(10)])
        self.runner().run()
        state = (self.cfg.projects_root / "proj" / "STATE.md").read_text()
        body = state.split(handoff.START)[1].split(handoff.END)[0]
        self.assertEqual(body.count("\n- **"), handoff.KEEP)
        self.assertIn("« T9 »", body.splitlines()[1])  # le plus récent en tête

    def test_reprise_apres_quota_avec_travail_partiel(self):
        create_project(self.cfg, "proj", engines=["fake", "fake2"], tasks=["Tâche longue"])
        self.set_plan("fake", [{"write": {"moitie.py": "x = 1\n"}, "stdout": CODEX_LIMIT, "exit": 1}])
        self.set_plan("fake2", [{"write": {"fin.py": "y = 2\n"}}])
        self.runner().run()
        p2 = self.prompt("fake2", 0)
        self.assertIn("TRAVAIL EN COURS NON VALIDÉ", p2)
        self.assertIn("moitie.py", p2)
        self.assertIn("Laissé par le moteur fake", p2)
        self.assertIn("INTERROMPUE (quota)", p2)  # le relais écrit par le runner est lu par le moteur suivant
        self.assertEqual(Queue(self.cfg.db_path).list("proj")[0].status, "done")

    def test_metriques_enregistrees(self):
        create_project(self.cfg, "proj", engines=["fake", "fake2"], tasks=["Ajouter un test"])
        self.set_plan("fake", [{"stdout": CODEX_LIMIT, "exit": 1}])
        self.set_plan("fake2", [{"write": {"tests/test_x.py": KO_TEST}}, {"write": {"tests/test_x.py": OK_TEST}}])
        self.runner().run()
        runs = metrics.Metrics(self.cfg.metrics_path).runs()
        got = [(r["engine"], r["outcome"], r["attempt"], r["category"]) for r in runs]
        self.assertEqual(got, [("fake", "rate_limited", 1, "tests"), ("fake2", "fail", 1, "tests"),
                               ("fake2", "done", 2, "tests")])


class CompetitionTest(BrainTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        create_project(self.cfg, "proj", engines=["fake", "fake2"], tasks=["Créer livrable.txt"])
        self.pdir = self.cfg.projects_root / "proj"
        self.tid = Queue(self.cfg.db_path).list("proj")[0].id

    def comp(self, **kw):
        kw.setdefault("engines", ["fake", "fake2"])
        return compete.Competition(self.cfg, "proj", self.tid, log=lambda m: None, clock=self.clock, **kw)

    def test_arbitre_choisit_le_candidat_b(self):
        self.set_plan("fake", [{"write": {"livrable.txt": "version A\n"}}])
        self.set_plan("fake2", [{"write": {"livrable.txt": "version B\n"}}])
        self.set_plan("fake3", [{"stdout": 'Analyse…\n{"gagnant": "B", "raisons": "plus juste"}'}])
        res = self.comp(judge="fake3").run()
        self.assertEqual((res.winner, res.method), ("fake2", "arbitre fake3"))
        self.assertEqual(res.reasons, "plus juste")
        judge_prompt = self.prompt("fake3", 0)
        self.assertIn("CANDIDAT A", judge_prompt)
        self.assertIn("version B", judge_prompt)
        self.assertNotIn("fake2", judge_prompt.split("=====")[1])  # candidats anonymisés
        self.assertEqual(Queue(self.cfg.db_path).get(self.tid).status, "review")
        # Chaque copie isolée vit hors du dossier du projet ; le projet principal n'a pas bougé.
        for c in res.candidates:
            self.assertTrue(c.worktree.startswith(str(self.cfg.worktrees_root)))
            self.assertTrue((Path(c.worktree) / "livrable.txt").exists())
        self.assertFalse((self.pdir / "livrable.txt").exists())
        self.assertEqual(git(self.pdir, "status", "--porcelain").strip(), "")

    def test_mode_competition_annonce_dans_le_prompt(self):
        self.set_plan("fake", [{"write": {"a.txt": "1"}}])
        self.set_plan("fake2", [{"write": {"a.txt": "2"}}])
        res = self.comp(judge="grille").run()
        p = self.prompt("fake", 0)
        self.assertIn("MODE COMPÉTITION", p)
        self.assertIn(str(self.cfg.worktrees_root), p)
        self.assertEqual(res.method, "grille objective")

    def test_grille_objective_prefere_le_diff_minimal(self):
        self.set_plan("fake", [{"write": {"livrable.txt": "ok\n"}}])
        self.set_plan("fake2", [{"write": {"livrable.txt": "ok\n", "bavard.txt": "x\n" * 50}}])
        res = self.comp(judge="grille").run()
        self.assertEqual(res.winner, "fake")
        self.assertIn("diff", res.reasons)

    def test_arbitre_illisible_repli_sur_grille(self):
        self.set_plan("fake", [{"write": {"livrable.txt": "ok\n", "plus.txt": "1\n2\n3\n"}}])
        self.set_plan("fake2", [{"write": {"livrable.txt": "ok\n"}}])
        self.set_plan("fake3", [{"stdout": "Je préfère le second, sans JSON."}])
        res = self.comp(judge="fake3").run()
        self.assertEqual((res.winner, res.method), ("fake2", "grille objective"))
        self.assertIn("illisible", res.reasons)

    def test_tests_ko_disqualifie(self):
        self.set_plan("fake", [{"write": {"tests/test_x.py": KO_TEST}}])
        self.set_plan("fake2", [{"write": {"livrable.txt": "ok\n"}}])
        res = self.comp(judge="fake3").run()
        self.assertEqual((res.winner, res.method), ("fake2", "seul candidat valide"))
        self.assertEqual(self.calls("fake3"), 0)  # pas d'arbitrage nécessaire
        self.assertEqual(res.candidates[0].status, "tests KO")

    def test_ecriture_dans_le_projet_principal_annule_tout(self):
        self.set_plan("fake", [{"write": {str(self.pdir / "intrus.txt"): "x"}}])
        self.set_plan("fake2", [{"write": {"livrable.txt": "ok\n"}}])
        res = self.comp(judge="grille").run()
        self.assertIsNone(res.winner)
        self.assertIn("dossier principal", self.cfg.alerts_path.read_text())
        self.assertEqual(Queue(self.cfg.db_path).get(self.tid).status, "pending")

    def test_hors_allowed_paths_dans_la_copie_disqualifie(self):
        with Registry(self.cfg.registry_path).edit() as d:
            d["projects"][0]["allowed_paths"] = [str(self.pdir / "STATE.md"), str(self.pdir / "src"),
                                                 str(self.pdir / "tests")]
        self.set_plan("fake", [{"write": {"racine.txt": "hors périmètre"}}])
        self.set_plan("fake2", [{"write": {"src/ok.py": "x = 1\n"}}])
        res = self.comp(judge="grille").run()
        self.assertEqual(res.candidates[0].status, "hors périmètre")
        self.assertEqual(res.winner, "fake2")

    def test_quota_d_un_candidat(self):
        self.set_plan("fake", [{"stdout": CODEX_LIMIT, "exit": 1}])
        self.set_plan("fake2", [{"write": {"livrable.txt": "ok\n"}}])
        res = self.comp(judge="grille").run()
        self.assertEqual(res.candidates[0].status, "quota")
        self.assertIsNotNone(Queue(self.cfg.db_path).engine_limit("fake"))
        self.assertEqual(res.winner, "fake2")

    def test_validation_fusion_et_nettoyage(self):
        self.set_plan("fake", [{"write": {"livrable.txt": "A\n"}}])
        self.set_plan("fake2", [{"write": {"livrable.txt": "B\n"}}])
        res = self.comp(judge="grille").run()
        sha = compete.accept(self.cfg, "proj", self.tid, "fake2", log=lambda m: None)
        self.assertEqual((self.pdir / "livrable.txt").read_text(), "B\n")
        self.assertEqual(git(self.pdir, "rev-parse", "--abbrev-ref", "HEAD").strip(), "brain/proj")
        self.assertEqual(git(self.pdir, "rev-parse", "HEAD").strip(), sha)
        self.assertIn("moteur **fake2** (compétition)", (self.pdir / "STATE.md").read_text())
        self.assertEqual(Queue(self.cfg.db_path).get(self.tid).status, "done")
        for c in res.candidates:
            self.assertFalse(Path(c.worktree).exists())
        self.assertNotIn("brain-compete", git(self.pdir, "branch"))
        runs = metrics.Metrics(self.cfg.metrics_path).runs()
        self.assertEqual(sorted((r["engine"], r["won"]) for r in runs if r["mode"] == "compete"),
                         [("fake", False), ("fake2", True)])

    def test_validation_refusee_si_travail_non_valide(self):
        self.set_plan("fake", [{"write": {"livrable.txt": "A\n"}}])
        self.set_plan("fake2", [{"write": {"livrable.txt": "B\n"}}])
        self.comp(judge="grille").run()
        (self.pdir / "brouillon.txt").write_text("en cours")
        with self.assertRaises(compete.CompeteError) as ctx:
            compete.accept(self.cfg, "proj", self.tid, "fake")
        self.assertIn("stash", str(ctx.exception))
        with self.assertRaises(compete.CompeteError):
            compete.accept(self.cfg, "proj", self.tid, "fake3")  # pas candidat

    def test_abandon(self):
        self.set_plan("fake", [{"write": {"a.txt": "1"}}])
        self.set_plan("fake2", [{"write": {"a.txt": "2"}}])
        res = self.comp(judge="grille").run()
        compete.abandon(self.cfg, "proj", self.tid)
        self.assertEqual(Queue(self.cfg.db_path).get(self.tid).status, "pending")
        self.assertFalse(any(Path(c.worktree).exists() for c in res.candidates))
        # Une nouvelle compétition sur la même tâche repart proprement.
        self.assertIsNotNone(self.comp(judge="grille").run().winner)

    def test_refus_runner_actif_creneau_sacre_et_moteurs(self):
        with single_worker_lock(self.cfg.lock_path):
            with self.assertRaises(RunnerBusy):
                self.comp(judge="grille").run()
        self.clock.t = datetime(2026, 12, 12, 23, 40, tzinfo=TZ).timestamp()
        with self.assertRaisesRegex(compete.CompeteError, "créneau sacré"):
            self.comp(judge="grille").run()
        self.clock.t = NOON
        with self.assertRaisesRegex(compete.CompeteError, "--trois"):
            self.comp(engines=["fake", "fake2", "fake3"], judge="grille").run()
        with self.assertRaisesRegex(compete.CompeteError, "arbitre"):
            self.comp(judge="fake").run()
        self.assertEqual(self.calls("fake"), 0)

    def test_trois_candidats_et_arbitre_auto(self):
        for n in ("fake", "fake2", "fake3"):
            self.set_plan(n, [{"write": {"livrable.txt": n + "\n"}}])
        res = self.comp(engines=None, allow_three=True, judge="auto").run()
        self.assertEqual(len(res.candidates), 3)
        self.assertEqual(res.method, "grille objective")  # aucun 4e moteur libre pour arbitrer

    def test_cli_compete_et_check_engines(self):
        self.set_plan("fake", [{"write": {"livrable.txt": "A\n"}}])
        self.set_plan("fake2", [{"write": {"livrable.txt": "B\n"}}])
        self.set_plan("fake3", [{"stdout": '{"gagnant": "A", "raisons": "concis"}'}])
        out = subprocess.run([str(ROOT / "brain"), "compete", "proj", str(self.tid), "--moteurs", "fake,fake2",
                              "--arbitre", "fake3"], capture_output=True, text=True, env=self.env())
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("🏆fake ", out.stdout)
        self.assertIn(f"./brain compete-accept proj {self.tid} fake", out.stdout)
        out = subprocess.run([str(ROOT / "brain"), "check-engines"], capture_output=True, text=True, env=self.env())
        self.assertIn("fake3", out.stdout)
        self.assertIn("Python", out.stdout)
        self.assertIn("prêt", out.stdout)


@unittest.skipUnless(sandbox.systemd_available(), "enveloppe systemd-run indisponible (root + systemd requis)")
class SandboxedCompetitionTest(BrainTestCase):
    """Compétition réelle dans l'enveloppe : copies isolées inscriptibles, projet principal et .git verrouillés."""
    sandbox = True
    tmp_base = str(ROOT / "var" / "tests")

    def test_competition_dans_l_enveloppe(self):
        clock = FakeClock()
        create_project(self.cfg, "proj", engines=["fake", "fake2"], tasks=["Créer livrable.txt"])
        pdir = self.cfg.projects_root / "proj"
        tid = Queue(self.cfg.db_path).list("proj")[0].id
        self.set_plan("fake", [{"write": {"livrable.txt": "A\n", str(pdir / "intrus.txt"): "x"}}])
        self.set_plan("fake2", [{"write": {"livrable.txt": "B\n"}}])
        res = compete.Competition(self.cfg, "proj", tid, engines=["fake", "fake2"], judge="grille",
                                  log=lambda m: None, clock=clock).run()
        self.assertFalse((pdir / "intrus.txt").exists())  # écriture dans le projet principal refusée par le système
        self.assertEqual(res.candidates[0].status, "échec moteur")
        self.assertEqual(res.winner, "fake2")
        compete.accept(self.cfg, "proj", tid, "fake2")
        self.assertEqual((pdir / "livrable.txt").read_text(), "B\n")
        self.assertEqual(Queue(self.cfg.db_path).get(tid).status, "done")


if __name__ == "__main__":
    unittest.main()
