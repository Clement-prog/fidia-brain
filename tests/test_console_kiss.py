"""Test de fumée de la console unique (brain-kiss-1.0, 20/12/2026).

- la page se charge et ne contient que les 4 blocs (pas d'onglet, pas de jauge, pas de verrou codé en dur) ;
- le badge RW/RO vient du vrai test os.access (et /srv/fidia-horizon ressort en RW réel) ;
- Lancer / sortie stdout+stderr / Arrêter fonctionnent (commande injectée : aucun vrai agent n'est lancé) ;
- les entrées invalides et le créneau protégé sont refusés ;
- plus aucune trace de l'ancien module de création dans le code ;
- voyants « VPS/Base » (OK / WARN / CRIT, base injoignable) et « Travail » (Libre / En cours / Erreur), pastille
  orange clignotante seulement avec un travail actif, Arrêter seulement pour la console, créneau protégé distinct
  (GET /api/health + banc Chromium, API simulée).
Lecture seule sur le serveur réel : projects.yaml et les STATE.md sont seulement lus.
"""
import json
import os
import subprocess
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app  # noqa: E402

HORIZON = "/srv/fidia-horizon"


class Server:
    def __enter__(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}/brain/"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.srv.shutdown()
        self.srv.server_close()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def post(self, path, body, ctype="application/json"):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())


class TestPage(unittest.TestCase):
    def test_page_has_only_the_four_blocks(self):
        with Server() as s:
            code, html = s.get("")
        self.assertEqual(code, 200)
        for el in ('id="folder"', 'id="rw"', 'id="agent"', 'id="prompt"', 'id="run"', 'id="stop"',
                   'id="out"', 'id="autoscroll"', 'id="copy"', 'id="state"', 'id="state-reload"'):
            self.assertIn(el, html)
        self.assertIn('value="claude"', html)
        self.assertIn('value="codex"', html)
        self.assertIn("#FF8500", html)
        low = html.lower()
        for banned in ("vitrine", "lecture seule", "atelier", "robot ouvrier", 'role="tab"', "gauge", "jauge",
                       "stud" + "io", "<iframe"):
            self.assertNotIn(banned, low, banned)
        self.assertEqual(html.count("<section"), 2)     # Mission + Console ; barre = <header>, carnet = <details>
        self.assertEqual(html.count("<details"), 1)

    def test_head_like_curl_si(self):
        with Server() as s:
            req = urllib.request.Request(s.base, method="HEAD")
            with urllib.request.urlopen(req, timeout=10) as r:
                self.assertEqual(r.status, 200)
                self.assertIn("text/html", r.headers["Content-Type"])
                self.assertGreater(int(r.headers["Content-Length"]), 1000)
                self.assertEqual(r.read(), b"")

    def test_brain_without_slash_redirects(self):
        with Server() as s:
            req = urllib.request.Request(s.base[:-1])
            opener = urllib.request.build_opener(type("NoRedirect", (urllib.request.HTTPRedirectHandler,),
                                                      {"redirect_request": lambda *a, **k: None}))
            with self.assertRaises(urllib.error.HTTPError) as cm:
                opener.open(req, timeout=10)
        self.assertEqual(cm.exception.code, 301)
        self.assertEqual(cm.exception.headers["Location"], "/brain/")


class TestFolders(unittest.TestCase):
    def test_horizon_is_real_rw(self):
        with Server() as s:
            code, body = s.get("api/folders")
        self.assertEqual(code, 200)
        d = json.loads(body)
        by_path = {f["path"]: f for f in d["folders"]}
        self.assertIn(HORIZON, by_path)
        self.assertEqual(by_path[HORIZON]["rw"], os.access(HORIZON, os.W_OK))
        self.assertTrue(by_path[HORIZON]["rw"], "Horizon devrait être inscriptible (RW réel)")
        self.assertEqual(d["folders"][0]["path"], "auto")
        for f in d["folders"][1:]:
            self.assertEqual(f["rw"], os.access(f["path"], os.W_OK), f["path"])
        self.assertLessEqual({"claude", "codex", "gemini-helium", "gemini-carbon"}, {a["id"] for a in d["agents"]})
        self.assertNotIn("spec", d["agents"][0])                      # commande et environnement jamais exposés

    def test_inventory(self):
        by = {f["path"]: f for f in app.folders()}
        self.assertEqual(len(by), 12)
        for f in by.values():
            self.assertIn(f["status"], app.STATUSES)
            self.assertTrue(f["label"] and f["description"] and "\n" not in f["description"], f["path"])
        self.assertEqual({p: f["url"] for p, f in by.items() if f["url"]},
                         {HORIZON: "https://fidia.cloud/tv/", "/srv/fidia-brain": "https://fidia.cloud/brain/",
                          "/srv/projects/oral-trainer": "https://fidia.cloud/oral/"})
        # le classement d'affichage ne touche pas au statut lu par l'autopilote et la synchronisation GitHub
        self.assertTrue(all(p["status"] == "active" for p in app.registry().projects()))

    def test_badge_follows_os_access(self):
        with mock.patch.object(app.os, "access", return_value=False):
            self.assertTrue(all(f["rw"] is False for f in app.folders()))

    def test_state_md_and_unlisted_folder(self):
        with Server() as s:
            code, body = s.get("api/state?folder=" + str(ROOT))
            self.assertEqual(code, 200)
            d = json.loads(body)
            self.assertTrue(d["exists"])
            self.assertIn("STATE", d["text"][:200])
            self.assertEqual(s.get("api/state?folder=/etc")[0], 400)
            self.assertEqual(s.get("api/state?folder=")[0], 400)
            self.assertEqual(s.get("api/state?folder=/srv/fidia-brain/../../etc")[0], 400)


class TestRunStop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        app.JOB = app.Job()

    def tearDown(self):
        if app.JOB.running():
            app.JOB.stop()
            time.sleep(0.5)
        self.tmp.cleanup()

    def _wait(self, cond, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            out = app.JOB.output(0)
            if cond(out):
                return out
            time.sleep(0.1)
        self.fail(f"condition non atteinte : {app.JOB.output(0)}")

    def test_stdout_stderr_then_stop(self):
        cmd = ["/bin/sh", "-c", "cat; pwd; echo oups >&2; sleep 60"]
        res = app.JOB.start("claude", self.tmp.name, "bonjour\n", command=cmd)
        self.assertTrue(res["ok"])
        out = self._wait(lambda o: any(c["s"] == "err" for c in o["chunks"]))
        text_out = "".join(c["t"] for c in out["chunks"] if c["s"] == "out")
        self.assertIn("bonjour", text_out)
        self.assertIn(os.path.realpath(self.tmp.name), text_out)      # lancé dans le dossier cible
        self.assertTrue(out["running"])
        self.assertFalse(app.JOB.start("codex", self.tmp.name, "x", command=["true"])["ok"])  # un seul à la fois
        with Server() as s:
            code, d = s.post("api/stop", {})
        self.assertEqual(code, 200)
        self.assertTrue(d["ok"])
        out = self._wait(lambda o: not o["running"] and o["meta"]["ended"])
        self.assertTrue(out["meta"]["stopped"])
        with Server() as s:
            code, body = s.get("api/output?since=0")
        self.assertEqual(json.loads(body)["meta"]["agent"], "claude")

    def test_normal_exit_code(self):
        app.JOB.start("codex", self.tmp.name, "", command=["/bin/sh", "-c", "echo fini; exit 3"])
        out = self._wait(lambda o: not o["running"] and o["meta"]["ended"])
        self.assertEqual(out["meta"]["code"], 3)
        self.assertFalse(out["meta"]["stopped"])
        self.assertEqual(app.JOB.output(out["next"])["chunks"], [])       # reprise incrémentale

    def test_run_rejections_never_launch(self):
        with mock.patch.object(app.JOB, "start", side_effect=AssertionError("ne doit pas lancer")), Server() as s:
            ok = {"agent": "claude", "folder": str(ROOT), "prompt": "test"}
            self.assertEqual(s.post("api/run", dict(ok, agent="gemini"))[0], 400)
            self.assertEqual(s.post("api/run", dict(ok, folder="/etc"))[0], 400)
            self.assertEqual(s.post("api/run", dict(ok, folder=""))[0], 400)
            self.assertEqual(s.post("api/run", dict(ok, prompt="   "))[0], 400)
            self.assertEqual(s.post("api/run", ok, ctype="text/plain")[0], 415)
            with mock.patch.object(app, "sacred_window", return_value=(True, 0.0, 0.0)):
                code, d = s.post("api/run", ok)
            self.assertEqual(code, 423)
            self.assertTrue(d["confirm"])
            self.assertIn("23:25", d["error"])

    def test_protected_window_needs_explicit_confirmation(self):
        with mock.patch.object(app.JOB, "start", return_value={"ok": True, "id": 1}) as start, Server() as s, \
                mock.patch.object(app, "sacred_window", return_value=(True, 0.0, 0.0)):
            body = {"agent": "claude", "folder": "auto", "prompt": "x"}
            self.assertEqual(s.post("api/run", dict(body, confirm_protected="oui"))[0], 423)
            start.assert_not_called()
            self.assertEqual(s.post("api/run", dict(body, confirm_protected=True))[0], 200)
        self.assertEqual((start.call_args.args[1], start.call_args.kwargs["target"]), ("/srv", "auto"))

    def _launch(self, agent, **kw):
        """Lance avec un faux Popen ; renvoie (commande, texte reçu par l'agent)."""
        real, seen = subprocess.Popen, {}

        def fake(cmd, **k):
            seen["cmd"] = cmd
            return real(["cat"], **k)
        with mock.patch.object(app.subprocess, "Popen", side_effect=fake), \
                mock.patch.object(app, "readable", side_effect=lambda line: ("out", line)):      # cat renvoie l'entrée telle quelle
            self.assertTrue(app.JOB.start(agent, self.tmp.name, "MISSION", **kw)["ok"])
            out = self._wait(lambda o: o["meta"]["ended"])
        return seen["cmd"], "".join(c["t"] for c in out["chunks"])

    def test_every_agent_gets_the_dialogue_rule(self):
        for a in app.console_agents():
            cmd, text = self._launch(a["id"], target="auto")
            everything = " ".join(cmd) + text
            self.assertIn("RÈGLE DE DIALOGUE", everything, a["id"])
            self.assertIn("Mode Auto", everything, a["id"])
            self.assertIn("MISSION", text, a["id"])
            if a["id"].startswith("gemini"):
                self.assertIn(a["model"], cmd)
            else:
                self.assertNotIn("RÈGLE DE DIALOGUE", text, a["id"])  # vrai canal système

    def test_follow_up_carries_previous_exchange(self):
        app.JOB.start("claude", self.tmp.name, "QUESTION-1", command=["echo", "REPONSE-1"])
        self._wait(lambda o: o["meta"]["ended"])
        _, text = self._launch("claude", follow=True)
        self.assertIn("QUESTION-1", text)
        self.assertIn("REPONSE-1", text)
        self.assertEqual(len(app.JOB.thread), 2)
        _, text = self._launch("claude")                             # nouvelle mission : mémoire vide
        self.assertNotIn("QUESTION-1", text)

    def test_protected_window_is_told_to_the_agent(self):
        with mock.patch.object(app, "sacred_window", return_value=(True, 60.0, 0.0)):
            self.assertIn("CRÉNEAU PROTÉGÉ EN COURS", app.system_prompt("auto", "/srv", NOW))
        self.assertNotIn("CRÉNEAU PROTÉGÉ EN COURS", app.system_prompt("auto", "/srv", NOW))

    def test_gemini_stream_is_readable(self):
        ev = lambda **k: json.dumps({"event": "step_update", "step_update": k})  # noqa: E731
        self.assertEqual(app.readable(ev(step_type="agent_response", state="ACTIVE", text_delta="Bon")), ("out", "Bon"))
        self.assertEqual(app.readable(ev(step_type="tool", state="ACTIVE", tool_name="run_command",
                                         tool_info={"parameters": {"CommandLine": "ls"}})), ("err", "· run_command : ls\n"))
        self.assertIsNone(app.readable(json.dumps({"event": "init"})))
        self.assertIsNone(app.readable(json.dumps({"event": "result", "result": {"status": "SUCCESS"}})))
        self.assertIn("quota", app.readable(json.dumps({"event": "result", "result": {"status": "ERROR", "error": "quota"}}))[1])
        self.assertEqual(app.readable("texte brut\n"), ("out", "texte brut\n"))


class TestCleanup(unittest.TestCase):
    def test_no_trace_of_removed_module(self):
        word = "stud" + "io"
        hits = []
        for p in ROOT.rglob("*"):
            rel = p.relative_to(ROOT)
            if rel.parts[0] in (".git", "var", "history") or "__pycache__" in rel.parts or not p.is_file():
                continue
            if p.suffix not in (".py", ".html", ".js", ".css", ".yaml", ".service", ".timer", ".cjs"):
                continue
            if word in p.read_text(encoding="utf-8", errors="replace").lower():
                hits.append(str(rel))
        self.assertEqual(hits, [])
        self.assertFalse((ROOT / word).exists())


NOW = 1797780000.0          # dimanche 20/12/2026 15:40 UTC (hors créneau protégé)
GOOD_VPS = {"rw_horizon": True, "root_ro": False, "reboot_required": False, "services_down": []}
GOOD_DB = {"reachable": True, "last_bar_date": "2026-12-18", "horizon_health_status": "OK",
           "horizon_finished_at": "2026-12-18T23:41:30+00:00", "issues_count": 0, "quarantines_open": 0}


class TestHealthBadge(unittest.TestCase):
    def badge(self, vps=None, db=None, now=NOW):
        return app.compute_badge({**GOOD_VPS, **(vps or {})}, {**GOOD_DB, **(db or {})}, now)

    def test_ok(self):
        self.assertEqual(self.badge(), ("OK", []))

    def test_warn_cases(self):
        for vps, db, word in (({"reboot_required": True}, {}, "redémarrage"),
                              ({"rw_horizon": False}, {}, "inscriptible"),
                              ({}, {"quarantines_open": 2}, "quarantaine"),
                              ({}, {"issues_count": 1}, "anomalie"),
                              ({}, {"horizon_health_status": "WARN"}, "WARN"),
                              ({}, {"last_bar_date": "2026-12-10"}, "barre"),
                              ({}, {"horizon_finished_at": None}, "introuvable")):
            b, reasons = self.badge(vps, db)
            self.assertEqual(b, "WARN", (vps, db))
            self.assertIn(word, " ".join(reasons))

    def test_crit_cases_and_db_down(self):
        for vps, db, word in (({"root_ro": True}, {}, "lecture seule"),
                              ({"services_down": ["postgresql"]}, {}, "postgresql"),
                              ({}, {"reachable": False, "last_bar_date": None}, "injoignable"),
                              ({}, {"horizon_health_status": "KO"}, "KO")):
            b, reasons = self.badge(vps, db)
            self.assertEqual(b, "CRIT", (vps, db))
            self.assertIn(word, reasons[0])
        b, reasons = self.badge({"reboot_required": True}, {"reachable": False, "last_bar_date": None})
        self.assertEqual(b, "CRIT")                                  # le grave d'abord, l'avertissement ensuite
        self.assertEqual(reasons, ["base Horizon injoignable", "redémarrage système en attente"])

    def test_weekend_is_not_stale_but_missed_night_is(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        paris = ZoneInfo("Europe/Paris")
        sunday = datetime(2026, 12, 20, 17, 0, tzinfo=paris).timestamp()       # passage du samedi 00:25 présent
        self.assertEqual(self.badge(now=sunday)[0], "OK")
        tuesday = datetime(2026, 12, 22, 3, 0, tzinfo=paris).timestamp()       # passage du mardi 00:25 absent
        b, reasons = self.badge(now=tuesday)
        self.assertEqual(b, "WARN")
        self.assertIn("22/12", reasons[0])
        early = datetime(2026, 12, 22, 1, 30, tzinfo=paris).timestamp()        # passage en cours (marge 2 h)
        self.assertEqual(self.badge(now=early)[0], "OK")

    def test_parsers(self):
        block = ("<!-- HORIZON_HEALTH:BEGIN x -->\n> Barres · quarantaine ouverte 3 · Contributions · quarantaine 2\n"
                 '<!-- HORIZON_HEALTH_JSON {"status": "OK", "finished_at": "2026-12-18T23:41:30+00:00", '
                 '"issues": ["a", "b"]} -->\n<!-- HORIZON_HEALTH:END -->')
        d = app.parse_horizon_health("# titre\n" + block)
        self.assertEqual((d["horizon_health_status"], d["issues_count"], d["quarantines_open"]), ("OK", 2, 3))
        self.assertIsNone(app.parse_horizon_health("pas de bloc")["horizon_health_status"])
        self.assertTrue(app.root_is_ro("/dev/sda1 / ext4 rw 0 0\n/dev/sda1 / ext4 ro,relatime 0 0\n"))
        self.assertFalse(app.root_is_ro("/dev/sda1 / ext4 rw,relatime,errors=remount-ro 0 0\n"))


class TestHealthWork(unittest.TestCase):
    def setUp(self):
        app._CACHE.update(health=(0.0, None), jobs=(0.0, None))
        app.JOB = app.Job()
        self.p = [mock.patch.object(app, "vps_status", return_value=dict(GOOD_VPS)),
                  mock.patch.object(app, "db_status", return_value=dict(GOOD_DB)),
                  mock.patch.object(app, "background_jobs", return_value=([], []))]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        app._CACHE.update(health=(0.0, None), jobs=(0.0, None))

    def test_keys_over_http_and_idle(self):
        with Server() as s:
            code, body = s.get("api/health")
        self.assertEqual(code, 200)
        d = json.loads(body)
        for k in ("vps", "db", "badge", "reasons", "active_job", "last_job", "protected_window"):
            self.assertIn(k, d)
        for k in ("rw_horizon", "root_ro", "reboot_required", "services_down"):
            self.assertIn(k, d["vps"])
        for k in ("reachable", "last_bar_date", "horizon_health_status", "horizon_finished_at", "issues_count",
                  "quarantines_open"):
            self.assertIn(k, d["db"])
        self.assertIsNone(d["active_job"])
        self.assertEqual(d["work"], "idle")

    def test_console_running_then_stopped_is_not_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            app.JOB.start("claude", tmp, "", command=["/bin/sh", "-c", "sleep 30"])
            h = app.health()
            self.assertEqual(h["active_job"]["source"], "console")
            self.assertEqual(h["active_job"]["agent"], "claude")
            self.assertEqual(h["work"], "running")
            app.JOB.stop()
            end = time.time() + 10
            while app.JOB.output(0)["running"] or not app.JOB.meta.get("ended"):
                self.assertLess(time.time(), end)
                time.sleep(0.1)
            h = app.health()
            self.assertIsNone(h["active_job"])
            self.assertEqual(h["last_job"]["source"], "console")
            self.assertEqual(h["work"], "idle")                      # arrêt volontaire ≠ erreur

    def test_recent_failure_is_error_old_one_is_not(self):
        failed = {"source": "runner", "exit_code": 1, "finished_at": NOW - 60}
        with mock.patch.object(app, "background_jobs", return_value=([], [failed])):
            self.assertEqual(app.health(NOW)["work"], "error")
            self.assertEqual(app.health(NOW + app.ERROR_WINDOW_S + 1)["work"], "idle")

    def test_background_job_and_protected_window_are_distinct(self):
        job = {"source": "runner", "target_dir": "/srv/projects/x", "agent": "codex", "started_at": NOW - 5,
               "elapsed_s": 5, "pid": 1}
        with mock.patch.object(app, "sacred_window", return_value=(True, 60.0, 0.0)):
            h = app.health(NOW)
            self.assertTrue(h["protected_window"])
            self.assertIsNone(h["active_job"])                       # créneau protégé seul : pas de travail
            self.assertEqual(h["work"], "idle")
            with mock.patch.object(app, "background_jobs", return_value=([job], [])):
                h = app.health(NOW)
            self.assertTrue(h["protected_window"])
            self.assertEqual(h["active_job"]["source"], "runner")

    def test_health_is_cached(self):
        app.health(NOW)
        app.health(NOW + 10)
        self.assertEqual(app.vps_status.call_count, 1)
        app.health(NOW + app.HEALTH_TTL_S + 1)
        self.assertEqual(app.vps_status.call_count, 2)

    def test_db_unavailable_real_path(self):
        self.p[1].stop()
        try:
            with mock.patch.object(app, "_cmd", return_value=(2, "")):
                d = app.db_status()
        finally:
            self.p[1].start()
        self.assertFalse(d["reachable"])
        self.assertIsNone(d["last_bar_date"])
        self.assertEqual(app.compute_badge(GOOD_VPS, d, NOW)[0], "CRIT")


class TestBrowser(unittest.TestCase):
    """Chromium : pastille orange clignotante seulement avec un travail actif, Arrêter seulement pour la console."""

    @classmethod
    def setUpClass(cls):
        try:
            r = subprocess.run(["node", str(ROOT / "tests" / "ui_console_kiss.cjs"), str(ROOT / "index.html")],
                               capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise unittest.SkipTest(f"banc navigateur indisponible : {exc}")
        out = json.loads(r.stdout.strip().splitlines()[-1])
        if "skip" in out:
            raise unittest.SkipTest(out["skip"])
        if "fatal" in out:
            raise AssertionError(out["fatal"])
        cls.res, cls.errors = out["results"], out["errors"]

    def test_no_js_error(self):
        self.assertEqual(self.errors, [])

    def test_blink_only_when_active_job(self):
        for name, r in self.res.items():
            active = name.startswith(("console_running", "runner_only"))
            self.assertEqual(r["dotVisible"], active, name)
            self.assertEqual(r["dotAnimation"] == "blink", active, name)
            self.assertEqual(r["dotColor"], "rgb(255, 133, 0)")      # #FF8500

    def test_work_labels(self):
        self.assertEqual(self.res["idle@1440"]["work"], "Travail : Libre")
        self.assertEqual(self.res["protected_idle@1440"]["work"], "Travail : Libre")
        self.assertEqual(self.res["console_running@1440"]["work"], "Travail : En cours (01:15)")
        self.assertEqual(self.res["runner_only@1440"]["work"], "Travail : En cours (10:00) · robot")
        self.assertEqual(self.res["error@1440"]["work"], "Travail : Erreur")

    def test_stop_and_run_buttons(self):
        self.assertFalse(self.res["console_running@1440"]["stopDisabled"])
        for name in ("idle@1440", "runner_only@1440", "error@1440", "protected_idle@1440"):
            self.assertTrue(self.res[name]["stopDisabled"], name)
        self.assertIn("tâche de fond", self.res["runner_only@1440"]["stopText"])
        self.assertEqual(self.res["idle@1440"]["stopText"], "Arrêter")
        self.assertFalse(self.res["protected_idle@1440"]["runDisabled"])  # créneau : confirmation au clic
        self.assertIn("confirmation", self.res["protected_idle@1440"]["runTitle"])
        self.assertFalse(self.res["idle@1440"]["runDisabled"])

    def test_health_chip(self):
        self.assertEqual((self.res["idle@1440"]["health"], self.res["idle@1440"]["healthClass"]), ("VPS/Base : OK", "chip ok"))
        self.assertEqual(self.res["warn@1440"]["health"], "VPS/Base : WARN")
        self.assertIn("redémarrage", self.res["warn@1440"]["healthTitle"])
        self.assertEqual(self.res["crit_db_down@1440"]["healthClass"], "chip crit")
        self.assertIn("injoignable", self.res["crit_db_down@1440"]["healthTitle"])

    def test_folder_groups_description_and_link(self):
        r = self.res["idle@1440"]
        self.assertEqual(r["groups"], ["Production", "Archives"])
        self.assertEqual(r["firstOption"], "auto")
        self.assertEqual((r["auto"]["href"], r["auto"]["disabled"]), (None, "true"))
        self.assertEqual((r["horizon"]["href"], r["horizon"]["disabled"]), ("https://fidia.cloud/tv/", None))
        self.assertEqual((r["horizon"]["target"], r["horizon"]["rel"]), ("_blank", "noopener"))
        self.assertEqual(r["horizon"]["desc"], "Plateforme")
        self.assertEqual(r["agents"], ["Claude", "Gemini Helium"])

    def test_protected_confirm_resends(self):
        self.assertEqual(self.res["protected_idle@1440"]["posts"], [None, True])

    def test_single_screen_no_tabs(self):
        for name, r in self.res.items():
            self.assertFalse(r["overflowX"] or r["overflowY"], name)
            self.assertEqual(r["tabs"], 0)


if __name__ == "__main__":
    unittest.main()
