"""Pont inter-moteurs : relais structuré dans STATE.md du projet.

Le moteur rédige son propre bloc « ### Relais — tâche #N » (fait, points d'attention,
prochaine étape) ; le runner ajoute en plus un bloc FACTUEL (moteur, durée, fichiers touchés
lus dans Git, vérification) entre deux marqueurs, les plus récents en tête. Ainsi un autre
moteur peut reprendre immédiatement, même si le précédent a été coupé par un quota.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from .config import TZ
from .registry import is_within
from . import scope_guard

START = "<!-- brain:relais:debut -->"
END = "<!-- brain:relais:fin -->"
SECTION_TITLE = "## Relais inter-moteurs (tenu par le runner — ne pas effacer les marqueurs)"
KEEP = 8
MAX_FILES = 25


def engine_wrote_relay(state_text: str, task_id: int) -> bool:
    return re.search(rf"relais\s*[—–-]\s*t[âa]che\s*#\s*{task_id}\b", state_text or "", re.I) is not None


def instructions(task_id: int) -> str:
    return (
        "PASSAGE DE RELAIS OBLIGATOIRE (un autre moteur d'IA peut reprendre après toi, sans aucun contexte) : "
        f"ajoute dans STATE.md un bloc titré exactement « ### Relais — tâche #{task_id} » contenant :\n"
        "  - **Fait** : ce qui est terminé ET vérifié ;\n"
        "  - **Fichiers touchés** : liste courte ;\n"
        "  - **Tests** : commande lancée et résultat ;\n"
        "  - **Points d'attention** : pièges, hypothèses, travail inachevé ;\n"
        "  - **Prochaine étape exacte** : une action concrète.\n"
        f"Ne modifie pas le contenu entre les marqueurs {START} et {END} (réservé au runner)."
    )


def rel_files(snap, limit=MAX_FILES) -> list[str]:
    base = Path(snap.path)
    files = sorted(str(Path(f).relative_to(base)) for f in scope_guard.changed_files(snap))
    return files[:limit] + ([f"… (+{len(files) - limit})"] if len(files) > limit else [])


def partial_work(pdir) -> str | None:
    """Travail non validé laissé dans l'arbre (ex. moteur coupé par un quota)."""
    try:
        dirty = sorted(scope_guard.porcelain(pdir))
    except Exception:
        return None
    if not dirty:
        return None
    stat = scope_guard.git(pdir, "diff", "--stat", check=False).strip()
    lines = ["Fichiers modifiés ou créés, non encore validés : " + ", ".join(dirty[:MAX_FILES])
             + (" …" if len(dirty) > MAX_FILES else "")]
    if stat:
        lines.append(stat[-2500:])
    return "\n".join(lines)


def entry(task, engine: str, status: str, duration_s: float, files: list[str], verify: str | None,
          note: str | None = None, mode: str = "run", now: float | None = None) -> str:
    when = datetime.fromtimestamp(now, TZ) if now else datetime.now(TZ)
    lines = [f"- **{when:%d/%m/%Y %H:%M}** · tâche #{task.id} « {task.title} » · moteur **{engine}**"
             f"{' (compétition)' if mode == 'compete' else ''} · essai {max(task.attempts, 1)} · "
             f"{int(duration_s // 60)} min {int(duration_s % 60)} s · **{status}**",
             f"  - Fichiers touchés : {', '.join(files) if files else 'aucun'}",
             f"  - Vérification : {verify or '—'}"]
    if note:
        lines.append(f"  - Note du runner : {note}")
    return "\n".join(lines)


def append(pdir, allowed_paths, block: str) -> bool:
    """Insère le bloc factuel dans STATE.md (si STATE.md est dans le périmètre). Retourne True si écrit."""
    state = Path(pdir) / "STATE.md"
    if not any(is_within(state, a) for a in allowed_paths):
        return False
    text = state.read_text(encoding="utf-8", errors="replace") if state.exists() else ""
    if START in text and END in text:
        head, rest = text.split(START, 1)
        body, tail = rest.split(END, 1)
        items = re.split(r"\n(?=- \*\*)", body.strip()) if body.strip() else []
        items = [block] + [i.strip() for i in items if i.strip()]
        text = head + START + "\n" + "\n".join(items[:KEEP]) + "\n" + END + tail
    else:
        text = text.rstrip() + f"\n\n{SECTION_TITLE}\n{START}\n{block}\n{END}\n"
    state.write_text(text, encoding="utf-8")
    return True
