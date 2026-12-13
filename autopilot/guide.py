"""Guide intégré de la console (« 📖 Guide d'utilisation »).

Le texte n'existe qu'à un seul endroit : le passage de GUIDE_UTILISATION.md délimité par
`<!-- guide-integre:debut -->` et `<!-- guide-integre:fin -->`. Ce module le découpe en cartes pour l'écran :
  ### titre          → une rubrique (ex. « Le parcours d'une idée en 3 étapes »)
  #### titre         → une carte
  - ✅ À faire : …    → exemple de demande à copier
  - ❌ À éviter : …   → contre-exemple
  - …                → puce
  > …                → exemple concret mis en valeur
  **Libellé**        → sous-titre dans la carte (ex. « Comment demander »)
  texte              → paragraphe
Le gras (**…**) et le code (`…`) sont rendus côté navigateur, après échappement.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

START = "<!-- guide-integre:debut -->"
END = "<!-- guide-integre:fin -->"
DO, DONT = "✅ À faire :", "❌ À éviter :"


class GuideError(ValueError):
    pass


def extract(md: str) -> str:
    if md.count(START) != 1 or md.count(END) != 1 or md.index(START) > md.index(END):
        raise GuideError("passage du guide intégré introuvable (balises guide-integre:debut / fin)")
    return md[md.index(START) + len(START):md.index(END)].strip("\n")


def parse(md: str) -> dict:
    block = extract(md)
    intro, sections, card, sec = [], [], None, None
    for raw in re.sub(r"<!--.*?-->", "", block, flags=re.S).splitlines():   # notes de rédaction ignorées
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#### "):
            if sec is None:
                raise GuideError(f"carte hors rubrique : {line}")
            card = {"title": line[5:].strip(), "items": []}
            sec["cards"].append(card)
        elif line.startswith("### "):
            sec, card = {"title": line[4:].strip(), "intro": [], "cards": []}, None
            sections.append(sec)
        elif line.startswith("#"):
            continue                      # titre du passage (## …) : affiché par l'en-tête de la fenêtre
        else:
            if line.startswith("- " + DO):
                item = {"kind": "do", "text": line[2 + len(DO):].strip()}
            elif line.startswith("- " + DONT):
                item = {"kind": "dont", "text": line[2 + len(DONT):].strip()}
            elif line.startswith("- "):
                item = {"kind": "bullet", "text": line[2:].strip()}
            elif line.startswith("> "):
                item = {"kind": "example", "text": line[2:].strip()}
            elif line.startswith("**") and line.endswith("**") and line.count("**") == 2:
                item = {"kind": "label", "text": line[2:-2].strip()}
            else:
                item = {"kind": "text", "text": line}
            if card is not None:
                card["items"].append(item)
            elif sec is not None:
                sec["intro"].append(item)
            else:
                intro.append(item)
    if not sections:
        raise GuideError("le guide intégré ne contient aucune rubrique")
    return {"intro": intro, "sections": sections, "version": hashlib.sha256(block.encode()).hexdigest()[:12]}


def api(path: Path) -> tuple[dict, int]:
    try:
        return {"ok": True, "source": Path(path).name, **parse(Path(path).read_text(encoding="utf-8"))}, 200
    except (OSError, GuideError) as exc:
        return {"ok": False, "error": f"guide indisponible : {exc}"}, 500
