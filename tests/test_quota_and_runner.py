"""Preuve : quotas (détection, pause, repli moteur, reprise), contrat de vérification, worker unique, créneau sacré."""
import unittest
from datetime import datetime

from helpers import NOON, BrainTestCase, FakeClock

from autopilot import quota
from autopilot.config import TZ
from autopilot.create_project import create_project
from autopilot.registry import Registry
from autopilot.runner import Runner, RunnerBusy, single_worker_lock
from autopilot.taskqueue import Queue

CLAUDE_LIMIT = "Claude AI usage limit reached|1797080400"
CLAUDE_LIMIT_NEW = "5-hour limit reached ∙ resets 3pm (Europe/Paris)"
CODEX_LIMIT = "ERROR: You've hit your usage limit. Try again in 2 hours 3 minutes."
API_429 = 'API Error: 429 {"type":"error","error":{"type":"rate_limit_error"}}'


class QuotaDetectionTest(unittest.TestCase):
    def test_messages_reels_detectes(self):
        for msg in (CLAUDE_LIMIT, CLAUDE_LIMIT_NEW, CODEX_LIMIT, API_429, "Error: 529 overloaded_error"):
            self.assertIsNotNone(quota.detect(msg, 1, now=NOON), msg)

    def test_travail_normal_jamais_pris_pour_une_limite(self):
        long_ok = "J'ai implémenté la gestion des quotas (rate limit, 429).\n" + "détail\n" * 200
        self.assertIsNone(quota.detect(long_ok, 0, now=NOON))
        self.assertIsNone(quota.detect("Tâche terminée, tests verts.", 0, now=NOON))
        self.assertIsNone(quota.detect("Traceback: AssertionError", 1, now=NOON))
        self.assertIsNone(quota.detect(CODEX_LIMIT, 1, timed_out=True, now=NOON))

    def test_heure_de_reprise(self):
        self.assertEqual(quota.parse_reset(CLAUDE_LIMIT, NOON), 1797080400 + quota.MARGIN_S)
        self.assertEqual(quota.parse_reset(CODEX_LIMIT, NOON), NOON + 2 * 3600 + 3 * 60 + quota.MARGIN_S)
        t = datetime.fromtimestamp(quota.parse_reset(CLAUDE_LIMIT_NEW, NOON), TZ)
        self.assertEqual((t.hour, t.minute, t.day), (15, 1, 12))
        self.assertEqual(quota.parse_reset("Rate limit. Please try again in 20s", NOON), NOON + 20 + quota.MARGIN_S)
        self.assertEqual(quota.parse_reset("retry-after: 90", NOON), NOON + 90 + quota.MARGIN_S)
        late = datetime(2026, 12, 12, 16, 0, tzinfo=TZ).timestamp()  # 16 h : « 3pm » = demain
        self.assertEqual(datetime.fromtimestamp(quota.parse_reset(CLAUDE_LIMIT_NEW, late), TZ).day, 13)
        self.assertIsNone(quota.parse_reset("usage limit reached", NOON))

    def test_backoff_exponentiel_plafonne(self):
        self.assertEqual([quota.backoff_seconds(n) for n in range(1, 7)], [300, 600, 1200, 2400, 3600, 3600])


class RunnerQuotaTest(BrainTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()

    def runner(self, **kw):
        return Runner(self.cfg, until_empty=True, clock=self.clock, sleep=self.clock.sleep, idle_sleep=1, **kw)

    def test_repli_sur_moteur_de_secours(self):
        create_project(self.cfg, "proj", engines=["fake", "fake2"], tasks=["Tâche"])
        self.set_plan("fake", [{"stdout": CODEX_LIMIT, "exit": 1}])
        self.set_plan("fake2", [{"write": {"livrable.txt": "ok"}}])
        self.runner().run()
        q = Queue(self.cfg.db_path)
        t = q.list("proj")[0]
        self.assertEqual((t.status, t.engine_used, t.attempts), ("done", "fake2", 1))
        lim = q.engine_limit("fake")
        self.assertAlmostEqual(lim.resume_at, NOON + 7380 + quota.MARGIN_S, delta=5)
        self.assertEqual(self.clock.slept, [])  # aucun temps perdu : bascule immédiate

    def test_pause_puis_reprise_automatique(self):
        create_project(self.cfg, "proj", tasks=["Tâche"])
        self.set_plan("fake", [{"stdout": "Rate limit reached. Try again in 10 minutes.", "exit": 1},
                               {"write": {"livrable.txt": "ok"}}])
        self.runner().run()
        t = Queue(self.cfg.db_path).list("proj")[0]
        self.assertEqual(t.status, "done")
        self.assertEqual(t.attempts, 1)  # la limite n'a pas coûté de tentative
        self.assertEqual(self.calls("fake"), 2)
        self.assertGreaterEqual(sum(self.clock.slept), 600)
        self.assertLess(sum(self.clock.slept), 700)
        self.assertIsNone(Queue(self.cfg.db_path).engine_limit("fake"))  # levée après succès

    def test_backoff_si_heure_inconnue_et_quota_persistant(self):
        create_project(self.cfg, "proj", tasks=["Tâche"])
        self.set_plan("fake", [{"stdout": "usage limit reached", "exit": 1}] * 3 + [{"write": {"a.txt": "1"}}])
        self.runner().run()
        self.assertEqual(Queue(self.cfg.db_path).list("proj")[0].status, "done")
        self.assertEqual(round(sum(self.clock.slept)), 300 + 600 + 1200)

    def test_etat_de_pause_survit_au_redemarrage(self):
        create_project(self.cfg, "proj", tasks=["Tâche"])
        self.set_plan("fake", [{"stdout": CODEX_LIMIT, "exit": 1}, {"write": {"a.txt": "1"}}])
        self.runner(max_cycles=1).run()
        self.assertEqual(Queue(self.cfg.db_path).list("proj")[0].status, "pending")
        # Nouveau processus runner : il respecte la pause enregistrée en base avant de relancer le moteur.
        self.runner().run()
        self.assertGreaterEqual(sum(self.clock.slept), 7380)
        self.assertEqual(Queue(self.cfg.db_path).list("proj")[0].status, "done")


class RunnerContractTest(BrainTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()

    def runner(self, **kw):
        return Runner(self.cfg, until_empty=True, clock=self.clock, sleep=self.clock.sleep, idle_sleep=1, **kw)

    def test_verification_echouee_puis_corrigee(self):
        create_project(self.cfg, "proj", tasks=["Ajouter un test"])
        bad = "import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(1, 2)\n"
        good = bad.replace("1, 2", "2, 2")
        self.set_plan("fake", [{"write": {"tests/test_feature.py": bad}}, {"write": {"tests/test_feature.py": good}}])
        self.runner().run()
        t = Queue(self.cfg.db_path).list("proj")[0]
        self.assertEqual((t.status, t.attempts), ("done", 2))
        # Contexte frais : le 2e prompt contient le motif d'échec, pas la conversation précédente.
        p2 = self.prompt("fake", 1)
        self.assertIn("ÉCHEC DE LA TENTATIVE PRÉCÉDENTE", p2)
        self.assertIn("AssertionError", p2)
        self.assertIn("=== STATE.md ===", p2)
        self.assertNotIn("travail effectué", p2)

    def test_bloquee_apres_max_tentatives(self):
        create_project(self.cfg, "proj", tasks=["Impossible"])
        bad = "import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.fail('non')\n"
        self.set_plan("fake", [{"write": {"tests/test_feature.py": bad}}])
        self.runner().run()
        t = Queue(self.cfg.db_path).list("proj")[0]
        self.assertEqual((t.status, t.attempts), ("blocked", 3))
        self.assertEqual(self.calls("fake"), 3)

    def test_verify_cmd_propre_a_la_tache(self):
        create_project(self.cfg, "proj", tasks=[])
        q = Queue(self.cfg.db_path)
        for t in q.list("proj"):
            q.set_status(t.id, "cancelled")
        q.add("proj", "Tâche exigeante", verify_cmd="test -f preuve.txt")
        self.set_plan("fake", [{"write": {"autre.txt": "x"}}, {"write": {"preuve.txt": "x"}}])
        self.runner().run()
        t = q.list("proj", status="done")[0]
        self.assertEqual(t.attempts, 2)

    def test_un_seul_worker(self):
        create_project(self.cfg, "proj")
        with single_worker_lock(self.cfg.lock_path):
            with self.assertRaises(RunnerBusy):
                self.runner().run()
        self.assertEqual(self.calls("fake"), 0)

    def test_creneau_sacre_respecte(self):
        create_project(self.cfg, "proj", tasks=["Tâche"])
        self.set_plan("fake", [{"write": {"a.txt": "1"}}])
        self.clock.t = datetime(2026, 12, 12, 23, 30, tzinfo=TZ).timestamp()
        self.runner().run()
        first_run = datetime.fromtimestamp(self.clock.t, TZ)
        self.assertGreaterEqual((first_run.day, first_run.hour, first_run.minute), (13, 1, 20))
        self.assertEqual(Queue(self.cfg.db_path).list("proj")[0].status, "done")

    def test_arret_propre(self):
        create_project(self.cfg, "proj", tasks=["A", "B"])
        self.set_plan("fake", [{"write": {"a.txt": "1"}}])
        self.cfg.stop_path.write_text("x")
        r = self.runner()
        # Le démarrage efface un STOP résiduel ; on redemande l'arrêt pendant la 1re tâche.
        orig = r.run_cycle

        def cycle_puis_stop(task):
            out = orig(task)
            self.cfg.stop_path.write_text("x")
            return out
        r.run_cycle = cycle_puis_stop
        self.assertEqual(r.run(), "arrêt demandé")
        statuses = sorted(t.status for t in Queue(self.cfg.db_path).list("proj"))
        self.assertEqual(statuses, ["done", "pending"])

    def test_projet_protege_jamais_traite(self):
        create_project(self.cfg, "proj")
        with Registry(self.cfg.registry_path).edit() as d:
            d["projects"].append({"id": "horizon", "path": str(self.protected), "branch": "main", "status": "active"})
        Queue(self.cfg.db_path).add("horizon", "Modifier Horizon")
        for t in Queue(self.cfg.db_path).list("proj"):
            Queue(self.cfg.db_path).set_status(t.id, "cancelled")
        reason = self.runner().run()
        self.assertIn("garde-fou", reason)
        self.assertEqual(self.calls("fake"), 0)
        self.assertEqual((self.protected / "STATE.md").read_text(), "production\n")


if __name__ == "__main__":
    unittest.main()
