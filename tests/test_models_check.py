"""Preuve : la veille des modèles (`./brain check-models`) lit les catalogues, ne recommande jamais un retour en
arrière, applique un nouveau modèle sans jamais casser un moteur qui fonctionne, et se planifie chaque semaine
hors du créneau 23:25–01:20. Aucun vrai moteur n'est appelé : catalogues, listes et mini-tests sont simulés."""
import json
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import yaml

from helpers import ROOT, BrainTestCase

from autopilot import models
from autopilot import webconsole as wc
from autopilot.registry import Registry

PARIS = ZoneInfo("Europe/Paris")


def ts(*args):
    return datetime(*args, tzinfo=PARIS).timestamp()


CODEX_CACHE = {"fetched_at": "2026-12-12T12:00:00Z", "models": [
    {"slug": "gpt-6.1-terra", "display_name": "GPT-6.1 Terra", "priority": 1, "visibility": "list"},
    {"slug": "gpt-6.4-astra", "display_name": "GPT-6.4 Astra", "priority": 2, "visibility": "list"},
    {"slug": "gpt-6.5-astra", "display_name": "GPT-6.5 Astra (caché)", "priority": 3, "visibility": "hide"},
    {"slug": "gpt-6-astra", "display_name": "GPT-6 Astra", "priority": 4, "visibility": "list"},
    {"slug": "gpt-5.6-terra", "display_name": "GPT-5.6 Terra", "priority": 8, "visibility": "hide",
     "upgrade": {"model": "gpt-6.1-terra", "retirement_at": "2026-12-23T20:00:00Z"}},
]}
AGY_MODELS = ("Fetching available models...\ngemini-4-neon-high\tGemini 4 Neon (High)\n"
              "gemini-4-carbon-high\tGemini 4 Carbon (High)\ngemini-4.5-neon-high\tGemini 4.5 Neon (High)\n")


class RecommendTest(unittest.TestCase):
    def test_familles_et_versions(self):
        self.assertEqual(models.family_version("gpt-6.3-astra"), ("gpt|astra", (6, 3)))
        self.assertEqual(models.family_version("gemini-4-neon-high"), ("gemini|neon-high", (4,)))
        self.assertEqual(models.family_version("claude-opus-5-5-high"), ("claude|opus-high", (5, 5)))
        self.assertIsNone(models.family_version("modele-inconnu"))

    def test_jamais_de_retour_en_arriere_ni_de_changement_de_famille(self):
        cat = [{"slug": s} for s in ("gpt-6-astra", "gpt-6.1-terra", "gpt-5.6-luna")]
        self.assertEqual(models.recommend("gpt-6.3-astra", cat), (None, None))

    def test_version_plus_recente_meme_famille(self):
        cat = [{"slug": "gpt-6.4-astra"}, {"slug": "gpt-6.5-astra", "hidden": True}, {"slug": "gpt-7-terra"}]
        rec, why = models.recommend("gpt-6.3-astra", cat)
        self.assertEqual(rec, "gpt-6.4-astra")              # le modèle caché n'est pas proposé
        self.assertIn("même famille", why)

    def test_remplacant_officiel_d_un_modele_retire(self):
        rec, why = models.recommend("gpt-5.6-terra", [dict(CODEX_CACHE["models"][4], hidden=True,
                                                             upgrade=CODEX_CACHE["models"][4]["upgrade"])])
        self.assertEqual(rec, "gpt-6.1-terra")
        self.assertIn("23/12", why.replace("2026-12-23", "23/12"))

    def test_modele_observe(self):
        raw = json.dumps({"type": "result", "modelUsage": {"claude-haiku-5-5": {"outputTokens": 3},
                                                           "claude-opus-5-5": {"outputTokens": 40}}})
        self.assertEqual(models.observed_model("claude", raw), "claude-opus-5-5")
        self.assertEqual(models.observed_model("codex", "workdir: /x\nmodel: gpt-6.3-astra\nOK"), "gpt-6.3-astra")
        self.assertIsNone(models.observed_model("gemini", "OK"))


class ScheduleTest(unittest.TestCase):
    def test_hebdomadaire_le_lundi_hors_creneau(self):
        monday_1030 = ts(2026, 12, 14, 10, 30)
        self.assertTrue(models.is_due(monday_1030, None))
        self.assertTrue(models.is_due(monday_1030, monday_1030 - 7 * 86400))
        self.assertFalse(models.is_due(monday_1030, monday_1030 - 3600))          # déjà fait cette semaine
        self.assertFalse(models.is_due(ts(2026, 12, 14, 9, 59), None))             # avant 10:00
        self.assertFalse(models.is_due(ts(2026, 12, 14, 23, 30), None))            # créneau sacré
        self.assertFalse(models.is_due(ts(2026, 12, 15, 0, 30), None))
        tuesday = ts(2026, 12, 15, 11, 0)
        self.assertFalse(models.is_due(tuesday, tuesday - 7 * 86400))
        self.assertTrue(models.is_due(tuesday, tuesday - 9 * 86400))              # rattrapage
        self.assertEqual(models.next_due(ts(2026, 12, 12, 13, 0)), ts(2026, 12, 14, 10, 0))
        self.assertEqual(models.next_due(ts(2026, 12, 14, 10, 0)), ts(2026, 12, 21, 10, 0))

    def test_tick_ne_lance_que_si_du_et_hors_creneau(self):
        started = []
        with mock.patch.object(wc.models_mod, "load_status", return_value={}), \
                mock.patch.object(wc, "cfg", return_value=None):
            with mock.patch.object(wc, "sacred_window", return_value=(False, 0, 9999)):
                self.assertTrue(wc.models_tick(ts(2026, 12, 14, 10, 5), start=lambda: started.append(1)))
                self.assertFalse(wc.models_tick(ts(2026, 12, 14, 8, 0), start=lambda: started.append(1)))
            with mock.patch.object(wc, "sacred_window", return_value=(True, 60, 0)):
                self.assertFalse(wc.models_tick(ts(2026, 12, 14, 10, 5), start=lambda: started.append(1)))
        self.assertEqual(started, [1])


class CheckAndApplyTest(BrainTestCase):
    def setUp(self):
        super().setUp()
        home = self.tmp / "codex-home"
        (home / ".codex").mkdir(parents=True)
        (home / ".codex" / "models_cache.json").write_text(json.dumps(CODEX_CACHE))
        data = yaml.safe_load(self.cfg.registry_path.read_text())
        data["engines"]["codexlike"] = {"kind": "codex", "cmd": [sys.executable, "-c", "pass", "-m", "{model}"],
                                        "model": "gpt-6.3-astra", "env": {"HOME": str(home)}}
        data["engines"]["agylike"] = {"kind": "gemini", "cmd": [sys.executable, "--model", "{model}"],
                                      "model": "gemini-4-neon-high"}
        data["engines"]["claudelike"] = {"kind": "claude", "cmd": [sys.executable, "-p"]}
        self.cfg.registry_path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
        self.pings = []

    def pinger(self, results=None):
        results = dict(results or {})

        def p(name, spec):
            self.pings.append((name, spec.get("model")))
            r = results.get((name, spec.get("model")), {"ok": True, "observed": spec.get("model") or "claude-opus-5-5"})
            return r
        return p

    def test_rapport_complet(self):
        rep = models.check(self.cfg, pinger=self.pinger(), lister=lambda cmd, env=None: AGY_MODELS)
        e = rep["engines"]
        self.assertEqual(e["codexlike"]["recommended"], "gpt-6.4-astra")
        self.assertEqual(e["agylike"]["recommended"], "gemini-4.5-neon-high")
        self.assertIn("gemini-4-carbon-high", e["agylike"]["catalogue"])
        self.assertIsNone(e["claudelike"]["recommended"])
        self.assertIn("alias", e["claudelike"]["configured"])
        self.assertEqual(e["claudelike"]["active"], "claude-opus-5-5")
        self.assertTrue(models.status_path(self.cfg).is_file())
        saved = json.loads(models.status_path(self.cfg).read_text())
        self.assertEqual({r["engine"] for r in saved["recommendations"]}, {"codexlike", "agylike"})
        self.assertTrue(saved["checked_txt"])

    def test_modele_absent_du_catalogue_garde_sans_recommandation(self):
        cache = dict(CODEX_CACHE, models=[m for m in CODEX_CACHE["models"] if "astra" not in m["slug"]])
        (self.tmp / "codex-home" / ".codex" / "models_cache.json").write_text(json.dumps(cache))
        e = models.check(self.cfg, pinger=self.pinger(), lister=lambda cmd, env=None: "")["engines"]["codexlike"]
        self.assertIsNone(e["recommended"])
        self.assertFalse(e["in_catalogue"])
        self.assertIn("reste valable", e["catalogue_note"])

    def test_sans_test_reel_aucun_ping(self):
        models.check(self.cfg, do_ping=False, pinger=self.pinger(), lister=lambda cmd, env=None: AGY_MODELS)
        self.assertEqual(self.pings, [])

    def test_application_reussie_avec_sauvegarde(self):
        models.check(self.cfg, do_ping=False, lister=lambda cmd, env=None: AGY_MODELS)
        r = models.apply(self.cfg, "codexlike", "gpt-6.4-astra", pinger=self.pinger())
        self.assertEqual((r["from"], r["to"]), ("gpt-6.3-astra", "gpt-6.4-astra"))
        self.assertEqual(Registry(self.cfg.registry_path).engines()["codexlike"]["model"], "gpt-6.4-astra")
        self.assertEqual(self.pings, [("codexlike", "gpt-6.4-astra"), ("codexlike", "gpt-6.4-astra")])  # avant + après
        backup = r["backup"]
        self.assertIn("gpt-6.3-astra", Path(backup).read_text())
        st = models.load_status(self.cfg)
        self.assertEqual(st["history"][-1]["to"], "gpt-6.4-astra")
        self.assertNotIn("codexlike", [x["engine"] for x in st["recommendations"]])
        self.assertIn("Registre des univers", self.cfg.registry_path.read_text())   # en-tête conservé

    def test_nouveau_modele_muet_configuration_inchangee(self):
        before = self.cfg.registry_path.read_text()
        with self.assertRaises(models.ApplyError) as cm:
            models.apply(self.cfg, "codexlike", "gpt-6.4-astra",
                         pinger=self.pinger({("codexlike", "gpt-6.4-astra"): {"ok": False, "detail": "inconnu"}}))
        self.assertIn("inchangée", str(cm.exception))
        self.assertEqual(self.cfg.registry_path.read_text(), before)

    def test_echec_apres_ecriture_retour_automatique(self):
        calls = {"n": 0}

        def flaky(name, spec):
            calls["n"] += 1
            return {"ok": calls["n"] == 1, "detail": "panne"}
        with self.assertRaises(models.ApplyError) as cm:
            models.apply(self.cfg, "codexlike", "gpt-6.4-astra", pinger=flaky)
        self.assertIn("retour automatique", str(cm.exception))
        self.assertEqual(Registry(self.cfg.registry_path).engines()["codexlike"]["model"], "gpt-6.3-astra")

    def test_refus(self):
        for engine, model, why in (("claudelike", "claude-x", "automatiquement"), ("inconnu", "x-1", "inconnu"),
                                   ("codexlike", "rm -rf /", "invalide"), ("codexlike", "gpt-6.3-astra", "déjà")):
            with self.assertRaises(models.ApplyError) as cm:
                models.apply(self.cfg, engine, model, pinger=self.pinger())
            self.assertIn(why, str(cm.exception))
        self.assertEqual(self.pings, [])

    def test_commande_brain_check_models(self):
        r = subprocess.run([str(ROOT / "brain"), "check-models", "--sans-test"], capture_output=True, text=True,
                           env=self.env(), timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Veille des modèles", r.stdout)
        self.assertIn("codexlike", r.stdout)
        self.assertIn("--appliquer codexlike=gpt-6.4-astra", r.stdout)
        self.assertTrue(models.status_path(self.cfg).is_file())
        r = subprocess.run([str(ROOT / "brain"), "check-models", "--appliquer", "mauvais-format"],
                           capture_output=True, text=True, env=self.env(), timeout=60)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
