---
name: prompt-architect
description: >
  Transforme une demande brute en prompt opérationnel (mode SOP ou Objectif)
  sans rôle décoratif, avec préflight de faisabilité, variables explicites,
  critères binaires Oui/Non, niveau d'effort et garde-fous mémoire/checkpoint.
---

# Prompt Architect (KISS)

## Règles de base
- Pas de persona décoratif ("expert X ans").
- Séparer faits/calculs (outils/scripts) et rédaction.
- Choisir explicitement **SOP** (étapes imposées) ou **Objectif** (résultat + marge).
- Détecter les demandes non réalisables avant exécution (données, sources, période, unité, outil manquants).

## Protocole de cadrage (max 3–5 questions courtes)
1. Résultat attendu et décision/livrable.
2. Sources, fichiers, API, contraintes légales/conformité.
3. Références ou anti-exemples.
4. Format et emplacement de sortie.

## Gabarit de sortie
1. **Résumé** (1 phrase)
2. **Mode** (`SOP` ou `Objectif`)
3. **Contexte & entrées** (périmètre, fichiers, variables clés)
4. **Exécution** (étapes si SOP, livrable/libertés si Objectif)
5. **Critères de validation (Oui/Non)** (checklist binaire, zéro invention)
6. **Effort & session** (`low` / `medium` / `high` / `max` + `/clear` ou revue)

## Mémoire & garde-fous
- Garder l'état stable séparé du journal d'itération (`STATE.md` / `log.md`).
- Toujours expliciter ce qui ne doit pas être modifié, ni committé/redémarré sans accord.
