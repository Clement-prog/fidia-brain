"""Chemins et réglages globaux de l'autopilote Fidia Brain.

Tout est surchargeable par variable d'environnement (utilisé par les tests) :
BRAIN_HOME, BRAIN_PROJECTS_ROOT, BRAIN_REGISTRY, BRAIN_VAR, BRAIN_SANDBOXES.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Paris")
DEFAULT_HOME = Path(__file__).resolve().parent.parent

# Créneau sacré (CLAUDE.md) : 23:25 → 01:20 Paris (briefing + cotations Panorama inclus).
SACRED_START = (23, 25)
SACRED_END = (1, 20)
# Aucune tâche n'est lancée si elle risque de déborder sur le créneau : marge minimale.
SACRED_MARGIN_S = 5 * 60

RUNNER_UNIT = "fidia-brain-runner"
DEFAULT_SANDBOXES = "/srv/sandboxes"
WORKER_UNIT_PREFIX = "brain-worker"


@dataclass
class Config:
    home: Path
    projects_root: Path
    registry_path: Path
    var_dir: Path
    sandboxes_root: Path | None = None   # 🧪 Essai de modèle (brain-model-trial-1.0) : défaut /srv/sandboxes

    @classmethod
    def from_env(cls) -> "Config":
        home = Path(os.environ.get("BRAIN_HOME", DEFAULT_HOME))
        return cls(
            home=home,
            projects_root=Path(os.environ.get("BRAIN_PROJECTS_ROOT", "/srv/projects")),
            registry_path=Path(os.environ.get("BRAIN_REGISTRY", home / "projects.yaml")),
            var_dir=Path(os.environ.get("BRAIN_VAR", home / "var")),
            sandboxes_root=Path(os.environ.get("BRAIN_SANDBOXES", DEFAULT_SANDBOXES)),
        )

    @property
    def db_path(self) -> Path:
        return self.var_dir / "brain.sqlite"

    @property
    def lock_path(self) -> Path:
        return self.var_dir / "runner.lock"

    @property
    def stop_path(self) -> Path:
        return self.var_dir / "STOP"

    @property
    def logs_dir(self) -> Path:
        return self.var_dir / "logs"

    @property
    def alerts_path(self) -> Path:
        return self.var_dir / "ALERTES.md"

    @property
    def metrics_path(self) -> Path:
        return self.var_dir / "metrics.json"

    @property
    def compete_dir(self) -> Path:
        return self.var_dir / "compete"

    @property
    def worktrees_root(self) -> Path:
        """Copies isolées (git worktree) du mode compétition : hors du dossier de chaque projet."""
        return self.projects_root / ".brain-worktrees"

    @property
    def trials_root(self) -> Path:
        """🧪 Bacs à sable « Essai de modèle » : copies locales Git (git clone --local), hors de tout projet."""
        return Path(self.sandboxes_root or os.environ.get("BRAIN_SANDBOXES", DEFAULT_SANDBOXES))

    def ensure(self) -> None:
        self.var_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
