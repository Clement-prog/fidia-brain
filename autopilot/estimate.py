"""Estimation de durée d'une mission et mode « ⏳ Tâche longue » (`brain-voice-diag-1.0`, 12/12/2026).

Deux niveaux :
  - `rule_estimate(texte)` : estimation immédiate, déterministe et testable (périmètre, tests, redémarrage) ;
  - `parse_ai_estimate(réponse)` : lecture de l'avis JSON d'une IA sans outils (affinage facultatif).

Une estimation tient dans une des 5 tranches `TRANCHES`, accompagnée d'une courte justification.
Le mode « Tâche longue » allonge le délai maximal du Robot Ouvrier selon la tranche (`LONG_TIMEOUTS_S`) ;
le créneau protégé 23:25–01:20 reste prioritaire (le runner borne toujours le délai avant son début).
"""
from __future__ import annotations

import json
import re

TRANCHES = ("5-10 min", "10-15 min", "30 min", "1h", "+1h")
LONG_TRANCHES = ("30 min", "1h", "+1h")
# Délai maximal du moteur en mode « Tâche longue » : jamais plus court que le délai normal du projet.
LONG_TIMEOUTS_S = {"30 min": 3600, "1h": 2 * 3600, "+1h": 4 * 3600}
LONG_VERIFY_MIN_S = 1800

_SCOPE_BIG = ("refonte", "migration", "architecture", "plusieurs", "multi", "intégral", "complet", "tout le",
              "toutes les", "réécri", "reecri", "nouveau module", "nouvel espace", "nouvel écran", "nouvelle page")
_SCOPE_MED = ("écran", "ecran", "page", "interface", "api", "endpoint", "route", "bouton", "formulaire", "modale",
              "module", "base de données", "sqlite", "fonction", "onglet")
_TESTS = ("test", "vérif", "verif", "contrôle qualité", "unittest", "pytest", "chromium")
_RESTART = ("redémarr", "redemarr", "restart", "systemctl", "service", "déploi", "deploi", "mise en production")
_FIX_SMALL = ("corrige", "faute", "libellé", "libelle", "typo", "couleur", "texte", "renomm", "orthographe")


def normalize_tranche(value) -> str | None:
    """« 1 h », « 1H », « plus d'1h », « 5–10 min »… → tranche officielle, ou None si illisible."""
    v = " ".join(str(value or "").lower().replace("–", "-").replace("—", "-").split())
    if not v:
        return None
    compact = v.replace(" ", "")
    table = {"5-10min": "5-10 min", "10-15min": "10-15 min", "30min": "30 min", "1h": "1h", "+1h": "+1h",
             "plusd'1h": "+1h", "plusde1h": "+1h", ">1h": "+1h", "1heure": "1h", "60min": "1h"}
    return table.get(compact)


def rule_estimate(text: str) -> dict:
    """Estimation par règles, sans IA. Retourne {tranche, justification, signaux, tache_longue_conseillee}."""
    t = str(text or "")
    low = t.lower()
    lines = [ln for ln in t.splitlines() if ln.strip()]
    bullets = sum(1 for ln in lines if re.match(r"\s*([-*•]|\d+[.)])\s+", ln))
    files = len(set(re.findall(r"[\w./-]+\.(?:py|js|html|css|md|yaml|yml|json|sql)\b", low)))
    big = sum(1 for k in _SCOPE_BIG if k in low)
    med = sum(1 for k in _SCOPE_MED if k in low)
    tests = any(k in low for k in _TESTS)
    restart = any(k in low for k in _RESTART)
    small_fix = any(k in low for k in _FIX_SMALL)

    score = 0.0
    score += min(len(t), 6000) / 1200           # 0 → 5 selon la longueur de la consigne
    score += min(bullets, 12) * 0.35
    score += min(files, 8) * 0.4
    score += big * 1.2 + min(med, 6) * 0.35
    score += 0.8 if tests else 0
    score += 0.8 if restart else 0
    if small_fix and not big and len(t) < 300:
        score -= 1.0

    if score < 1.2:
        tranche = "5-10 min"
    elif score < 2.4:
        tranche = "10-15 min"
    elif score < 4.2:
        tranche = "30 min"
    elif score < 6.5:
        tranche = "1h"
    else:
        tranche = "+1h"

    if big:
        scope = "périmètre large (plusieurs parties à reprendre)"
    elif med or files > 1 or bullets > 2:
        scope = f"périmètre moyen ({max(files, 1)} fichier(s) concerné(s) environ, {bullets or 1} point(s) à traiter)"
    else:
        scope = "périmètre court et localisé"
    why = (f"Périmètre : {scope}. Tests : {'à écrire ou relancer' if tests else 'contrôle qualité standard du projet'}. "
           f"Redémarrage : {'oui, à prévoir après validation' if restart else 'non'}.")
    return {"tranche": tranche, "justification": why, "source": "règles",
            "tache_longue_conseillee": tranche in LONG_TRANCHES,
            "signaux": {"longueur": len(t), "points": bullets, "fichiers": files, "grand_perimetre": big,
                        "tests": tests, "redemarrage": restart}}


def ai_prompt(text: str, project_title: str = "") -> str:
    return ("Tu estimes la durée de réalisation d'une mission confiée à un agent de code autonome (il code, "
            "lance les tests, met à jour STATE.md). Réponds UNIQUEMENT par un objet JSON sur une ligne : "
            '{"tranche": "5-10 min" | "10-15 min" | "30 min" | "1h" | "+1h", '
            '"justification": "une phrase : périmètre, tests, redémarrage"}. Aucune autre phrase.\n\n'
            f"Projet : {project_title or '(non précisé)'}\n=== MISSION ===\n{str(text)[:8000]}\n")


def parse_ai_estimate(raw: str) -> dict | None:
    """Extrait {tranche, justification} d'une réponse d'IA ; None si la réponse est inexploitable."""
    raw = str(raw or "")
    for m in re.finditer(r"\{[^{}]*\}", raw, re.S):
        try:
            d = json.loads(m.group(0))
        except ValueError:
            continue
        tr = normalize_tranche(d.get("tranche"))
        if tr:
            why = " ".join(str(d.get("justification") or "").split())[:400]
            return {"tranche": tr, "justification": why or "(sans justification)", "source": "IA",
                    "tache_longue_conseillee": tr in LONG_TRANCHES}
    return None


def task_timeouts(project: dict, tranche: str | None, long_task: bool) -> tuple[int, int]:
    """(délai du moteur, délai de vérification) en secondes. Hors « Tâche longue » : réglages du projet."""
    base = int(project.get("task_timeout_s", 3600))
    verify = int(project.get("verify_timeout_s", 1800))
    if not long_task:
        return base, verify
    tr = normalize_tranche(tranche) or "30 min"
    ext = LONG_TIMEOUTS_S.get(tr, LONG_TIMEOUTS_S["30 min"])
    return max(base, ext), max(verify, LONG_VERIFY_MIN_S)


def fmt_duration(seconds: int) -> str:
    seconds = int(seconds)
    h, m = divmod(seconds // 60, 60)
    return f"{h} h {m:02d}" if h else f"{m} min"
