# $title

> Univers projet `$project_id` — créé le $created_fr par Fidia Brain (`./brain create-project`).

## Objectif
$goal

## Périmètre (règle absolue)
- Dossier du projet : `$path`
- Seuls chemins autorisés en écriture (`allowed_paths`) :
$allowed_list
- Branche de travail : `$branch` (le runner commite lui-même chaque tâche validée).
- Interdits : `/srv/fidia-horizon`, `/srv/fidia-brain` et tout autre projet ou service du serveur
  (fichiers, configuration, ports, données). Lecture seule au mieux.

## Contrat de preuve
Une tâche n'est validée que si la commande de vérification réussit (code 0), lancée depuis `$path` :

```
$verify_cmd
```

## Moteurs
Ordre de préférence : $engines (repli automatique sur le suivant en cas de quota atteint).

## Contrôle d'impact pré-clôture
Avant de clore une tâche : service systemd déclaré actif, route Caddy déclarée joignable, aucun secret dans Git,
`$verify_cmd` au vert, commit puis push (détail dans `AGENTS.md`). La cartographie d'impact du projet
(`impact_rules` : service, route, dépendances partagées, motifs sensibles) vit dans `/srv/fidia-brain/projects.yaml`.

## Intégration d'audits externes (Gemini / ChatGPT)
Toute proposition externe passe par une branche `audit/...` ou est rejouée et validée localement par
`$verify_cmd` avant fusion sur `$branch`.
