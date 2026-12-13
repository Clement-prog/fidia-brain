"""Service vocal partagé des applications Fidia (Fidia Brain, Oral Trainer) — `brain-voice-diag-1.0`, 12/12/2026.

Rôle côté serveur : préparer un texte pour la lecture vocale française.
  - `clean_for_speech(texte)` retire ce qui ne se lit pas : balises Markdown, blocs et extraits de code, liens
    (le texte du lien est gardé), adresses web, emojis et pictogrammes, tableaux ;
  - `chunks(texte)` découpe en phrases de taille raisonnable (la synthèse vocale des navigateurs coupe les
    textes trop longs) ;
  - `speak_payload(corps)` répond à `POST /api/voice/speak` : {ok, text, chunks, lang, rate}.

La voix elle-même est produite par le navigateur (synthèse vocale française de l'appareil) : aucune donnée audio
ne quitte le poste, aucun service externe, aucune clé. Bibliothèque standard seule : le module se copie tel quel
dans une autre application (ex. Oral Trainer), avec `static/voice-widget.js`.
"""
from __future__ import annotations

import re
import unicodedata

LANG = "fr-FR"
MAX_INPUT = 20000
CHUNK_MAX = 220
RATE_MIN, RATE_MAX, RATE_DEFAULT = 0.6, 1.6, 1.0

_CODE_BLOCK = re.compile(r"```.*?(```|$)", re.S)
_INLINE_CODE = re.compile(r"`([^`\n]{1,80})`")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"https?://\S+|www\.\S+")
_TABLE_SEP = re.compile(r"^[ \t]*\|?[ \t]*:?-{2,}[-:| \t]*\n?", re.M)
_TABLE_ROW = re.compile(r"^[ \t]*\|(.*)\|[ \t]*$", re.M)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_QUOTE = re.compile(r"^\s{0,3}>\s?", re.M)
_BULLET = re.compile(r"^[ \t]*(?:[-*+•]|\d+[.)])[ \t]+(.*)$", re.M)
_EMPH = re.compile(r"(\*\*|__|\*|_|~~)(?=\S)(.+?)(?<=\S)\1")
_HTML = re.compile(r"</?[a-zA-Z][^>]{0,200}>")
_HR = re.compile(r"^\s*([-*_]\s*){3,}$", re.M)


def _is_pictogram(ch: str) -> bool:
    if ch in "‍️︎⃣":
        return True
    cp = ord(ch)
    if 0x1F000 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF or 0x2B00 <= cp <= 0x2BFF or 0x1F1E6 <= cp <= 0x1F1FF:
        return True
    return unicodedata.category(ch) == "So"


def strip_emojis(text: str) -> str:
    return "".join(ch for ch in text if not _is_pictogram(ch))


def clean_for_speech(text: str) -> str:
    """Texte lisible à voix haute (français), sans Markdown, code, liens bruts ni emojis."""
    t = str(text or "")[:MAX_INPUT]
    t = _CODE_BLOCK.sub(" (bloc de code non lu) ", t)
    t = _INLINE_CODE.sub(lambda m: m.group(1) if re.fullmatch(r"[\wÀ-ÿ' -]+", m.group(1)) else " ", t)
    t = _LINK.sub(lambda m: m.group(1), t)
    t = _URL.sub(" (lien) ", t)
    t = _HTML.sub(" ", t)
    t = _TABLE_SEP.sub("", t)
    t = _TABLE_ROW.sub(lambda m: ", ".join(c.strip() for c in m.group(1).split("|") if c.strip()) + ".", t)
    t = _HR.sub("", t)
    t = _HEADING.sub("", t)
    t = _QUOTE.sub("", t)
    t = _BULLET.sub(lambda m: m.group(1).rstrip() + ("" if m.group(1).rstrip()[-1:] in ".!?:;" else "."), t)
    for _ in range(2):
        t = _EMPH.sub(lambda m: m.group(2), t)
    t = t.replace("|", ", ")
    t = strip_emojis(t)
    t = re.sub(r"[#*_~^<>{}\[\]\\]", " ", t)
    t = re.sub(r"\s*\n\s*\n\s*", ". ", t)
    t = re.sub(r"\s*\n\s*", " ", t)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r"([.!?])(\s*[.!?])+", r"\1", t)
    t = re.sub(r"\s{2,}", " ", t)
    t = t.strip(" .,;")
    if not t:
        return ""
    return t if t[-1] in "!?…" else t + "."


def chunks(text: str, size: int = CHUNK_MAX) -> list[str]:
    """Découpe en phrases (≤ size caractères, coupe aux virgules puis aux espaces si une phrase est trop longue)."""
    out = []
    for sentence in re.split(r"(?<=[.!?…])\s+", text or ""):
        s = sentence.strip()
        while len(s) > size:
            cut = max(s.rfind(", ", 0, size), s.rfind(" ", 0, size))
            cut = cut if cut > size // 3 else size
            out.append(s[:cut].strip(" ,"))
            s = s[cut:].strip(" ,")
        if s:
            out.append(s)
    return out


def speak_payload(body: dict) -> tuple[dict, int]:
    """Réponse de POST /api/voice/speak. Lecture seule : rien n'est écrit ni envoyé à l'extérieur."""
    if not isinstance(body, dict):
        return {"ok": False, "error": "CORPS_INVALIDE"}, 400
    raw = body.get("text")
    if not isinstance(raw, str) or not raw.strip():
        return {"ok": False, "error": "TEXTE_VIDE"}, 400
    try:
        rate = float(body.get("rate") or RATE_DEFAULT)
    except (TypeError, ValueError):
        rate = RATE_DEFAULT
    rate = min(RATE_MAX, max(RATE_MIN, rate))
    text = clean_for_speech(raw)
    return {"ok": True, "text": text, "chunks": chunks(text), "lang": LANG, "rate": rate,
            "engine": "navigateur (synthèse vocale de l'appareil)"}, 200
