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
