"""Garde-fou de périmètre.

1. Dans le dépôt du projet : tout fichier modifié / créé / supprimé pendant le cycle
   (commits compris) doit être sous un des `allowed_paths`.
2. Dans les dépôts protégés (Horizon, Brain, autres projets) : aucun nouveau changement
   ne doit apparaître pendant le cycle.
Les commandes git sont passées sans verrou optionnel (GIT_OPTIONAL_LOCKS=0) : le
contrôle d'un dépôt protégé n'y écrit rien, pas même l'index.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .registry import is_within

GIT_SAFE = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.quotepath=off"]


def git(path, *args, check=True) -> str:
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    r = subprocess.run(["git", *GIT_SAFE, "-C", str(path), *args], capture_output=True, text=True,
                       env=env, timeout=120)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} ({path}) : {r.stderr.strip()}")
    return r.stdout


def is_git_repo(path) -> bool:
    return (Path(path) / ".git").exists()


def head(path) -> str | None:
    out = git(path, "rev-parse", "--verify", "-q", "HEAD", check=False).strip()
    return out or None


def current_branch(path) -> str:
    return git(path, "rev-parse", "--abbrev-ref", "HEAD", check=False).strip()


def porcelain(path, untracked="all") -> set[str]:
    """Chemins (relatifs) modifiés, supprimés ou non suivis, au format status -z."""
    out = git(path, "status", "--porcelain=v1", "-z", f"--untracked-files={untracked}")
    paths, parts, i = set(), out.split("\0"), 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        code, p = entry[:2], entry[3:]
        paths.add(p)
        if "R" in code or "C" in code:  # renommage : le chemin d'origine suit
            if i < len(parts) and parts[i]:
                paths.add(parts[i])
            i += 1
    return paths


@dataclass
class ProjectSnapshot:
    path: str
    head: str | None
    branch: str
    dirty: set = field(default_factory=set)


def project_snapshot(path) -> ProjectSnapshot:
    return ProjectSnapshot(str(path), head(path), current_branch(path), porcelain(path))


def changed_files(snap: ProjectSnapshot) -> set[str]:
    """Chemins absolus touchés depuis l'instantané (commits éventuels + arbre de travail)."""
    rel = set(porcelain(snap.path))
    now_head = head(snap.path)
    if snap.head and now_head and now_head != snap.head:
        rel |= {p for p in git(snap.path, "diff", "--name-only", "-z", snap.head, now_head).split("\0") if p}
    elif not snap.head and now_head:
        rel |= {p for p in git(snap.path, "ls-tree", "-r", "--name-only", "-z", now_head).split("\0") if p}
    return {str(Path(snap.path) / p) for p in rel}


def scope_violations(files, allowed_paths) -> list[str]:
    return sorted(f for f in files if not any(is_within(f, a) for a in allowed_paths))


def protected_snapshot(protected_paths) -> dict:
    snap = {}
    for p in protected_paths:
        if Path(p).is_dir() and is_git_repo(p):
            try:
                snap[p] = (head(p), frozenset(porcelain(p, untracked="normal")))
            except Exception as exc:  # dépôt illisible : on le signale sans bloquer
                snap[p] = ("?", frozenset({f"<illisible: {exc}>"}))
    return snap


def protected_changes(before: dict, after: dict) -> dict:
    """{dépôt: [motifs]} pour chaque dépôt protégé dont l'état a changé pendant le cycle."""
    changes = {}
    for p, (h0, d0) in before.items():
        h1, d1 = after.get(p, (None, frozenset()))
        reasons = []
        if h1 != h0:
            reasons.append(f"HEAD {h0} → {h1}")
        new = sorted(d1 - d0)
        if new:
            reasons.append("nouveaux changements : " + ", ".join(new[:10]) + (" …" if len(new) > 10 else ""))
        if reasons:
            changes[p] = reasons
    return changes


@dataclass
class GuardReport:
    out_of_scope: list
    protected: dict
    branch_changed: str | None

    @property
    def ok(self) -> bool:
        return not self.out_of_scope and not self.protected and not self.branch_changed

    def describe(self) -> str:
        lines = []
        if self.out_of_scope:
            lines.append("Fichiers hors allowed_paths : " + ", ".join(self.out_of_scope[:20]))
        for repo, reasons in self.protected.items():
            lines.append(f"Dépôt protégé modifié {repo} : " + " ; ".join(reasons))
        if self.branch_changed:
            lines.append(f"Branche changée : {self.branch_changed}")
        return "\n".join(lines) or "aucune anomalie"


def check(snap: ProjectSnapshot, allowed_paths, prot_before: dict, protected_paths) -> GuardReport:
    files = changed_files(snap)
    branch = current_branch(snap.path)
    return GuardReport(
        out_of_scope=scope_violations(files, allowed_paths),
        protected=protected_changes(prot_before, protected_snapshot(protected_paths)),
        branch_changed=None if branch == snap.branch else f"{snap.branch} → {branch}",
    )
