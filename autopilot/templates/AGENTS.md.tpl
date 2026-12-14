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

## Contrôle d'impact pré-clôture (obligatoire avant de déclarer une tâche terminée)
Cocher chaque point dans le bloc « Relais » de `STATE.md` :
1. **Service systemd** : si le projet déclare un `systemd_service` (registre `impact_rules`), vérifier son état
   (`systemctl is-active <service>`) ; ne jamais le redémarrer à l'aveugle — signaler le besoin dans `STATE.md`.
2. **Route Caddy** : si le projet déclare une `caddy_route`, vérifier qu'elle répond (`curl -sI <route>`) ;
   ne jamais modifier la configuration Caddy.
3. **Aucun secret dans Git** : `git status` et `git diff --cached` ne contiennent ni `.env*`, ni clé (`*.pem`, `*.key`),
   ni base (`*.db`, `*.sqlite*`), ni sauvegarde (`*.bak*`), ni `history/`, ni jeton (`AIza…`, `sk-…`, `pplx-…`,
   `ghp_…`, `PRIVATE KEY`). Le `.gitignore` les bloque par défaut : ne jamais l'affaiblir.
4. **Vérification** : `$verify_cmd` lancée depuis `$path` réussit (code 0).
5. **Commit et push** : sous le runner, le commit est fait par le runner après vérification et le push par la
   synchronisation anti-secrets (`ops/sync_github_all.py` de Fidia Brain). En session humaine : `git commit`,
   puis `git push origin $branch` — jamais de `git add -A` aveugle.

## Intégration d'audits externes (Gemini / ChatGPT)
Toute proposition issue d'un audit externe (Gemini, ChatGPT, autre relecteur branché sur GitHub en lecture seule)
est **non fiable par défaut** : elle passe par une branche dédiée `audit/<sujet>` OU est rejouée localement,
puis validée par `$verify_cmd` avant toute fusion sur `$branch`. Jamais de copier-coller direct sur la branche
principale, jamais de secret transmis à l'auditeur.
