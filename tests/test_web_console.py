"""Preuve : la console web (brain-cockpit-1.0) cloisonne les conversations par espace, sert l'API de
l'autopilote et respecte le mode lecture seule des dépôts protégés.

Tout vit dans un dossier temporaire (registre, file, projets, faux « Horizon ») ; un vrai serveur HTTP
local sert app.BrainHandler ; les moteurs sont des faux moteurs (aucun quota consommé) ; aucun runner,
aucune unité systemd n'est lancé (les lanceurs sont remplacés).
"""
import importlib.util
import json
import os
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from helpers import ROOT, BrainTestCase

from autopilot import webconsole as wc
from autopilot.create_project import create_project
from autopilot.registry import is_within
from autopilot.taskqueue import Queue

_spec = importlib.util.spec_from_file_location("brain_app_under_test", ROOT / "app.py")
app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)


class QuietHandler(app.BrainHandler):
    def log_message(self, *args):
        pass


class WebConsoleCase(BrainTestCase):
    def setUp(self):
        super().setUp()
        env = {"BRAIN_HOME": str(self.cfg.home), "BRAIN_PROJECTS_ROOT": str(self.cfg.projects_root),
               "BRAIN_REGISTRY": str(self.cfg.registry_path), "BRAIN_VAR": str(self.cfg.var_dir),
               "BRAIN_HORIZON_DIR": str(self.protected)}
        self._env = mock.patch.dict(os.environ, env)
        self._env.start()
        # Heure figée hors créneau sacré, pour des tests déterministes à toute heure.
        self._sacred = mock.patch.object(wc, "sacred_window", return_value=(False, 0.0, 10 * 3600.0))
        self._sacred.start()
        self.legacy = self.tmp / "chat_history.json"
        self._hist = mock.patch.object(app, "HIST_FILE", self.legacy)
        self._hist.start()
        app._LEGACY_DONE["done"] = False
        with app.STATE_LOCK:
            for st in app.SPACE_STATES.values():
                st["busy"] = False
        create_project(self.cfg, "alpha", title="Projet Alpha", goal="Objectif ALPHA-SECRET.")
        create_project(self.cfg, "beta", title="Projet Beta", goal="Objectif BETA-SECRET.")
        self.alpha = self.cfg.projects_root / "alpha"
        self.beta = self.cfg.projects_root / "beta"
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}/brain/api"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        for p in (self._hist, self._sacred, self._env):
            p.stop()
        super().tearDown()

    # ---------- HTTP ----------
    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body):
        return self.call("POST", path, body)

    def wait_idle(self, project, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            _, st = self.get(f"/status?project={project}")
            if not st["busy"]:
                return st
            time.sleep(0.1)
        self.fail(f"l'espace {project} est resté occupé")

    def history(self, project):
        code, d = self.get(f"/history?project={project}")
        self.assertEqual(code, 200)
        return d["history"]


class SpacesAndIsolationTest(WebConsoleCase):
    def test_espaces_general_projets_et_protege(self):
        code, d = self.get("/spaces")
        self.assertEqual(code, 200)
        by_id = {s["id"]: s for s in d["spaces"]}
        self.assertEqual(list(by_id)[0], "general")
        self.assertEqual(by_id["general"]["title"], "💬 Chat Généraliste (Réflexion libre)")
        self.assertEqual(by_id["fidia-horizon"]["title"], "🔒 Fidia Horizon (Lecture seule — Vitrine protégée)")
        self.assertEqual(by_id["horizon-console"]["kind"], "console")
        for sp in by_id.values():
            self.assertTrue(sp["help"] and sp["example"].startswith("Ex. :"), sp["id"])
        self.assertIn("alpha", by_id)
        self.assertIn("beta", by_id)
        h = by_id["fidia-horizon"]
        self.assertTrue(h["readonly"])
        self.assertEqual(h["kind"], "protected")
        self.assertEqual(h["path"], str(self.protected))
        self.assertFalse(by_id["alpha"]["readonly"])
        self.assertEqual(by_id["alpha"]["allowed_paths"], [str(self.alpha)])

    def test_conversations_cloisonnees_par_projet(self):
        self.set_plan("fake", [{"stdout": "réponse pour alpha"}, {"stdout": "réponse pour beta"}])
        code, d = self.post("/chat", {"project": "alpha", "message": "Question ALPHA-Q1", "engine": "fake"})
        self.assertEqual(code, 200, d)
        self.assertTrue(d["ok"], d)
        self.wait_idle("alpha")
        ha = self.history("alpha")
        self.assertEqual([m["role"] for m in ha], ["user", "assistant"])
        self.assertIn("réponse pour alpha", ha[1]["text"])
        self.assertEqual(self.history("beta"), [])
        self.assertEqual(self.history("general"), [])
        self.assertEqual(self.history("fidia-horizon"), [])

        self.post("/chat", {"project": "beta", "message": "Question BETA-Q1", "engine": "fake"})
        self.wait_idle("beta")
        hb = self.history("beta")
        self.assertEqual(len(hb), 2)
        self.assertNotIn("ALPHA", json.dumps(hb))
        self.assertEqual(self.history("alpha"), ha)            # alpha inchangé
        # Le moteur de beta n'a reçu ni le fil ni le contexte d'alpha.
        p_beta = self.prompt("fake", 1)
        self.assertIn("BETA-SECRET", p_beta)
        self.assertNotIn("ALPHA-SECRET", p_beta)
        self.assertNotIn("ALPHA-Q1", p_beta)
        self.assertIn("ALPHA-SECRET", self.prompt("fake", 0))

    def test_fil_d_un_autre_projet_refuse(self):
        _, d = self.get("/history?project=alpha")
        tid_alpha = d["thread_id"]
        code, d = self.post("/thread/select", {"project": "beta", "thread_id": tid_alpha})
        self.assertEqual(code, 400)
        self.assertIn("n'appartient pas", d["error"])
        with self.assertRaises(wc.ThreadMismatch):
            app.chat_store().append("beta", {"role": "user", "text": "intrus"}, tid_alpha)
        with self.assertRaises(wc.ThreadMismatch):
            app.chat_store().history("beta", tid_alpha)

    def test_nouveau_fil_conserve_l_ancien(self):
        app.append_msg("alpha", {"role": "user", "text": "premier fil"})
        code, d = self.post("/clear", {"project": "alpha"})
        self.assertEqual(code, 200)
        self.assertEqual(self.history("alpha"), [])
        _, t = self.get("/threads?project=alpha")
        self.assertEqual(len(t["threads"]), 2)
        old = next(x for x in t["threads"] if not x["active"])
        self.assertEqual(old["messages"], 1)
        code, d = self.post("/thread/select", {"project": "alpha", "thread_id": old["id"]})
        self.assertEqual(code, 200)
        self.assertEqual(d["history"][0]["text"], "premier fil")
        self.assertEqual(self.history("beta"), [])

    def test_espace_inconnu_refuse(self):
        self.assertEqual(self.get("/history?project=inconnu")[0], 400)
        self.assertEqual(self.get("/status?project=inconnu")[0], 400)
        self.assertEqual(self.post("/chat", {"project": "inconnu", "message": "x", "engine": "fake"})[0], 400)
        self.assertEqual(self.post("/clear", {"project": "../alpha"})[0], 400)

    def test_ancien_fil_json_repris_dans_la_console_horizon_seulement(self):
        self.legacy.write_text(json.dumps([{"role": "user", "text": "ancien message", "time": "09:00:00"},
                                           {"role": "assistant", "engine": "claude", "text": "ancienne réponse"}]))
        before = self.legacy.read_bytes()
        h = self.history("horizon-console")
        self.assertEqual([m["text"] for m in h], ["ancien message", "ancienne réponse"])
        self.assertEqual(self.history("general"), [])           # le Chat Généraliste démarre vierge
        self.assertEqual(self.history("alpha"), [])
        self.assertEqual(self.legacy.read_bytes(), before)      # fichier d'origine intact
        app._LEGACY_DONE["done"] = False
        self.assertEqual(len(self.history("horizon-console")), 2)   # jamais importé deux fois

    def test_fils_de_l_ancien_general_migres_vers_la_console(self):
        st = wc.ChatStore(self.cfg.db_path)
        st.append("general", {"role": "user", "text": "fil de l'ancienne console"})
        app._LEGACY_DONE["done"] = False
        self.assertEqual([m["text"] for m in self.history("horizon-console")], ["fil de l'ancienne console"])
        self.assertEqual(self.history("general"), [])
        app.append_msg("general", {"role": "user", "text": "nouvelle réflexion"})
        app._LEGACY_DONE["done"] = False                         # migration jamais rejouée
        self.assertEqual([m["text"] for m in self.history("general")], ["nouvelle réflexion"])

    def test_occupation_par_espace(self):
        self.assertTrue(app.claim_space("alpha", "travail", "fake"))
        try:
            _, st = self.get("/status?project=beta")
            self.assertFalse(st["busy"])
            self.assertIn("alpha", st["busy_spaces"])
            code, d = self.post("/chat", {"project": "alpha", "message": "x", "engine": "fake"})
            self.assertEqual(d["error"], "Busy")
        finally:
            app.set_brain_state(False, project="alpha")

    def test_chat_refuse_si_le_runner_travaille_sur_le_projet(self):
        q = Queue(self.cfg.db_path)
        tid = q.list("alpha")[0].id
        q.claim(tid, "fake")
        code, d = self.post("/chat", {"project": "alpha", "message": "x", "engine": "fake"})
        self.assertEqual(code, 409)
        self.assertEqual(d["error"], "RUNNER_SUR_CE_PROJET")
        self.assertEqual(self.history("alpha"), [])

    def test_triptyque_reserve_au_chat_general_et_moteur_inconnu(self):
        self.assertEqual(self.post("/triad", {"project": "alpha", "task": "x"})[0], 400)
        code, d = self.post("/chat", {"project": "alpha", "message": "x", "engine": "inexistant"})
        self.assertEqual((code, d["error"]), (400, "MOTEUR_INCONNU"))


class ContextAndReadOnlyTest(WebConsoleCase):
    def test_contexte_local_injecte(self):
        (self.alpha / "REFERENTIEL_PEDAGOGIQUE.md").write_text("Référentiel PEDAGO-ALPHA\n")
        sp = wc.space("alpha")
        prompt = wc.chat_prompt(sp, "ma demande", [])
        self.assertIn("ALPHA-SECRET", prompt)                    # PROJECT.md
        self.assertIn("Prochaine étape exacte", prompt)          # STATE.md
        self.assertIn("PEDAGO-ALPHA", prompt)                    # REFERENTIEL_PEDAGOGIQUE.md
        self.assertIn(str(self.alpha), prompt)
        self.assertNotIn("BETA-SECRET", prompt)
        self.assertIn("ma demande", prompt)

    def test_projet_ecriture_limitee_au_perimetre(self):
        ex = wc.chat_execution(wc.space("alpha"), "fake")
        self.assertEqual(ex["project_writable"], [str(self.alpha)])
        self.assertIn(str(self.alpha / ".git"), ex["readonly"])
        self.assertEqual(ex["cwd"], str(self.alpha))
        for w in ex["writable"]:
            self.assertFalse(is_within(w, self.protected), w)
            self.assertFalse(is_within(w, self.beta), w)

    def test_depot_protege_en_lecture_seule_physique(self):
        sp = wc.space("fidia-horizon")
        ex = wc.chat_execution(sp, "fake")
        self.assertEqual(ex["project_writable"], [])
        self.assertTrue(ex["sandbox"])                            # jamais sans enveloppe
        self.assertIn(str(self.protected), ex["readonly"])
        for w in ex["writable"]:
            self.assertFalse(is_within(w, self.protected) or is_within(self.protected, w), w)
        prompt = wc.chat_prompt(sp, "lis STATE.md", [])
        self.assertIn("LECTURE SEULE", prompt)
        self.assertIn("production", prompt)                       # STATE.md du faux Horizon

        seen = {}

        def fake_run(cmd, **kw):
            seen.update(kw)
            from autopilot.sandbox import RunResult
            return RunResult(0, "lu sans écrire", False, 0.1)
        self.assertEqual(wc.run_space_engine(sp, "fake", "x", 60, run=fake_run), "lu sans écrire")
        self.assertTrue(seen["sandbox"])
        self.assertFalse(any(is_within(w, self.protected) for w in seen["writable"]))

    def test_chat_dans_l_espace_protege_par_http(self):
        calls = []

        def fake_engine(sp, engine, prompt, timeout_s, c=None, run=None):
            calls.append((sp["id"], sp["readonly"], prompt))
            return "réponse en lecture seule"
        with mock.patch.object(wc, "run_space_engine", fake_engine):
            code, d = self.post("/chat", {"project": "fidia-horizon", "message": "état ?", "engine": "fake"})
            self.assertEqual(code, 200, d)
            self.wait_idle("fidia-horizon")
        self.assertEqual(calls[0][:2], ("fidia-horizon", True))
        self.assertEqual([m["text"] for m in self.history("fidia-horizon")], ["état ?", "réponse en lecture seule"])
        self.assertEqual(self.history("general"), [])
        # Le dépôt protégé n'a pas bougé.
        self.assertEqual(subprocess.run(["git", "-C", str(self.protected), "status", "--porcelain"],
                                        capture_output=True, text=True).stdout, "")


class AutopilotApiTest(WebConsoleCase):
    def test_status(self):
        code, d = self.get("/autopilot/status")
        self.assertEqual(code, 200)
        self.assertEqual(d["runner"]["state"], "arrêté")
        self.assertEqual({e["name"] for e in d["engines"]}, {"fake", "fake2", "fake3"})
        self.assertIn("alerts", d)
        self.assertIn("runs", d["metrics"])
        ids = {p["id"]: p for p in d["projects"]}
        self.assertEqual(ids["alpha"]["counts"].get("pending"), 1)
        self.assertTrue(ids["fidia-horizon"]["readonly"])
        self.assertNotIn("general", ids)

    def test_detail_projet_et_protege(self):
        code, d = self.get("/autopilot/projects/alpha")
        self.assertEqual(code, 200)
        self.assertEqual(d["allowed_paths"], [str(self.alpha)])
        self.assertFalse(d["readonly"])
        self.assertIn("ALPHA-SECRET", d["project_md"])
        self.assertIn("Prochaine étape exacte", d["state_md"])
        self.assertEqual(len(d["tasks"]), 1)
        self.assertEqual(d["duels"], [])
        code, d = self.get("/autopilot/projects/fidia-horizon")
        self.assertEqual(code, 200)
        self.assertTrue(d["readonly"])
        self.assertEqual(d["mode"], "lecture seule")
        self.assertEqual(d["tasks"], [])
        self.assertEqual(self.get("/autopilot/projects/inconnu")[0], 404)
        self.assertEqual(self.get("/autopilot/projects/general")[0], 404)
        self.assertEqual(self.get("/autopilot/inconnu")[0], 404)

    def test_taches_ajout_relance_annulation(self):
        code, d = self.post("/autopilot/tasks", {"project_id": "alpha", "action": "add", "title": "Nouvelle tâche"})
        self.assertEqual(code, 200, d)
        tid = d["task_id"]
        q = Queue(self.cfg.db_path)
        self.assertEqual(q.get(tid).project_id, "alpha")
        self.assertEqual(self.post("/autopilot/tasks", {"project_id": "alpha", "action": "cancel", "task_id": tid})[0], 200)
        self.assertEqual(q.get(tid).status, "cancelled")
        self.assertEqual(self.post("/autopilot/tasks", {"project_id": "alpha", "action": "retry", "task_id": tid})[0], 200)
        self.assertEqual(q.get(tid).status, "pending")
        # Tâche d'un autre projet : refusée (cloisonnement).
        code, d = self.post("/autopilot/tasks", {"project_id": "beta", "action": "cancel", "task_id": tid})
        self.assertEqual(code, 404)
        self.assertEqual(q.get(tid).status, "pending")
        self.assertEqual(self.post("/autopilot/tasks", {"project_id": "alpha", "action": "add", "title": " "})[0], 400)
        q.claim(tid, "fake")
        self.assertEqual(self.post("/autopilot/tasks", {"project_id": "alpha", "action": "cancel", "task_id": tid})[0], 409)

    def test_lecture_seule_et_general_refusent_toute_ecriture(self):
        q = Queue(self.cfg.db_path)
        n = len(q.list())
        for path, body in (("/autopilot/tasks", {"action": "add", "title": "x"}),
                           ("/autopilot/compete", {"task_id": 1}),
                           ("/autopilot/compete-accept", {"task_id": 1, "engine": "fake"}),
                           ("/autopilot/compete-abandon", {"task_id": 1}),
                           ("/autopilot/control", {"action": "start"})):
            code, d = self.post(path, dict(body, project_id="fidia-horizon"))
            self.assertEqual((code, d["error"]), (403, "LECTURE_SEULE"), path)
            code, d = self.post(path, dict(body, project_id="general"))
            self.assertEqual(code, 400, path)
        self.assertEqual(len(q.list()), n)
        code, d = self.post("/autopilot/projects", {"project_id": "fidia-horizon"})
        self.assertEqual(code, 400)
        self.assertEqual(self.post("/autopilot/projects", {"project_id": "general"})[0], 400)

    def test_control_reutilise_la_commande_brain(self):
        seen = []
        with mock.patch.object(wc.cli, "cmd_start", lambda a: seen.append(("start", a.projet)) or print("démarré")), \
                mock.patch.object(wc.cli, "cmd_stop", lambda a: seen.append(("stop", a.maintenant))):
            code, d = self.post("/autopilot/control", {"action": "start", "project_id": "alpha"})
            self.assertEqual(code, 200)
            self.assertEqual(d["message"], "démarré")
            self.post("/autopilot/control", {"action": "start"})
            self.post("/autopilot/control", {"action": "stop", "now": True})
        self.assertEqual(seen, [("start", "alpha"), ("start", None), ("stop", True)])
        self.assertEqual(self.post("/autopilot/control", {"action": "boom"})[0], 400)
        self.assertEqual(self.post("/autopilot/control", {"action": "start", "project_id": "inconnu"})[0], 404)

    def test_creation_de_projet(self):
        code, d = self.post("/autopilot/projects", {"project_id": "gamma", "title": "Gamma", "goal": "But",
                                                    "tasks": "Tâche 1\nTâche 2"})
        self.assertEqual(code, 200, d)
        self.assertTrue((self.cfg.projects_root / "gamma" / "PROJECT.md").is_file())
        self.assertEqual(len(Queue(self.cfg.db_path).list("gamma")), 2)
        self.assertIn("gamma", [s["id"] for s in self.get("/spaces")[1]["spaces"]])
        self.assertEqual(self.post("/autopilot/projects", {"project_id": "Gamma Bad"})[0], 400)
        self.assertEqual(self.post("/autopilot/projects", {"project_id": "gamma"})[0], 400)

    def test_duel_lance_en_tache_systeme_puis_suivi(self):
        tid = Queue(self.cfg.db_path).list("alpha")[0].id
        argvs = []

        def fake_launch(argv):
            argvs.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        with mock.patch.object(wc, "launch_unit", fake_launch), mock.patch.object(wc, "unit_active", lambda u: True):
            code, d = self.post("/autopilot/compete", {"project_id": "alpha", "task_id": tid, "engines": "fake,fake2"})
            self.assertEqual(code, 200, d)
            argv = argvs[0]
            i = argv.index(str(self.cfg.home / "brain"))
            self.assertEqual(argv[i:i + 6], [str(self.cfg.home / "brain"), "compete", "alpha", str(tid),
                                             "--moteurs", "fake,fake2"])
            self.assertIn(f"BRAIN_VAR={self.cfg.var_dir}", argv)
            _, st = self.get("/autopilot/status")
            self.assertEqual([(c["project_id"], c["task_id"]) for c in st["competitions"]], [("alpha", tid)])
            _, det = self.get("/autopilot/projects/alpha")
            self.assertEqual(len(det["competitions"]), 1)
            code, d = self.post("/autopilot/compete", {"project_id": "alpha", "task_id": tid})
            self.assertEqual((code, d["error"]), (409, "DUEL_EN_COURS"))
            # Tâche d'un autre projet / moteur inconnu : refus.
            self.assertEqual(self.post("/autopilot/compete", {"project_id": "beta", "task_id": tid})[0], 404)
        with mock.patch.object(wc, "unit_active", lambda u: False):
            _, st = self.get("/autopilot/status")
            self.assertEqual(st["competitions"], [])             # marqueur effacé à la fin de l'unité
            self.assertEqual(self.post("/autopilot/compete", {"project_id": "alpha", "task_id": tid,
                                                              "engines": "inconnu,fake"})[0], 400)

    def test_duel_refuse_si_runner_actif(self):
        tid = Queue(self.cfg.db_path).list("alpha")[0].id
        with mock.patch.object(wc, "runner_pid", lambda p: 4242):
            code, d = self.post("/autopilot/compete", {"project_id": "alpha", "task_id": tid})
        self.assertEqual((code, d["error"]), (409, "RUNNER_ACTIF"))

    def test_resultat_de_duel_affiche_et_validation(self):
        tid = Queue(self.cfg.db_path).list("alpha")[0].id
        res = wc.compete_mod.Result("alpha", tid, "abc", [
            wc.compete_mod.Candidate("fake", "/wt/a", "b/a", status="valide", valid=True, verify_ok=True),
            wc.compete_mod.Candidate("fake2", "/wt/b", "b/b", status="tests KO")], "fake", "grille objective",
            "seul candidat valide", time.time())
        self.cfg.compete_dir.mkdir(parents=True, exist_ok=True)
        wc.compete_mod.result_path(self.cfg, "alpha", tid).write_text(res.to_json())
        _, det = self.get("/autopilot/projects/alpha")
        self.assertEqual(det["duels"][0]["winner"], "fake")
        self.assertEqual(det["duels"][0]["state"], "à valider")
        self.assertEqual(self.get("/autopilot/projects/beta")[1]["duels"], [])
        seen = []
        with mock.patch.object(wc.compete_mod, "accept",
                               lambda c, p, t, e, keep=False, log=None: seen.append((p, t, e)) or "f" * 40):
            code, d = self.post("/autopilot/compete-accept", {"project_id": "alpha", "task_id": tid, "engine": "fake"})
        self.assertEqual(code, 200, d)
        self.assertEqual(seen, [("alpha", tid, "fake")])
        # Sans duel enregistré : erreur explicite de compete.accept.
        code, d = self.post("/autopilot/compete-accept", {"project_id": "beta", "task_id": 999, "engine": "fake"})
        self.assertEqual(code, 409)
        self.assertIn("aucune compétition", d["error"])

    def test_conseiller(self):
        code, d = self.post("/autopilot/advise", {"project_id": "alpha", "task": "corriger un bug d'affichage"})
        self.assertEqual(code, 200, d)
        self.assertEqual(d["category"], "bug")
        self.assertTrue(d["ranking"])
        self.assertIn(d["ranking"][0]["engine"], {"fake", "fake2", "fake3"})
        self.assertTrue(d["verdict"])
        self.assertEqual(self.post("/autopilot/advise", {"project_id": "alpha"})[0], 400)
        self.assertEqual(self.post("/autopilot/advise", {"project_id": "inconnu", "task": "x"})[0], 404)

    def test_json_invalide(self):
        req = urllib.request.Request(self.base + "/autopilot/tasks", data=b"{pas du json", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(cm.exception.code, 400)



def git_clean(path):
    return subprocess.run(["git", "-C", str(path), "status", "--porcelain"], capture_output=True, text=True).stdout == ""


class VocabularyTest(unittest.TestCase):
    """Le vocabulaire clair est bien celui de l'interface (et le jargon a disparu des intitulés principaux)."""
    html = (ROOT / "index.html").read_text(encoding="utf-8")

    def test_intitules(self):
        for label in ("🧪 Atelier (Tester, documenter &amp; cadrer)", "🤖 Robot Ouvrier (Exécution automatique)",
                      "⚙️ Réglages &amp; Système", "🚀 Transformer en nouveau projet",
                      "📋 Envoyer en mission au Robot Ouvrier", "📄 Ajouter un document ou une idée au projet",
                      "🔄 Vérifier / Mettre à jour les modèles", "⛽ Jauge de carburant", "🏁 Matchs entre IA",
                      "🧭 Demander conseil au Conseiller", "Intégrer dans le projet"):
            self.assertIn(label, self.html, label)

    def test_jargon_retire_des_intitules(self):
        for old in ("Runner de l'autopilote", "Autopilote, Tâches &amp; Compétition", "Atelier / Chat du projet",
                    "Duels (compétition entre moteurs)", "File des tâches du projet"):
            self.assertNotIn(old, self.html, old)

    def test_mini_exemples_integres(self):
        self.assertGreaterEqual(self.html.count("Ex. :"), 12)

    def test_radar_dans_le_tiroir_systeme(self):
        drawer = self.html.index('id="sys-drawer"')
        self.assertTrue(drawer < self.html.index('id="radar-panel"') < self.html.index("</details>", drawer))


class FreeChatTest(WebConsoleCase):
    def test_chat_generaliste_sans_fichier_ni_projet(self):
        calls = []

        def fake_engine(sp, engine, prompt, timeout_s, c=None, run=None, free=False):
            calls.append((sp["id"], engine, free, prompt))
            return "Voici 3 idées structurées."
        with mock.patch.object(wc, "run_space_engine", fake_engine):
            code, d = self.post("/chat", {"project": "general", "message": "Idées pour une newsletter patrimoniale ?",
                                          "engine": "fake"})
            self.assertEqual(code, 200, d)
            self.wait_idle("general")
        sp_id, engine, free, prompt = calls[0]
        self.assertEqual((sp_id, engine, free), ("general", "fake", True))
        self.assertIn("newsletter patrimoniale", prompt)
        for leak in ("ALPHA-SECRET", "BETA-SECRET", "AUDIT TEMPS RÉEL", "PROJECT.md", "STATE.md", "/srv/fidia-horizon"):
            self.assertNotIn(leak, prompt)
        self.assertEqual([m["text"] for m in self.history("general")][-1], "Voici 3 idées structurées.")
        self.assertEqual(self.history("horizon-console"), [])

    def test_execution_libre_sans_dossier_ouvert_en_ecriture(self):
        ex = wc.free_execution("fake")
        self.assertTrue(ex["sandbox"])
        self.assertEqual(ex["project_writable"], [])
        self.assertEqual(ex["cwd"], str(self.cfg.var_dir / "chat-libre"))
        for w in ex["writable"]:
            for forbidden in (self.alpha, self.beta, self.protected, ex["cwd"]):
                self.assertFalse(is_within(w, forbidden) or is_within(forbidden, w), (w, forbidden))

    def test_outils_d_action_retires(self):
        claude = ["/root/.local/bin/claude", "-p", "--allowedTools", "Bash,Read,Grep,Glob,Edit,Write",
                  "--output-format", "text"]
        out = wc.notools_cmd("claude", claude)
        self.assertNotIn("--allowedTools", out)
        self.assertNotIn("Bash,Read,Grep,Glob,Edit,Write", out)
        self.assertEqual(out[-2:], ["--tools", ""])
        codex = ["/home/codex/.local/bin/codex", "exec", "-m", "x", "--sandbox", "danger-full-access", "-"]
        self.assertEqual(wc.notools_cmd("codex", codex)[5], "read-only")
        self.assertNotIn("danger-full-access", wc.notools_cmd("codex", codex))

    def test_moteur_libre_choisi_et_cloisonne(self):
        code, d = self.post("/chat", {"project": "general", "message": "x", "engine": "inexistant"})
        self.assertEqual((code, d["error"]), (400, "MOTEUR_INCONNU"))
        self.assertEqual(self.post("/triad", {"project": "general", "task": "x"})[0], 400)


@unittest.skipUnless(os.geteuid() == 0 and Path("/run/systemd/system").exists(), "enveloppe systemd requise")
class FreeChatRealSandboxTest(WebConsoleCase):
    """Preuve physique : dans l'enveloppe réelle, le moteur du Chat Généraliste ne peut créer aucun fichier."""
    sandbox = True
    tmp_base = str(ROOT / "var" / "tests")

    def test_ecriture_impossible(self):
        self.set_plan("fake", [{"write": {"intrus.txt": "x", str(self.alpha / "intrus.txt"): "x"}, "stdout": "fait"}])
        out = wc.run_space_engine(wc.space("general"), "fake", "écris un fichier", 120, free=True)
        self.assertIn("erreur", out)
        self.assertFalse((self.cfg.var_dir / "chat-libre" / "intrus.txt").exists())
        self.assertFalse((self.alpha / "intrus.txt").exists())


ANALYSE_OK = json.dumps({"verdict": "complementaire", "resume": "Des idées de quiz.",
                         "existant": [{"fichier": "PROJECT.md", "section": "Objectif", "extrait": "Objectif ALPHA-SECRET."}],
                         "plan": "Ajouter une section Quiz dans PROJECT.md.", "mission": "Créer l'écran de quiz.",
                         "angles": []})


class ApportsTest(WebConsoleCase):
    def analyse(self, project, text, title="Idées de quiz", reply=ANALYSE_OK, filename=None):
        calls = []

        def fake_engine(sp, engine, prompt, timeout_s, c=None, run=None, free=False):
            calls.append((sp["id"], free, prompt))
            return reply
        with mock.patch.object(wc, "run_space_engine", fake_engine):
            code, d = self.post("/apports/analyse", {"project": project, "title": title, "text": text,
                                                     "filename": filename, "engine": "fake"})
            self.assertEqual(code, 200, d)
            self.wait_idle(project)
        _, lst = self.get(f"/apports?project={project}")
        a = next(x for x in lst["apports"] if x["id"] == d["id"])
        self.assertEqual(a["status"], "analyse", a)
        return a, calls

    def test_analyse_sans_ecriture_et_avis_en_3_points(self):
        a, calls = self.analyse("alpha", "Proposer un quiz de 10 questions sur la négociation, avec score final.")
        an = a["analysis"]
        self.assertEqual(an["verdict"], "complementaire")
        self.assertEqual(an["verdict_fr"], "Complémentaire")
        self.assertEqual(an["existant"][0]["fichier"], "PROJECT.md")
        self.assertIn("Quiz", an["plan"])
        sp_id, free, prompt = calls[0]
        self.assertEqual((sp_id, free), ("alpha", True))           # moteur sans outils
        self.assertIn("ALPHA-SECRET", prompt)                        # documents du projet donnés en lecture
        self.assertNotIn("BETA-SECRET", prompt)
        self.assertIn("score final", prompt)
        self.assertTrue(git_clean(self.alpha))                       # aucune écriture avant le clic
        self.assertFalse((self.alpha / "docs" / "apports").exists())

    def test_integration_document_journal_mission_commit(self):
        a, _ = self.analyse("alpha", "Proposer un quiz de 10 questions sur la négociation.")
        code, d = self.post("/apports/integrate", {"project": "alpha", "id": a["id"]})
        self.assertEqual(code, 200, d)
        f = self.alpha / d["path"]
        self.assertTrue(f.is_file())
        self.assertTrue(d["path"].startswith("docs/apports/"))
        body = f.read_text()
        self.assertIn("quiz de 10 questions", body)
        self.assertIn("Complémentaire", body)
        self.assertIn("empreinte :", body)
        state = (self.alpha / "STATE.md").read_text()
        self.assertIn(d["path"], state)
        self.assertLess(state.index(d["path"]), state.index("## 3."))      # dans la section Journal
        t = Queue(self.cfg.db_path).get(d["task_id"])
        self.assertEqual((t.project_id, t.status), ("alpha", "pending"))
        self.assertIn("Créer l'écran de quiz", t.prompt)
        self.assertTrue(git_clean(self.alpha))                               # commité
        log = subprocess.run(["git", "-C", str(self.alpha), "log", "-1", "--format=%s %D"], capture_output=True,
                             text=True).stdout
        self.assertIn("apport", log)
        self.assertIn("brain/alpha", log)
        self.assertEqual(self.post("/apports/integrate", {"project": "alpha", "id": a["id"]})[0], 409)   # pas deux fois
        self.assertEqual(self.post("/apports/integrate", {"project": "beta", "id": a["id"]})[0], 404)    # cloisonnement

    def test_redondance_detectee_sans_appel_moteur(self):
        text = "Proposer un quiz de 10 questions sur la négociation, chaque question notée sur 2 points."
        a, _ = self.analyse("alpha", text)
        self.assertEqual(self.post("/apports/integrate", {"project": "alpha", "id": a["id"]})[0], 200)
        b, calls = self.analyse("alpha", text + "  ")
        self.assertEqual(calls, [])                                  # doublon : verdict sans IA
        self.assertEqual(b["analysis"]["verdict"], "redondant")
        self.assertTrue(b["analysis"]["doublon"].startswith("docs/apports/"))
        self.assertEqual(b["analysis"]["existant"][0]["fichier"], b["analysis"]["doublon"])

    def test_precontrole_cite_les_passages_proches_et_angles(self):
        (self.alpha / "PROJECT.md").write_text(
            "# Projet\n\n## Débriefing\nÉvaluation structurée des entraînements oraux avec axes d'amélioration "
            "concrets, grille de notation détaillée, retours personnalisés après chaque séance.\n")
        subprocess.run(["git", "-C", str(self.alpha), "commit", "-qam", "doc", "--author", "t <t@t>"],
                       capture_output=True, env=dict(os.environ, GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))
        reply = json.dumps({"verdict": "redondant", "resume": "Grille de débriefing.", "existant": [],
                            "plan": "", "mission": "", "angles": ["Débriefing par un pair", "Auto-évaluation vidéo"]})
        a, calls = self.analyse("alpha", "Grille de notation détaillée pour l'évaluation structurée des entraînements "
                                         "oraux, avec retours personnalisés et axes d'amélioration concrets.", reply=reply)
        an = a["analysis"]
        self.assertEqual(an["verdict"], "redondant")
        self.assertEqual(an["precontrole"][0]["fichier"], "PROJECT.md")
        self.assertEqual(an["precontrole"][0]["section"], "Débriefing")
        self.assertEqual(an["existant"][0]["section"], "Débriefing")      # repris du pré-contrôle
        self.assertEqual(len(an["angles"]), 2)
        self.assertIn("PRÉ-CONTRÔLE", calls[0][2])

    def test_reponse_illisible_du_moteur_verdict_de_secours(self):
        a, _ = self.analyse("alpha", "Une idée totalement nouvelle sur la météo martienne.", reply="pas de JSON")
        self.assertEqual(a["analysis"]["verdict"], "nouveau")
        self.assertEqual(a["analysis"]["avis_brut"], "pas de JSON")

    def test_lecture_seule_horizon_analyse_permise_integration_interdite(self):
        a, calls = self.analyse("fidia-horizon", "Note sur la production.")
        self.assertIn("production", calls[0][2])                     # STATE.md du faux Horizon comparé
        code, d = self.post("/apports/integrate", {"project": "fidia-horizon", "id": a["id"]})
        self.assertEqual((code, d["error"]), (403, "LECTURE_SEULE"))
        self.assertTrue(git_clean(self.protected))
        self.assertFalse((self.protected / "docs").exists())

    def test_refus_d_integration(self):
        a, _ = self.analyse("general", "Idée libre : un outil de suivi de rendez-vous.")
        self.assertEqual(self.post("/apports/integrate", {"project": "general", "id": a["id"]})[0], 400)
        b, _ = self.analyse("alpha", "Quiz sur la négociation.")
        (self.alpha / "brouillon.txt").write_text("travail non validé")
        code, d = self.post("/apports/integrate", {"project": "alpha", "id": b["id"]})
        self.assertEqual(code, 409)
        self.assertIn("non validé", d["error"])
        (self.alpha / "brouillon.txt").unlink()
        q = Queue(self.cfg.db_path)
        q.claim(q.list("alpha")[0].id, "fake")
        self.assertEqual(self.post("/apports/integrate", {"project": "alpha", "id": b["id"]})[0], 409)
        self.assertFalse((self.alpha / "docs").exists())

    def test_validation_des_apports(self):
        for body, why in (({"text": "x", "filename": "virus.exe"}, "type"), ({"text": "   "}, "vide"),
                          ({"text": "e" * 1_100_000}, "volumineux")):
            code, d = self.post("/apports/analyse", dict(body, project="alpha", engine="fake"))
            self.assertEqual(code, 400, why)
            self.assertIn(why, d["error"])
        self.assertEqual(self.post("/apports/analyse", {"project": "horizon-console", "text": "x", "engine": "fake"})[0], 400)
        self.assertEqual(self.post("/apports/analyse", {"project": "inconnu", "text": "x", "engine": "fake"})[0], 400)

    def test_transformer_en_nouveau_projet(self):
        a, _ = self.analyse("general", "Idée : un outil de suivi des rendez-vous clients avec rappels.", title="Suivi RDV",
                            reply=json.dumps({"verdict": "nouveau", "resume": "Outil de suivi.", "plan": "Créer un MVP."}))
        code, d = self.post("/autopilot/projects", {"project_id": "suivi-rdv", "title": "Suivi RDV",
                                                    "seed_apport_id": a["id"]})
        self.assertEqual(code, 200, d)
        pdir = self.cfg.projects_root / "suivi-rdv"
        f = pdir / d["project"]["seed"]["path"]
        self.assertIn("rendez-vous clients", f.read_text())
        self.assertTrue(git_clean(pdir))
        # Texte de conversation transmis directement
        code, d = self.post("/autopilot/projects", {"project_id": "idee-deux", "seed_text": "**Clément** : une idée",
                                                    "seed_title": "Réflexion d'origine"})
        self.assertEqual(code, 200, d)
        self.assertIn("une idée", (self.cfg.projects_root / "idee-deux" / d["project"]["seed"]["path"]).read_text())
        # Un apport d'un projet ne peut pas servir de graine (cloisonnement)
        b, _ = self.analyse("alpha", "Quiz.")
        code, d = self.post("/autopilot/projects", {"project_id": "idee-trois", "seed_apport_id": b["id"]})
        self.assertEqual(code, 200)
        self.assertIn("introuvable", d["project"]["seed_error"])


class ModelsApiTest(WebConsoleCase):
    def test_lecture_et_lancement(self):
        code, d = self.get("/models")
        self.assertEqual(code, 200)
        self.assertIn("next_check_txt", d)
        started = []
        with mock.patch.object(wc.models_mod, "check", lambda c, do_ping=True: started.append(do_ping) or {}):
            code, d = self.post("/autopilot/models", {"action": "check"})
            self.assertEqual(code, 200)
            for _ in range(50):
                if not wc.MODELS_JOB["running"]:
                    break
                time.sleep(0.05)
        self.assertEqual(started, [True])
        code, d = self.post("/autopilot/models", {"action": "apply", "engine": "inconnu", "model": "x"})
        self.assertEqual(code, 409)
        self.assertEqual(self.post("/autopilot/models", {"action": "boom"})[0], 400)

    def test_etat_des_moteurs_affiche_le_modele(self):
        wc.models_mod._save(self.cfg, {"engines": {"fake": {"active": "modele-x-2", "recommended": "modele-x-3",
                                                           "recommended_why": "plus récent"}}})
        _, st = self.get("/autopilot/status")
        e = next(x for x in st["engines"] if x["name"] == "fake")
        self.assertEqual((e["active_model"], e["recommended"]), ("modele-x-2", "modele-x-3"))
        self.assertIn("models", st)



class GuideTest(WebConsoleCase):
    """« 📖 Guide d'utilisation » : présent dans la console, et identique à la section 0 de GUIDE_UTILISATION.md."""
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    md = (ROOT / "GUIDE_UTILISATION.md").read_text(encoding="utf-8")

    def test_bouton_et_fenetre_fermable(self):
        self.assertIn('id="guide-btn"', self.html)
        self.assertIn("📖 Guide d'utilisation", self.html)
        self.assertIn('id="guide-modal" role="dialog" aria-modal="true"', self.html)
        self.assertIn("ev.key === 'Escape' && !modal.hidden", self.html)        # Échap
        self.assertIn("back.addEventListener('click', close)", self.html)       # clic à côté
        self.assertIn("API_BASE + '/guide'", self.html)                          # texte servi, jamais recopié

    def test_route_identique_au_guide_ecrit(self):
        from autopilot import guide
        code, d = self.get("/guide")
        self.assertEqual(code, 200, d)
        ref = guide.parse(self.md)
        self.assertEqual(d["sections"], ref["sections"])
        self.assertEqual(d["version"], ref["version"])
        self.assertEqual(d["source"], "GUIDE_UTILISATION.md")
        # chaque phrase servie se retrouve mot pour mot dans le guide écrit
        for sec in d["sections"]:
            self.assertIn("### " + sec["title"], self.md)
            for card in sec["cards"]:
                self.assertIn("#### " + card["title"], self.md)
                for it in card["items"]:
                    self.assertIn(it["text"], self.md)

    def test_contenu_attendu(self):
        _, d = self.get("/guide")
        secs = {s["title"]: s for s in d["sections"]}
        steps = [c["title"] for c in next(s for t, s in secs.items() if "3 étapes" in t)["cards"]]
        self.assertEqual(len(steps), 3)
        for word, i in (("💬 Chat Généraliste", 0), ("🧪 Atelier", 1), ("🤖 Robot Ouvrier", 2)):
            self.assertIn(word, steps[i])
        espaces = next(s for t, s in secs.items() if "chaque espace" in t)["cards"]
        titres = [c["title"] for c in espaces]
        for name in ("💬 Chat Généraliste", "📁 Projets actifs", "🔒 Fidia Horizon (Lecture seule — Vitrine protégée)",
                     "🛠️ Console Horizon (historique)"):
            self.assertTrue(any(t.startswith(name) for t in titres), name)
        for card in espaces:     # « Comment demander » : à faire (avec une demande à copier) et à éviter
            kinds = [it["kind"] for it in card["items"]]
            self.assertIn({"kind": "label", "text": "Comment demander (exemples de prompts à copier)"}, card["items"])
            self.assertGreaterEqual(kinds.count("do"), 2, card["title"])
            self.assertGreaterEqual(kinds.count("dont"), 1, card["title"])
            for it in card["items"]:
                if it["kind"] == "do":
                    self.assertRegex(it["text"], r"«.+»")
        lex = " ".join(c["title"] for c in next(s for t, s in secs.items() if "lexique" in t)["cards"])
        for term in ("Mission", "Jauge de carburant", "Match entre IA", "Carnet de bord (STATE.md)"):
            self.assertIn(term, lex)

    def test_guide_illisible_message_clair(self):
        from autopilot import guide
        broken = self.tmp / "GUIDE.md"
        broken.write_text("# sans balises\n")
        d, code = guide.api(broken)
        self.assertEqual(code, 500)
        self.assertIn("guide-integre", d["error"])


class AppUrlTest(WebConsoleCase):
    def sp(self, pid):
        return next(s for s in self.get("/spaces")[1]["spaces"] if s["id"] == pid)

    def test_exposee_par_projet_avec_libelle_par_defaut(self):
        a = self.sp("alpha")
        self.assertEqual((a["app_url"], a["app_label"]), ("", "🌐 Ouvrir l'interface du projet"))
        self.assertNotIn("app_url", self.sp("general"))
        self.assertNotIn("app_url", self.sp("fidia-horizon"))
        create_project(self.cfg, "gamma", app_url="https://fidia.cloud/gamma/", app_label="🎤 Ouvrir Gamma")
        g = self.sp("gamma")
        self.assertEqual((g["app_url"], g["app_label"]), ("https://fidia.cloud/gamma/", "🎤 Ouvrir Gamma"))

    def test_creation_par_l_api(self):
        code, d = self.post("/autopilot/projects", {"project_id": "delta", "app_url": "https://fidia.cloud/delta/"})
        self.assertEqual(code, 200, d)
        self.assertEqual(self.sp("delta")["app_url"], "https://fidia.cloud/delta/")
        code, d = self.post("/autopilot/projects", {"project_id": "epsilon", "app_url": "javascript:alert(1)"})
        self.assertEqual(code, 400)
        self.assertFalse((self.cfg.projects_root / "epsilon").exists())     # rien créé si l'adresse est refusée

    def test_enregistrement_securise(self):
        before = self.cfg.registry_path.read_text()
        code, d = self.post("/autopilot/app-url", {"project_id": "alpha", "app_url": " https://fidia.cloud/alpha/ "})
        self.assertEqual(code, 200, d)
        self.assertEqual(d["app_url"], "https://fidia.cloud/alpha/")
        self.assertEqual(Path(d["backup"]).read_text(), before)              # copie du registre avant écriture
        self.assertTrue(is_within(d["backup"], self.cfg.var_dir))
        self.assertEqual(self.sp("alpha")["app_url"], "https://fidia.cloud/alpha/")
        self.assertEqual(self.sp("beta")["app_url"], "")                       # seul ce projet change
        self.assertIn("Registre des univers", self.cfg.registry_path.read_text())
        # retrait : adresse vide
        code, d = self.post("/autopilot/app-url", {"project_id": "alpha", "app_url": ""})
        self.assertEqual((code, d["app_url"]), (200, ""))
        self.assertNotIn("app_url", self.cfg.registry_path.read_text())

    def test_refus(self):
        before = self.cfg.registry_path.read_text()
        for url in ("javascript:alert(1)", "file:///etc/passwd", "https://moi:secret@fidia.cloud/", "https://x.fr/a b",
                    "https://x.fr/\"><script>", "ftp://fidia.cloud/", "fidia.cloud/oral", "https://" + "a" * 300):
            code, d = self.post("/autopilot/app-url", {"project_id": "alpha", "app_url": url})
            self.assertEqual(code, 400, url)
        code, d = self.post("/autopilot/app-url", {"project_id": "alpha", "app_url": "https://x.fr/", "app_label": "x" * 61})
        self.assertEqual(code, 400)
        self.assertEqual(self.post("/autopilot/app-url", {"project_id": "fidia-horizon", "app_url": "https://x.fr/"}),
                         (403, {"ok": False, "error": "LECTURE_SEULE",
                                "detail": "« fidia-horizon » est un dépôt protégé : aucune action d'écriture."}))
        for pid in ("general", "horizon-console"):
            self.assertEqual(self.post("/autopilot/app-url", {"project_id": pid, "app_url": "https://x.fr/"})[0], 400)
        self.assertEqual(self.post("/autopilot/app-url", {"project_id": "inconnu", "app_url": "https://x.fr/"})[0], 404)
        self.assertEqual(self.cfg.registry_path.read_text(), before)          # registre intact après tous les refus

    def test_boutons_dans_l_en_tete_du_projet(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="space-app" href="#" target="_blank" rel="noopener"', html)
        self.assertIn("🌐 Ouvrir l'application", html)
        self.assertIn("🔗 Définir l'URL de l'interface", html)
        self.assertIn("/^https?:\\/\\//i.test(url)", html)                    # jamais de lien non http(s)
        self.assertIn("apPost('app-url', ", html)                               # même route que l'API testée

    def test_cli_create_project_app_url(self):
        r = subprocess.run([str(ROOT / "brain"), "create-project", "zeta", "--app-url", "https://fidia.cloud/zeta/"],
                           capture_output=True, text=True, env=self.env(), timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Interface    : https://fidia.cloud/zeta/", r.stdout)
        self.assertEqual(self.sp("zeta")["app_url"], "https://fidia.cloud/zeta/")


class RealRegistryTest(unittest.TestCase):
    def test_oral_trainer_pointe_vers_le_relais_securise(self):
        import yaml
        data = yaml.safe_load((ROOT / "projects.yaml").read_text(encoding="utf-8"))
        ot = next((p for p in data["projects"] if p["id"] == "oral-trainer"), None)
        if ot is None:
            self.skipTest("oral-trainer absent du registre")
        self.assertEqual(ot.get("app_url"), "https://fidia.cloud/oral/")


if __name__ == "__main__":
    unittest.main()
