# Règles des agents — projet `$project_id`

Ces règles s'appliquent à tout agent (Claude Code, Codex, Gemini) travaillant dans `$path`.

1. **Lire d'abord** `PROJECT.md` (objectif, périmètre, contrat de preuve) puis `STATE.md` (« Prochaine étape exacte »).
2. **Périmètre** : n'écrire QUE sous :
$allowed_list
   Ne jamais modifier `/srv/fidia-horizon`, `/srv/fidia-brain`, un autre projet, `/etc`, un service, un port
   ou une base de données existante. Toute écriture hors périmètre est bloquée par le système et fait échouer la tâche.
3. **Git** : ne pas faire de commit, ne pas changer de branche (le `.git` est en lecture seule) ;
   le runner commite après vérification.
4. **Preuve** : toute fonctionnalité livrée ajoute ou étend un test automatisé (dossier `tests/`).
   Avant de terminer, lancer `$verify_cmd` depuis `$path` et corriger jusqu'à ce qu'elle réussisse.
5. **Fin de tâche** : mettre à jour `STATE.md` — cocher ce qui est fait ET vérifié, réécrire la
   « Prochaine étape exacte » (une action concrète), ajouter une ligne datée au journal, idées au parking lot.
   Ajouter aussi un bloc « ### Relais — tâche #N » (Fait · Fichiers touchés · Tests · Points d'attention ·
   Prochaine étape exacte) : un autre moteur d'IA (Claude, Codex, Gemini) doit pouvoir reprendre sans contexte.
   Ne pas modifier la section « Relais inter-moteurs » entre ses marqueurs (tenue par le runner).
6. Aucun secret ni donnée client dans les fichiers du projet. Rien installer au niveau système.
7. Répondre en français.
