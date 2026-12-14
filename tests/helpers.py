"""Environnement de test isolé : tout vit dans un dossier temporaire (registre, file, projets, faux dépôt protégé)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from autopilot.config import Config  # noqa: E402

FAKE_ENGINE = str(Path(__file__).resolve().parent / "fake_engine.py")
NOON = datetime(2026, 12, 12, 12, 0, tzinfo=ZoneInfo("Europe/Paris")).timestamp()  # hors créneau sacré


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True).stdout


class FakeClock:
    def __init__(self, t=NOON):
        self.t = t
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


class BrainTestCase(unittest.TestCase):
    sandbox = False
    # Tout test travaille sous /srv/fidia-brain/var/tests (hors Git) : aucune écriture hors de Brain, et
    # le même dossier reste visible dans l'enveloppe système (qui a un /tmp privé).
    tmp_base = str(ROOT / "var" / "tests")

    def setUp(self):
        # Jamais de création de dépôt GitHub réel depuis les tests (create-project, CLI incluse).
        os.environ["BRAIN_NO_GITHUB"] = "1"
        if self.tmp_base:
            Path(self.tmp_base).mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="brain-test-", dir=self.tmp_base))
        (self.tmp / "plans").mkdir()
        self.cfg = Config(home=self.tmp / "brain", projects_root=self.tmp / "projects",
                          registry_path=self.tmp / "brain" / "projects.yaml", var_dir=self.tmp / "brain" / "var")
        self.cfg.home.mkdir()
        self.cfg.ensure()
        # Faux dépôt « protégé » (joue le rôle de /srv/fidia-horizon).
        self.protected = self.tmp / "horizon"
        self.protected.mkdir()
        (self.protected / "STATE.md").write_text("production\n")
        git(self.protected, "init", "-q", "-b", "main")
        git(self.protected, "add", "-A")
        git(self.protected, "commit", "-q", "-m", "init")
        self.plans = {}
        registry = {
            "version": 1,
            "defaults": {"engines": ["fake"], "verify_cmd": f"{sys.executable} -m unittest discover -s tests",
                         "max_attempts": 3, "task_timeout_s": 60, "verify_timeout_s": 60,
                         "memory_max": "500M", "sandbox": self.sandbox},
            "engines": {name: self._engine(name) for name in ("fake", "fake2", "fake3")},
            "protected": [{"path": str(self.protected), "reason": "test"}],
            "projects": [],
        }
        self.cfg.registry_path.write_text(yaml.safe_dump(registry, allow_unicode=True, sort_keys=False))

    def _engine(self, name):
        plan = self.tmp / "plans" / f"plan-{name}.json"
        plan.write_text(json.dumps([{"stdout": "rien à faire"}]))
        self.plans[name] = plan
        return {"cmd": [sys.executable, FAKE_ENGINE], "env": {"FAKE_PLAN": str(plan)}, "writable": [str(self.tmp / "plans")]}

    def set_plan(self, name, steps):
        self.plans[name].write_text(json.dumps(steps))

    def calls(self, name):
        c = self.plans[name].with_suffix(".count")
        return int(c.read_text()) if c.exists() else 0

    def prompt(self, name, k):
        return self.plans[name].with_name(self.plans[name].name + f".prompt{k}").read_text()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self):
        return dict(os.environ, BRAIN_HOME=str(self.cfg.home), BRAIN_PROJECTS_ROOT=str(self.cfg.projects_root),
                    BRAIN_REGISTRY=str(self.cfg.registry_path), BRAIN_VAR=str(self.cfg.var_dir))
