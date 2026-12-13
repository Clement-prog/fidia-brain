"""Performances réelles des moteurs (var/metrics.json) et conseiller de moteur.

Chaque essai est enregistré : moteur, catégorie de tâche, issue (done / fail / rate_limited),
numéro de tentative, durée, mode (run / compete) et victoire éventuelle en compétition.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import statistics
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

MAX_RUNS = 5000
_LOCK = threading.Lock()

CATEGORIES = {
    "tests": ["test", "unittest", "pytest", "couverture", "non-regression", "assert"],
    "interface": ["html", "css", "interface", " ui", "page", "ecran", "front", "affichage", "bouton",
                  "formulaire", "graphique", "design", "responsive"],
    "donnees": ["donnee", "csv", "sql", "sqlite", "base de", "api", "script", "scraping", "import", "export",
                "json", "pipeline", "calcul", "excel", "fichier"],
    "bug": ["bug", "corrig", "correction", "erreur", "plantage", "fix", "crash", "regression", "ne marche"],
    "refonte": ["refonte", "refactor", "nettoy", "simplifi", "restructur", "reorganis", "renomm"],
    "doc": ["documentation", "readme", "guide", "rediger", "redige", "plan de travail", "notice", "doc "],
}
CATEGORY_FR = {"tests": "tests", "interface": "interface", "donnees": "données / scripts", "bug": "correction de bug",
               "refonte": "refonte", "doc": "documentation / plan", "general": "général"}


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", (text or "").lower())
    return " " + "".join(c for c in t if not unicodedata.combining(c)) + " "


def classify(text: str) -> str:
    t = _norm(text)
    scores = {cat: sum(t.count(k) for k in kws) for cat, kws in CATEGORIES.items()}
    best = max(scores, key=lambda c: scores[c])
    return best if scores[best] > 0 else "general"


class Metrics:
    def __init__(self, path, clock=time.time):
        self.path = Path(path)
        self.clock = clock

    @contextlib.contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK, open(self.path.with_suffix(".lock"), "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            yield

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            data = {}
        data.setdefault("version", 1)
        data.setdefault("runs", [])
        return data

    def record(self, engine: str, category: str, outcome: str, attempt: int = 1, duration_s: float = 0.0,
               project: str | None = None, task_id: int | None = None, mode: str = "run",
               won: bool | None = None) -> None:
        with self._locked():
            data = self._read()
            data["runs"].append({"at": round(self.clock(), 1), "engine": engine, "category": category,
                                 "outcome": outcome, "attempt": int(attempt), "duration_s": round(duration_s, 1),
                                 "project": project, "task_id": task_id, "mode": mode, "won": won})
            data["runs"] = data["runs"][-MAX_RUNS:]
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)

    def set_winner(self, project: str, task_id: int, engine: str) -> None:
        """Le choix humain (compete-accept) fait foi : victoires de la compétition recalculées."""
        with self._locked():
            data = self._read()
            for r in data["runs"]:
                if r.get("mode") == "compete" and r.get("project") == project and r.get("task_id") == task_id \
                        and r.get("won") is not None:
                    r["won"] = r["engine"] == engine
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)

    def runs(self) -> list[dict]:
        return self._read()["runs"]


# ---------------------------------------------------------------- conseiller
@dataclass
class EngineStats:
    engine: str
    first_tries: int = 0      # essais n° 1 terminés (hors quota)
    first_success: int = 0    # validés dès le 1er essai
    runs: int = 0
    rate_limited: int = 0
    durations: list = field(default_factory=list)
    duels: int = 0
    wins: int = 0

    def add(self, r: dict) -> None:
        self.runs += 1
        if r["outcome"] == "rate_limited":
            self.rate_limited += 1
            return
        if r.get("attempt", 1) == 1:
            self.first_tries += 1
            self.first_success += r["outcome"] == "done"
        if r["outcome"] == "done" and r.get("duration_s"):
            self.durations.append(r["duration_s"])
        if r.get("won") is not None:
            self.duels += 1
            self.wins += bool(r["won"])

    @property
    def median_s(self) -> float | None:
        return statistics.median(self.durations) if self.durations else None


def stats(runs: list[dict], category: str | None = None) -> dict[str, EngineStats]:
    out: dict[str, EngineStats] = {}
    for r in runs:
        if category and r.get("category") != category:
            continue
        out.setdefault(r["engine"], EngineStats(r["engine"])).add(r)
    return out


@dataclass
class Advice:
    category: str
    ranking: list            # [(moteur, score, raison)] des moteurs disponibles, meilleur d'abord
    unavailable: list        # [(moteur, raison)]
    duel: tuple | None       # (moteur1, moteur2) si un duel est conseillé
    why_duel: str | None


MIN_SAMPLE = 3
CLOSE_GAP = 0.10


def advise(runs: list[dict], category: str, engines: list[str], unavailable: dict[str, str]) -> Advice:
    cat_stats, all_stats = stats(runs, category), stats(runs)
    ranking, unav = [], []
    for e in engines:
        if e in unavailable:
            unav.append((e, unavailable[e]))
            continue
        g = all_stats.get(e, EngineStats(e))
        c = cat_stats.get(e, EngineStats(e))
        overall = (g.first_success + 1) / (g.first_tries + 2)          # a priori lissé (Laplace)
        rate = (c.first_success + 2 * overall) / (c.first_tries + 2)   # catégorie, tirée vers le global
        quota_ratio = g.rate_limited / g.runs if g.runs else 0.0
        win_rate = c.wins / c.duels if c.duels else None
        score = rate - 0.15 * quota_ratio + (0.05 * (win_rate - 0.5) if win_rate is not None else 0.0)
        bits = [f"1er essai réussi {c.first_success}/{c.first_tries} en {CATEGORY_FR.get(category, category)}",
                f"{g.first_success}/{g.first_tries} toutes catégories"]
        if g.runs:
            bits.append(f"incidents quota {g.rate_limited}/{g.runs}")
        if c.median_s:
            bits.append(f"durée médiane {int(c.median_s // 60)} min {int(c.median_s % 60)} s")
        if win_rate is not None:
            bits.append(f"duels gagnés {c.wins}/{c.duels}")
        ranking.append((e, round(score, 3), " · ".join(bits), c.first_tries, c.median_s or 1e9))
    ranking.sort(key=lambda x: (-x[1], x[4]))
    duel, why = None, None
    if len(ranking) >= 2:
        top, second = ranking[0], ranking[1]
        if top[3] < MIN_SAMPLE:
            duel, why = (top[0], second[0]), f"historique encore mince ({top[3]} essai(s) dans cette catégorie)"
        elif top[1] - second[1] < CLOSE_GAP:
            duel, why = (top[0], second[0]), f"scores proches ({top[1]:.2f} contre {second[1]:.2f})"
    return Advice(category, [(e, s, r) for e, s, r, _, _ in ranking], unav, duel, why)
