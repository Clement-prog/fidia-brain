"""« ✨ M'aider à formuler » : transforme une idée brute (dictée ou écrite en vrac) en prompt clair
(`brain-voice-diag-1.0`, 12/12/2026).

Lecture seule stricte : l'IA (Gemini par défaut) tourne SANS outils, dans le dossier vide du Chat Généraliste ;
Brain lui fournit au plus un extrait de PROJECT.md de l'espace courant. Rien n'est écrit, aucune mission n'est
créée : l'utilisateur choisit ensuite « ✅ Utiliser ce prompt » ou « 🎙️ Ajuster à la voix ».

Trois modes :
  - chat    : question claire et structurée pour le Chat Généraliste ;
  - atelier : objectif clair + questions de cadrage ;
  - mission : mission précise, bornée et testable pour le Robot Ouvrier (à faire / à ne pas casser / tests).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import estimate as estimate_mod

MODES = ("chat", "atelier", "mission")
MAX_IDEA = 6000
MAX_CONTEXT = 4000
TIMEOUT_S = 180

STYLE = ("Style Fidia Patrimoine : français clair, pédagogique et professionnel, phrases courtes, aucun jargon inutile, "
         "un exemple concret si utile. Écris « Fidia » (seul le F en majuscule), jamais « FIDIA ».")

SHAPES = {
    "chat": ('{"prompt": "la question reformulée, claire et structurée, prête à envoyer"}',
             "Reformule l'idée en une question ou demande claire pour un interlocuteur de réflexion : contexte en "
             "une phrase, ce qui est attendu, format de réponse souhaité."),
    "atelier": ('{"objectif": "une phrase", "contexte": "ce qu\'on sait déjà, en 1 à 3 phrases", '
                '"questions": ["3 à 5 questions de cadrage"], "prompt": "le texte complet prêt à envoyer dans l\'Atelier"}',
                "Transforme l'idée en objectif clair, puis liste les questions de cadrage à trancher avant de coder "
                "(public visé, périmètre, données, critère de réussite)."),
    "mission": ('{"titre": "titre court (moins de 80 caractères)", "a_faire": ["étapes concrètes"], '
                '"ne_pas_casser": ["ce qui doit continuer à marcher"], "tests": ["tests à écrire ou relancer"], '
                '"duree": "5-10 min | 10-15 min | 30 min | 1h | +1h", "justification": "une phrase : périmètre, tests, redémarrage", '
                '"prompt": "la consigne complète pour le Robot Ouvrier, avec les trois rubriques"}',
                "Transforme l'idée en UNE mission pour un robot de code autonome : précise, bornée (une seule "
                "évolution), testable. Rubriques obligatoires : Ce qu'il faut faire / Ce qu'il ne faut pas casser / "
                "Tests. Pas de mission fourre-tout : si l'idée est trop large, garde la première étape utile."),
}


class HelperError(ValueError):
    pass


def build_prompt(mode: str, idea: str, space_title: str = "", context: str = "", previous: str = "",
                 adjust: str = "") -> str:
    if mode not in MODES:
        raise HelperError("mode inconnu (chat, atelier ou mission)")
    idea = str(idea or "").strip()[:MAX_IDEA]
    if not idea and not previous:
        raise HelperError("idée vide : écrivez ou dictez quelques mots")
    shape, task = SHAPES[mode]
    parts = [
        "Tu es l'assistant de formulation de Fidia Brain. Tu n'exécutes rien : tu rédiges un prompt.",
        STYLE, task,
        "Réponds UNIQUEMENT par un objet JSON valide, sans texte autour, de la forme :", shape,
    ]
    if space_title:
        parts.append(f"Espace de travail : {space_title}.")
    if context:
        parts += ["=== EXTRAIT DE LA FICHE DU PROJET (lecture seule) ===", context[:MAX_CONTEXT]]
    if previous:
        parts += ["=== PROPOSITION PRÉCÉDENTE ===", str(previous)[:MAX_IDEA],
                  "=== AJUSTEMENT DEMANDÉ (à appliquer à la proposition précédente) ===", str(adjust or idea)[:MAX_IDEA]]
    else:
        parts += ["=== IDÉE BRUTE (dictée ou écrite en vrac) ===", idea]
    return "\n".join(parts)


def _as_list(v) -> list[str]:
    if isinstance(v, list):
        return [" ".join(str(x).split()) for x in v if str(x).strip()][:12]
    if isinstance(v, str) and v.strip():
        return [v.strip()]
    return []


def parse(mode: str, raw: str) -> dict:
    """Réponse de l'IA → {prompt, title, structured, estimate}. Sans JSON lisible : le texte brut sert de prompt."""
    raw = str(raw or "").strip()
    data = None
    m = re.search(r"\{.*\}", raw, re.S)
    if m:
        try:
            data = json.loads(m.group(0))
        except ValueError:
            data = None
    if not isinstance(data, dict):
        text = re.sub(r"^```\w*|```$", "", raw).strip()
        return {"prompt": text, "title": "", "structured": None, "estimate": None, "raw_fallback": True}
    out = {"title": "", "structured": data, "estimate": None, "raw_fallback": False}
    if mode == "mission":
        title = " ".join(str(data.get("titre") or "").split())[:120]
        todo, keep, tests = _as_list(data.get("a_faire")), _as_list(data.get("ne_pas_casser")), _as_list(data.get("tests"))
        prompt = str(data.get("prompt") or "").strip()
        if not prompt or "ne pas casser" not in prompt.lower():
            prompt = "\n".join(
                [title or "Mission", "", "Ce qu'il faut faire :"] + [f"- {x}" for x in todo or ["(à préciser)"]]
                + ["", "Ce qu'il ne faut pas casser :"] + [f"- {x}" for x in keep or ["les fonctions existantes et leurs tests"]]
                + ["", "Tests :"] + [f"- {x}" for x in tests or ["relancer les tests du projet"]])
        tr = estimate_mod.normalize_tranche(data.get("duree"))
        out["estimate"] = ({"tranche": tr, "justification": " ".join(str(data.get("justification") or "").split())[:400],
                            "source": "IA", "tache_longue_conseillee": tr in estimate_mod.LONG_TRANCHES} if tr
                           else estimate_mod.rule_estimate(prompt))
        out.update(title=title, prompt=prompt)
    elif mode == "atelier":
        qs = _as_list(data.get("questions"))
        prompt = str(data.get("prompt") or "").strip() or "\n".join(
            [f"Objectif : {data.get('objectif', '')}", f"Contexte : {data.get('contexte', '')}", "", "Questions de cadrage :"]
            + [f"{i}. {q}" for i, q in enumerate(qs, 1)])
        out.update(prompt=prompt, title=" ".join(str(data.get("objectif") or "").split())[:120])
    else:
        out["prompt"] = str(data.get("prompt") or "").strip() or raw
    return out


def project_excerpt(path: str) -> str:
    if not path:
        return ""
    f = Path(path) / "PROJECT.md"
    try:
        with open(f, encoding="utf-8", errors="replace") as fh:
            return fh.read(MAX_CONTEXT)
    except OSError:
        return ""
