# Fidia Brain — STATE (mémoire de reprise de Brain lui-même)

## Pièces jointes universelles Mission + Carbon — 2026-12-20T22:45+01:00 (ÉCRIT, NON REDÉMARRÉ, NON COMMITÉ)

<!-- brain-attachments-universal-20261220 -->

[Claude Code] Mission « dépôt de tout fichier » lancée par Clément depuis la console (`/srv/fidia-brain` seulement).
Constat à l'ouverture : les deux sections ci-dessous marquées « NON COMMITÉ » sont en fait dans le commit `3802309`
(arbre propre, 1 commit d'avance sur `origin`, non poussé).

- **État stable** :
  - `autopilot/chat_ingest.py` : plus de refus 415, tout fichier est gardé en 0644 avec taille et SHA-256 ; statut
    `binaire` pour ce qui n'a pas d'extrait. Lecteurs XML en flux (DOCTYPE refusé, profondeur ≤ 200, 25 Mo par partie) :
    Excel (onglets, valeurs en cache, macros signalées), PowerPoint (+ notes), OpenDocument, `.eml`, HTML/XML/SVG,
    texte UTF-8 détecté sans extension. Archives `.tar`/`.tar.gz`/`.tgz` (mêmes refus que le `.zip`, tout ou rien).
    `build_context(..., mount_root=None)` donne les chemins réels (Mission) ; par défaut `/pieces-jointes` (Carbon).
  - `app.py` : `POST /api/run` accepte `session_id` → bloc des pièces jointes ajouté à la consigne système de l'agent.
  - `index.html` : **Joindre**, glisser-déposer, pastilles et **Vider** dans Mission ; même panier que Carbon
    (`brain.chat_sid`) ; filtre de format retiré du chat.
  - `chat_sandbox.py` et `projects.yaml` non modifiés. Sauvegarde : `var/sauvegarde_pieces_jointes_20261220_2129/`.
- [x] Suite complète `python3 -m unittest discover -s tests` : 244/244 (dont `TestFormatsUniversels`, `/api/run` avec
      pièces jointes, banc Chromium Mission 390 / 1440 px sans débordement).
- [x] Gros classeur synthétique (14 Mo de textes partagés, 30 000 lignes) lu en 0,7 s.
- [ ] Non vérifié : un vrai classeur Equity GPS et un vrai envoi depuis le navigateur (service non redémarré).
- [ ] **Prochaine étape exacte** : Clément relit ce compte rendu, puis décide du redémarrage différé
      (`systemd-run --on-active=20 systemctl restart fidia-brain`) et du commit.
- Parking lot : OCR des PDF scannés (aucun moteur installé) ; extraction des pièces jointes contenues dans un `.eml`.

## Chat Carbon RO : corrections de l'audit — 2026-12-20 (ÉCRIT, NON REDÉMARRÉ, NON COMMITÉ)

<!-- brain-chat-overlay-audit-20261220 -->

[Claude Code] Audit à froid « BLOQUANT » puis corrections validées par Clément (`/srv/fidia-brain` seulement). Cette
section remplace la description du verrou donnée dans la section suivante.

- **`autopilot/chat_sandbox.py`** (nouveau) : enveloppe à liste blanche (`RootDirectory` vide, `DynamicUser`, inventaire et
  pièces jointes en RO, secrets masqués, réseau local et privé coupé, réglages `agy` jetables, jeton copié en mémoire).
  Une garde interne vérifie les verrous avant chaque lancement et refuse sinon. Secrets repérés par nom, par motif du
  registre et par contenu (fichiers de 1 Mo au plus lus en entier) ; un secret remplacé pendant une réponse l'arrête.
- **Pièges systemd 255 constatés** : `TemporaryFileSystem=/` est ignoré sans erreur ; avec `RootDirectory`,
  `InaccessiblePaths` est sans effet sans le préfixe `+` ; `systemd-run` remplace `${…}` sans `--expand-environment=no` ;
  `RestrictAddressFamilies=none` est refusé (lister les familles avec `~`).
- **Ingestion** : tout ou rien, plafonds calculés sur le disque sous verrou, 500 Mo au total, PDF lus sans réseau ni
  privilège, `manifeste.json` réservé, purge toutes les 30 min (jamais 23:25–01:20) selon l'activité réelle.
- **Routes** : origine vérifiée, confirmation 23:25–01:20 (message et dépôt), un seul agent à la fois, mémoire conservée.
- **Tests** : `test_chat_sandbox.py` (un test par contournement, vraie enveloppe), `test_chat_overlay.py`, `ui_chat_overlay.cjs`.
- [ ] **Prochaine étape exacte** : Clément lit le second audit, puis décide du redémarrage différé de `fidia-brain` et du commit.

## Chat flottant Carbon RO, ingestion ZIP & Prompt Architect — 2026-12-20T20:30+01:00 (ÉCRIT, NON REDÉMARRÉ, NON COMMITÉ)

<!-- brain-chat-overlay-20261220 -->

[Gemini] Implémentation de l'étape 2 validée par Clément (aucun commit, aucun push, aucun redémarrage de `fidia-brain`,
`/srv/fidia-horizon` intact).

- **Nouveaux** : `autopilot/chat_ingest.py` (réutilisation de `zip_import.py`, plafonds 20 Mo / 50 Mo / 200 fichiers,
  `.md`/`.txt`/`.json`/`.csv`/`.pdf`/`.docx`/images/`.zip`, `manifeste.json`, purge 6 h), `tests/test_chat_overlay.py`,
  lien symbolique `skills/prompt-architect/SKILL.md -> skill-prompt-architect.md`.
- **Modifiés** : `app.py` (`CHAT_JOB` indépendant, Carbon `gemini-4-carbon-high` encapsulé `systemd-run`
  `ProtectSystem=strict` + `PrivateTmp=yes` + `NoNewPrivileges=yes` + `InaccessiblePaths` systemd/dbus +
  `--no-server` + sans `--dangerously-skip-permissions`, upload RO, routes `/api/chat/*`, lecture directe de
  `skill-prompt-architect.md`), `index.html` (bouton + overlay flottant redimensionnable/déplaçable, drag-and-drop,
  `Prompt Architect`, `Envoyer vers Mission`, voix Web Speech ON/OFF muette par défaut + coupe-circuit `Stop voix`),
  `GUIDE_UTILISATION.md`.
- **Essai réel du verrou RO Carbon** : `systemd-run ProtectSystem=strict` rejette `touch` dans `/srv`,
  `/srv/fidia-horizon` et `/srv/fidia-brain` (`Read-only file system`), bloque `systemctl` ; `agy` lit avec
  `read_file` et auto-refuse `run_command` et `write_file` (`permission_mode: request-review`).
- Étape suivante : voir la section ci-dessus (corrections de l'audit).

## Tour de contrôle `brain-kiss-1.2` — 2026-12-20T19:22+01:00 (EN PRODUCTION, NON COMMITÉ)

<!-- brain-kiss-12-20261220 -->

[Claude Code] Accord de Clément le 20/12. Inventaire des 12 dossiers et agents Gemini Helium / Carbon / Neon (section
`console` de `projects.yaml`), mode Auto, lien « Ouvrir ↗ », `CONSIGNE` de dialogue pour tous les agents, « Suite de
l'échange ». Entre 23:25 et 01:20 : confirmation au lieu du refus ; l'agent a pour consigne de ne rien écrire sans accord
(consigne, pas verrou technique). Diff : `var/proposition_tour_de_controle_20261220.patch` (retour : `git apply -R`, puis redémarrage).

- [x] Helium et Carbon testés par appel réel ; règle de dialogue vérifiée avec Claude, Codex, Helium et Carbon (dossiers factices).
- [x] Appliqué ; suite complète sur place 179/179 ; `fidia-brain` redémarré à 19:22 Paris, actif ; `/api/health` OK.
- [ ] **Prochaine étape exacte** : Clément essaie la console (Auto, puis une réponse avec « Suite de l'échange ») et décide du commit.
- [ ] Connexion de la CLI Claude à renouveler avant le 26/12 (`claude auth login`).

## Voyants « VPS/Base » et « Travail » `brain-kiss-1.1` — 2026-12-20T17:55+01:00

<!-- brain-kiss-11-20261220 -->

`GET /api/health` (lecture seule, cache 45 s santé / 5 s tâches de fond, délais 3–6 s) : `vps` (`rw_horizon`,
`root_ro` via `/proc/mounts`, `reboot_required`, `services_down` postgresql/caddy/fidia-brain + runner si « failed »),
`db` (`core.bar_eod` max `obs_date` en transaction read-only ; statut, fin, anomalies et quarantaines ouvertes du bloc
`HORIZON_HEALTH` de Horizon), `badge` OK/WARN/CRIT + raisons, `active_job` (console / runner / git-sync), `last_job`,
`work`, `protected_window` (distinct du travail). Retard du passage nocturne jugé sur son calendrier réel (mardi →
samedi 00:25 Paris, marge 2 h) : pas de fausse alerte le week-end. Deux voyants dans la barre du haut ; pastille
`#FF8500` clignotante seulement avec un travail actif ; Arrêter seulement pour la console ; Lancer bloqué 23:25–01:20.
HEAD pris en charge (`curl -sI`).

- [x] `bascule.sh` relancé à 17:49 Paris (sans effet sur l'existant, redémarrage de `fidia-brain` avec 1.1) ;
      `fidia-brain-studio` disabled/inactive ; `/api/health` en production : WARN « redémarrage système en attente ».
- [x] Tests : `test_console_kiss.py` 27 (dont banc Chromium `tests/ui_console_kiss.cjs`, API simulée), suite 171/171.
- [x] HEAD en ligne : `fidia-brain` redémarré à 17:52 Paris avec l'accord de Clément ; `curl -sI` local 200, HTTPS 401 sans mot de passe ;
      `/api/health` confirmé (WARN « redémarrage système en attente »).
- [ ] Commit : en attente de l'accord de Clément.

## Console unique `brain-kiss-1.0` — 2026-12-20T17:37+01:00 (EN PRODUCTION)

<!-- brain-kiss-20261220 -->

Plan validé par Clément le 20/12. Studio retiré du dépôt (`studio/`, `static/`, voix, profils), ancienne console
« Atelier / Robot Ouvrier » remplacée par une page unique à 4 blocs : dossier cible + badge `RW`/`RO` réel
(`os.access`) + agent Claude/Codex ; Mission Lancer/Arrêter ; sortie brute stdout/stderr ; `STATE.md` repliable.
`app.py` réécrit (~300 lignes), moteurs repris de `projects.yaml`, un agent à la fois, refus 23:25–01:20, veille
des modèles conservée. Autopilote (`./brain`, runner, git-sync, `autopilot/`, `ops/`) inchangé et vérifié.
Archive : `/root/archive_fidia_brain_20261220.tar.gz` (+ `.sha256`, inclut `/var/lib/fidia-brain-studio/`, Caddyfile,
unités). Horizon, PostgreSQL et `fidia_clair_v2.html` intacts (empreintes avant/après identiques).
Écriture dans Horizon par la console : autorisée par Clément **pour ce lot uniquement**.

- [x] Archive vérifiée non vide (10,9 Mo, 902 entrées) avant toute suppression.
- [x] Refonte KISS + `tests/test_console_kiss.py` (9 tests) ; suite complète 153/153 OK.
- [x] Test de fumée sur processus réel (port 9199) : page 200, `/srv/fidia-horizon` = `RW` réel.
- [x] Bascule le 20/12 à 17:36 Paris, accord de Clément : Caddy sans `/brain/studio` (rechargé), `fidia-brain-studio`
      arrêté et désactivé, `fidia-brain` redémarré ; `/brain/` 200 en local, 401 sans mot de passe en HTTPS ; 12 dossiers `RW`.
- [ ] Commit : en attente de l'accord de Clément.

Sauvegarde du Caddyfile d'avant bascule : `/root/brain_kiss_bascule/Caddyfile.avant-*`.

### Suivi nocturne complet Horizon — 2026-12-17T07:46:46+01:00

<!-- brain-horizon-status-full-20261217 -->

La carte Brain couvre maintenant le passage Horizon principal et cinq services complémentaires : obligataire, données économiques, valorisation, indices et titres vifs. Lecture `systemctl show` bornée/mise en cache, sans démarrage ni modification. Les derniers résultats système du 16/17 décembre sont tous conformes. Sauvegarde `/var/backups/fidia-brain-studio/horizon-status-20261217T064530Z`, 13 contrôles de mise en ligne. Rapport `/home/codex/fidia-audit/20261217-brain-horizon-status/Rapport.md`. Les instructions antérieures plus bas décrivent les états précédents et ne demandent aucune relance.


## Suivi nocturne Horizon dans Brain — 2026-12-17T07:41:22+01:00

<!-- brain-horizon-status-20261217 -->

Brain affiche sur la conversation un état « Fidia Horizon » et un détail des traitements à partir des reçus existants. `studio/horizon_status.py` lit `data/health/horizon_health.json` et rapproche le dernier `data/audit/eod/eod_*.json` du même passage ; la route Studio est `GET /api/horizon/status`. Le dernier passage vérifié le 17/12 à 00:40 Paris était OK : 16 étapes conformes, cours et VL au 16/12. Les données réelles peuvent être datées différemment selon la source. Un bilan manquant, ancien ou en échec ne reçoit jamais un état vert. L’inventaire CLT de la société de gestion reste distinct.

Rapport `/home/codex/fidia-audit/20261217-brain-horizon-status/Rapport.md` ; sauvegarde `/var/backups/fidia-brain-studio/horizon-status-20261217T064004Z`. Installation atomique et 12 contrôles de mise en ligne réussis. Seul Studio a été redémarré ; Horizon, Brain principal, timers, Hermes, données et Caddy inchangés. Les anciennes indications de reprise plus bas restent historiques ; ne pas relancer l’installation ou la collecte. Contrôle visuel sur appareil à confirmer. Drive reporté.


## Brain conversationnel — état courant 2026-12-17T00:21:29+01:00

<!-- brain-zero-friction-20261216 -->

Version `brain-zero-friction-2.0` en production depuis le 16 décembre 2026 à 18:43:59 UTC. Entrée https://fidia.cloud/brain/ → `/brain/studio/` ; console complète `/brain/console.html`. Conversation unique, qualification simple avant action, fichiers, suivi des tâches avec durées, voix masculine Charon et appel à Hari Seldon natif. Guide : `studio/GUIDE_UTILISATION.md` ; rapport `/home/codex/fidia-audit/20261216-brain-zero-friction/Rapport.md`.

15 fichiers Studio installés atomiquement, seul `fidia-brain-studio.service` redémarré. Sauvegarde `/var/backups/fidia-brain-studio/zero-friction-20261216T184359Z`. Stockage Studio préservé et tables additives ; pas de changement des données financières. GPS : dépôt borné réutilisant l’importeur Horizon, aucun nouveau classeur réellement importé pendant ce lot. Modifications génériques des projets protégés non autorisées aux modèles ; création de code et mise en ligne restent distinctes.

58 tests Python, 26 contrôles DOM, 12 contrôles vocaux, 22 contrôles d’installation et 7 du parcours réel réussis. Reprise après limite d’utilisation : 8 contrôles de santé/empreintes HTTPS réussis le 16/12 à 23:19:49 UTC, sans redémarrage ni appel modèle. Rendu réel et écoute sur appareil à confirmer (navigateur protégé indisponible). **Prochaine étape : utiliser la nouvelle conversation ; aucune installation ni ancien ordre de commit/redémarrage à rejouer.**

Application Brain principale, projets, Caddy, unité de service et Horizon inchangés. Fenêtre 23:25–01:20 Paris maintenue. Fidia Clair V2 conservé en aperçu. Drive reporté. Pour un retour arrière, restaurer uniquement les sources Studio selon le manifeste de sauvegarde hors créneau protégé ; ne pas effacer les conversations créées depuis.



## Brain Studio en production — 2026-12-14T23:27:47+01:00

Demande explicite utilisateur appliquée : `/brain` et `/brain/` redirigent vers `/brain/studio/`, désormais entrée principale de Brain. Console complète conservée à `/brain/console.html` avec bouton Studio ; trois liens inverses mis à jour dans Studio. Le nom de fichier conserve les chemins relatifs API/static historiques. Protection existante inchangée. Sources HTML et routage Caddy seuls modifiés ; aucun redémarrage applicatif, seul rechargement Caddy, aucune tâche ni donnée modifiée.

28 contrôles DOM/audio simulés et 13 contrôles HTTPS/non-régression réussis ; JS et IDs historiques de la console conservés. Rendu appareil non certifié. Rapport `/home/codex/fidia-audit/20261214-brain-production/Rapport.md`. Sauvegarde `/var/backups/fidia-brain-studio/production-20261214T222649Z`. Les mentions antérieures « Studio aperçu » et console principale `/brain/` décrivent désormais l’état précédent. Drive reporté.


## Brain Studio — imports de fichiers et ZIP (2026-12-14T23:21:58+01:00)

Ajout autorisé et installé : pièces jointes multiples, glisser-déposer, décompression ZIP privée, inventaire/recherche/lecture, images et aperçu HTML statique isolé. Les imports sélectionnés alimentent la conversation, la fiche, la maquette et les références d’une mission explicitement validée. Nouveau module `studio/attachments.py`, stockage `/var/lib/fidia-brain-studio/attachments/` séparé par accès ; aucun changement du schéma SQLite. Formats non lus et couverture partielle explicitement signalés. Aucun programme importé exécuté.

16 tests serveur, 27 contrôles DOM/audio simulés, lecture réelle HTML/image/PDF par le modèle et parcours HTTPS ZIP réussis. Fichier de test supprimé après contrôle. Seul Studio redémarré à 23 h 20 Paris, avant le créneau protégé ; Brain, Horizon et les tâches inchangés. Rapport `/home/codex/fidia-audit/20261214-brain-imports/Rapport.md`, guide `studio/GUIDE_UTILISATION.md`. Sauvegarde `/var/backups/fidia-brain-studio/imports-20261214T222033Z`. Rendu réel sur appareil encore à confirmer ; Drive reporté.


## Brain Studio — suivi des travaux (2026-12-14T23:07:24+01:00)

Indicateur d’activité ajouté à l’en-tête et à « Travaux » dans https://fidia.cloud/brain/studio/ : clignotement lent uniquement pour les missions en cours ; comptes séparés en attente et à examiner. Lecture automatique de l’API existante toutes les 20 secondes environ, page visible seulement. En cas d’échec : état non vérifié, plus de clignotement, dernière lecture datée. Compteurs globaux du serveur utilisés, pas seulement les 50 lignes détaillées. Préférence de réduction d’animations respectée.

23 contrôles DOM/audio simulés et conformité HTTPS réussis. Aucun redémarrage de Brain/Studio, changement serveur, appel IA ou mission réelle de test. Contrôle réel : 8 terminées, 1 en attente, aucune en cours à 23 h 06 Paris. Rendu réel sur appareil à confirmer (limite navigateur déjà documentée). Rapport : `/home/codex/fidia-audit/20261214-brain-activity/Rapport.md`. Sauvegarde `/var/backups/fidia-brain-studio/activity-20261214T220622Z`. Console complète conservée pour l’administration avancée ; aucune fonction supprimée. Drive toujours reporté.

## Reprise courante — Brain Studio — 2026-12-14 (2026-12-14T22:49:53+01:00)

Prototype séparé installé à https://fidia.cloud/brain/studio/, code `studio/`, service `fidia-brain-studio` sur 9146 sous codex. Fiche, maquette, voix Gemini Live et validation explicite de mission. Guide : `studio/GUIDE_UTILISATION.md`. Rapport : `/home/codex/fidia-audit/20261214-brain-studio/Rapport.md`.

Prochaine étape pour ce lot : essayer l’atelier sur le téléphone et l’ordinateur de Clément, choisir la voix/rythme, puis décider des évolutions. Aucun redémarrage de Brain requis ou effectué ; console actuelle inchangée. Tests techniques réussis, contrôle visuel réel indisponible sur ce VPS avec les protections du navigateur maintenues. Les consignes de commit/redémarrage datées plus bas sont historiques : le contrôle Git avant ce lot ne montrait aucun changement des anciens fichiers ; ne pas les rejouer sur simple lecture. Aucun commit/push effectué dans ce lot.

> Distinct de `/srv/fidia-horizon/STATE.md`. Interdiction absolue (Clément, 12/12/2026) : l'autopilote
> n'écrit jamais dans `/srv/fidia-horizon` ni dans un autre projet existant ; ce fichier sert donc de relais pour Brain.
> Dernière mise à jour : 20/12/2026 17:55 Paris — [Claude Code] (voyants brain-kiss-1.1)

## 1. Où on en est & prochaine étape exacte

**Prochaine étape exacte (20/12/2026) :** Clément essaie la console sur https://fidia.cloud/brain/ (voyants, une
mission courte), puis décide du commit de `brain-kiss-1.0` + `1.1` (41 changements non commités). Avant le 26/12 :
renouveler l'authentification de la CLI Claude (`claude setup-token`). Redémarrage système (noyau) à planifier hors créneau.

- [-] Tâche #10 (accueil de Fidia Studio) : caduque, Studio retiré le 20/12/2026 (`brain-kiss-1.0`).

**Étape historique (14/12/2026, commit présent : `b829c41` ; ne pas rejouer) :** relire `var/RAPPORT_NUIT_GIT_IMPACT.md`, puis commiter les changements de la
mission (`cd /srv/fidia-brain && git status && git add -A && git commit -m "feat(git): synchronisation GitHub
anti-secrets, impact_rules, carte d'architecture"`) — le timer `fidia-brain-git-sync` les poussera au passage suivant —
puis `systemctl restart fidia-brain` (hors 23:25–01:20) pour que la console web crée les projets avec le nouveau code.

### Livré — synchronisation GitHub sécurisée & cartographie d'impact `brain-git-impact-1.0` (14/12/2026)
- [x] `projects.yaml` : `github_owner`, `auto_push`, `sensitive_patterns` (defaults) ; `impact_rules` par projet ;
      `github_repo` pour `fidia-brain` et `oral-trainer` (sauvegarde `var/projects.yaml.avant-mission-nuit-20261214T072747`).
- [x] `create_project.py` : `.gitignore` durci, `github_repo` + squelette `impact_rules` au registre, `gh` si connecté
      sinon `origin` + commande notée dans le `STATE.md` du projet ; gabarits « Contrôle d'impact pré-clôture » et
      « Intégration d'audits externes (Gemini / ChatGPT) ».
- [x] `ops/sync_github_all.py` (+ `--dry-run`) : scan index + commits non poussés, blocage et alerte dans
      `var/sync_github_report.md`, push des seuls commits validés ; timer `fidia-brain-git-sync.timer` activé
      (02:10 → 22:10 toutes les 2 h, Paris), passage réel vérifié (3 projets sains/ignorés, 0 alerte).
- [x] `ARCHITECTURE_MAP.md` ; `tests/test_git_impact.py` (19 tests) ; suite complète 242/242 OK.
- [ ] Changements non commités (décision de Clément) ; console web non redémarrée.

**Étape précédente (13/12/2026, toujours valable ensuite) :** après le redémarrage automatique de `fidia-brain` par le robot, ouvrir
https://fidia.cloud/brain/ → espace `📁 demo-autopilote` → 🧪 Atelier → « 🧪 Essai de modèle (bac à sable isolé) » →
moteur `codex` (modèle vide = gpt-6.3-astra), sujet `essai-court`, consigne « Ajouter une fonction de test triviale et
son test » → « 🧪 Lancer l'essai » (hors 23:25–01:20) ; vérifier que `/srv/sandboxes/demo-autopilote-…` apparaît, que
`/srv/projects/demo-autopilote` reste inchangé (`git -C /srv/projects/demo-autopilote status` et `branch -a`), puis
lire le rapport et le .patch. Premier essai réel : il n'a été vérifié qu'avec le faux moteur.

Ensuite : 📦 importer un .zip réel d'Oral Trainer dans son Atelier et vérifier l'inventaire, le comparatif et l'avis
de l'IA ; ne cliquer « 📋 Créer une mission » qu'après relecture.

Ensuite (inchangé) : espace `📁 oral-trainer` → onglet
🤖 Robot Ouvrier : relire la mission #7 « Voix partagée, profils (Clément par défaut) et liens relatifs pour le relais
/oral/ » (1h, ⏳ Tâche longue), puis « ▶ Lancer le robot sur ce projet » (hors 23:25–01:20). Attention : Oral Trainer a
8 fichiers modifiés non enregistrés (`STATE.md`, `oral_trainer/server.py`, `tests/…`, `web/app.js`, venus d'une autre
session) ; le robot les inclurait dans son commit. Les enregistrer ou les écarter avant de lancer.
Décisions toujours en attente : (a) garder ou supprimer `/srv/projects/demo-autopilote` ; (b) installer ou non
`ops/fidia-brain-runner.service` (écrit dans `/etc`).

### Livré — 🧪 Essai de modèle, bac à sable isolé sur copie locale Git `brain-model-trial-1.0` (13/12/2026)
- [x] `autopilot/model_trial.py` : copie `git clone --local --no-hardlinks` (jamais `git worktree` : le `.git` d'origine
      n'est jamais écrit ; objets copiés, pas partagés) dans `/srv/sandboxes/<projet>-<modele>-<AAAAMMJJ-HHMMSS>`
      (`Config.trials_root`, surchargeable par `BRAIN_SANDBOXES`), depuis la branche du projet ; lien « origin » retiré ;
      branche `essai/<modele>/<sujet>` (noms nettoyés, `git check-ref-format`). Refus : projet protégé (403), créneau
      23:25–01:20 ou trop proche (409), un seul essai à la fois (verrou `/srv/sandboxes/.essai.lock`, 409), moteur
      inconnu / non installé, modèle imposé à un moteur sans `{model}`, racine des bacs à sable recoupant le projet.
- [x] Garde-fous : enveloppe habituelle (`sandbox.run`, nouveau paramètre `properties`) avec copie seule inscriptible,
      `data/`, `.git` de la copie, projet d'origine et dossier de rapport en `ReadOnlyPaths` ; `InaccessiblePaths` sur
      `/run/systemd/private` et `/run/dbus/system_bus_socket` (vérifié en réel : `systemctl` → « Failed to connect to
      bus ») ; `SocketBindDeny=any` posé MAIS non appliqué par systemd 255 sur ce serveur (vérifié : un port fixe reste
      liable) ; `PORT=0`, `HOST=127.0.0.1`, `BRAIN_ESSAI=1`. Hors enveloppe : `data/` en 0444/0555 + empreintes SHA-256.
      Contrôle après le moteur : empreinte de l'origine (HEAD, branche, références, fichiers, config Git), `data/`,
      branche et HEAD de la copie (commit du modèle interdit) → statut « ⛔ refusé », aucun .patch.
- [x] Restitution dans `/srv/sandboxes/rapports/<nom>/` : `RAPPORT.md` (résultat, tests avant / après résumés,
      différences clés +/−, commande `git apply --check` puis `git am`), `essai.patch` (`git format-patch --binary`),
      `essai.json`, `moteur.log`, `tests.log`. Statuts : réussi · tests en échec · aucune modification · refusé ·
      échec du moteur · délai dépassé · interrompu (verrou libre alors que « en cours ») · erreur.
- [x] API : `GET api/essais?project=`, `GET api/essais/doc?project=&name=&what=patch|rapport|moteur|tests`,
      `POST api/essais/start` (contrôles immédiats, travail dans un fil séparé), `POST api/essais/remove-clone`.
      CLI : `./brain essai <projet> "<consigne>" [--moteur] [--modele] [--sujet] [--delai] [--sans-tests-avant]`,
      `./brain essais [projet]`, `./brain essai-nettoyer <projet> <nom>`.
- [x] Interface : bloc « 🧪 Essai de modèle (bac à sable isolé) » dans l'Atelier des projets (moteur, modèle si
      possible, sujet, consigne ; cartes avec tests, fichiers, 📄 rapport, 🩹 .patch, ⬇️ téléchargement, 🧹 suppression
      de la copie) ; JavaScript vérifié par `node --check`. Guide : rubrique 🧪 + lexique « 🩹 Fichier .patch » en
      section 0, section 22, aide-mémoire. `PROJECT.md` : architecture mise à jour.
- [x] Tests : **223 verts** (23 nouveaux, `tests/test_model_trial.py`, dont 2 dans l'enveloppe systemd réelle :
      `data/` refusé même pour root, copie inscriptible ; et le serveur HTTP réel).
- [ ] Non vérifié : un essai avec un vrai moteur d'IA ; l'écran dans un vrai navigateur ; la création réelle de
      `/srv/sandboxes` (impossible depuis l'enveloppe du robot, le service `fidia-brain` tourne en root sans restriction).

### Livré — import sécurisé d'archives .zip & comparaison de projet `brain-zip-import-1.0` (13/12/2026)
- [x] `autopilot/zip_import.py` : contrôle du sommaire SANS écriture (chemin absolu, `..`, barre oblique inverse,
      caractères de contrôle, lien symbolique, fichier spécial, entrée chiffrée ou en double → refus) ; plafonds 50 Mo
      compressé, 200 Mo décompressé, 5 000 fichiers ; zip bomb : taux > 100:1 sur un fichier > 1 Mo, ou > 50:1 global
      au-delà de 10 Mo ; `.git`, `__pycache__`, `node_modules`, `__MACOSX` ignorés.
- [x] Décompression dans `var/imports/<projet>/<AAAAMMJJ-HHMMSS>-<nom>/contenu/` seulement : octets comptés à l'écriture
      (taille annoncée mensongère, CRC faux → refus 422), `O_EXCL | O_NOFOLLOW`, fichiers en 0644 (jamais exécutables),
      contrôle du chemin réel ; tout ou rien (dossier partiel effacé). Aucun fichier de l'archive n'est exécuté.
- [x] Inventaire (`inventaire.json`) : arborescence, tailles, SHA-256, types (« HTML autonome », « tests présents »,
      « projet Python », « scripts — jamais lancés »…) ; dossier racine unique retiré. Comparaison identique / modifié
      (+lignes / −lignes, extrait de diff) / nouveau / absent ; avis d'une IA sans outils (`run_space_engine(free=True)`),
      repli sur un avis automatique si l'IA échoue ou si l'espace est occupé. Table `zip_imports` dans `var/brain.sqlite`.
- [x] Actions : « 📋 Créer une mission » (consigne + durée estimée par règles, une seule par import, projets seulement) ;
      « 🚀 Nouveau projet depuis l'archive » (`create_project` = dossier + `git init`, copie, commit « import initial » ;
      `PROJECT.md`/`STATE.md`/`AGENTS.md`/`CLAUDE.md` de l'archive rangés dans `docs/import/originaux/`, `.gitignore`
      fusionné, `docs/import/INVENTAIRE.md` ; retour arrière complet en cas d'échec).
- [x] API : `POST api/imports/archive?project=…&engine=…` (corps brut, en-tête `X-Filename`, 50 Mo, avant la limite JSON
      de 3 Mo), `GET api/imports?project=…`, `POST api/imports/mission`, `POST api/imports/new-project` ; 403 sur Fidia
      Horizon, 409 pendant 23:25–01:20 ; Chat Généraliste : import possible, action 🚀 seule.
- [x] CLI : `./brain import-zip <projet> <fichier.zip> [--sans-ia] [--moteur M] [--mission] [--nouveau-projet ID]`.
      Vérifié en réel (dossier isolé sous `var/tests`) : import, mission #2 (30 min), projet créé avec commit « import
      initial » ; zip bomb de 5 Mo refusée (1025:1, code 2).
- [x] Interface : bloc « 📦 Importer une archive (.zip) » dans l'Atelier (bouton « 📦 Importer une archive », pastilles de
      types, compteurs colorés, liste des fichiers différents, arborescence, avis, 2 boutons) ; JavaScript vérifié par
      `node --check`. Guide : rubrique 📦 + lexique « Archive importée » en section 0, section 21, aide-mémoire.
- [x] Tests : **200 verts** (24 nouveaux, `tests/test_zip_import.py`). `tests/test_scope_guard.py` : le test d'enveloppe
      crée désormais son dossier sous `var/tests` (il échouait quand la suite tourne dans l'enveloppe du robot, `var/` verrouillé).
- [ ] Non vérifié : import depuis un vrai navigateur (Chromium non lancé dans cette mission) et avis d'une vraie IA
      (seuls le faux moteur et le repli automatique sont testés).

### Livré — durée des missions, espace Brain, diagnostic, assistant de formulation & voix `brain-voice-diag-1.0` (12/12/2026)
- [x] **Durée estimée** (`autopilot/estimate.py`) : 5 tranches `5-10 min` · `10-15 min` · `30 min` · `1h` · `+1h` + phrase
      de justification (périmètre, tests, redémarrage) ; estimation par règles immédiate, avis de Claude sans outils
      (`POST /api/autopilot/estimate`, `ai: true`, repli sur les règles). File migrée sans perte (colonnes
      `duration_est`, `duration_why`, `long_task`). Badge sur chaque mission, ✏️ Modifier (missions en attente ou bloquées),
      `./brain add-task … --duree 1h --tache-longue`.
- [x] **⏳ Tâche longue** : délai du moteur 30 min → 1 h, 1h → 2 h, +1h → 4 h (jamais sous le délai normal), tests ≥ 30 min,
      toujours borné une minute avant 23:25 (reprise après 01:20).
- [x] **Espace `🧠 fidia-brain`** (« Fidia Brain — Console & Autopilote », `/srv/fidia-brain`, branche `master`,
      `app_url: https://fidia.cloud/brain/`, `self_project: true`) : Atelier en lecture seule ; robot limité à
      `app.py`, `index.html`, `autopilot/`, `static/`, `tests/`, `voice_service.py`, `user_profiles.py`, `users.yaml`,
      `GUIDE_UTILISATION.md`, `STATE.md`, `PROJECT.md` ; `.git`, `var/`, `projects.yaml`, `ops/`, `history/` verrouillés
      dans l'enveloppe (vérifié en enveloppe réelle : écriture refusée dans `var/`, `.git`, `projects.yaml`, Horizon ;
      acceptée dans `var/tests`) ; dossier propre exigé ; pas de match ni d'apport ; `/srv/fidia-brain` reste protégé
      pour tous les autres projets. Après mission validée touchant `app.py` / `index.html` / `autopilot/` :
      `nohup sh -c 'sleep 3 && systemctl restart fidia-brain' >/dev/null 2>&1 &`, reporté après 01:20 si besoin.
- [x] **🩺 Diagnostic** (`autopilot/diagnostic.py`, `GET /api/diagnostic`, `?tests=0`) : lecture seule stricte (file en
      SQLite `mode=ro`, Git sans verrou, tests en enveloppe disque entier verrouillé, 45 s, cache mémoire 5 min).
      Vérifié en réel en 3,7 s : 🟠 (fichiers non enregistrés), tests demo-autopilote et oral-trainer ✅, port 8765 sur
      127.0.0.1, 3 services actifs. Boutons 🔄 Relancer, 📋 Copier le rapport, 🛠️ Créer une mission de correction.
- [x] **✨ M'aider à formuler** (`autopilot/prompt_helper.py`, `POST /api/prompt-helper`, modes chat / atelier / mission) :
      Gemini sans outils dans `var/chat-libre` (resté vide). Vérifié en réel : idée dictée en vrac → mission
      « Ajouter l'export PDF du débriefing… » avec les 3 rubriques et 30 min (30 s). Boutons ✅ Utiliser ce prompt,
      🎙️ Ajuster à la voix ; refus pendant 23:25–01:20.
- [x] **Voix partagée** : `voice_service.py` (nettoyage Markdown / emojis / code, découpage en phrases, `POST /api/voice/speak`),
      `static/voice-widget.js` (🎙️ Parler, 🎧 Discussion vocale continue avec détection de silence, ⏹️ Interrompre ;
      voix du navigateur, rien n'est envoyé dehors). Réutilisable tel quel par Oral Trainer.
- [x] **Profils** : `user_profiles.py` + `users.yaml` (Clément / Clem par défaut = clés et moteurs du serveur ; autres
      profils : modèle par défaut et clé dédiée par NOM de variable d'environnement, jamais en clair).
- [x] **Liens relatifs** : `API_BASE` et les 3 anciens calculs `/brain/api` déduits de l'adresse de la page,
      `static/voice-widget.js` relatif, `/brain` → 301 `/brain/`, route `…/static/<nom>` (noms simples, extensions connues).
- [x] Guide : section 0 (nouvelle rubrique « ✨ Formuler, parler, estimer, vérifier », carte 🧠 fidia-brain, lexique
      ⏳ Tâche longue) + sections 17 à 20 et aide-mémoire. `PROJECT.md` de Brain créé ; `__pycache__/app.cpython-312.pyc`
      retiré du suivi Git (déjà ignoré).
- [x] Tests : **176 verts** (34 nouveaux, `tests/test_voice_diag.py`). Chromium 1 440 / 390 px : 0 erreur JavaScript,
      aucun débordement, diagnostic, estimation et case ⏳ vérifiés. `fidia-brain` redémarré à 17:02 Paris.
- [x] Mission #7 placée dans la file d'oral-trainer (non lancée) : adoption de la voix, des profils et des liens relatifs.
- [ ] Non vérifié : dictée et discussion vocale avec un vrai micro (impossible en navigateur sans tête) — à tester par
      Clément sur Chrome ; une vraie mission du robot sur `fidia-brain` avec redémarrage réel.

### Livré — guide intégré & accès aux applications `brain-guide-1.0` (12/12/2026)
- [x] Bouton « 📖 Guide d'utilisation » (barre du haut) → fenêtre en cartes, fermée par ✕, Échap ou clic à côté (en plein
      écran sur mobile : ✕ ou Échap). Contenu = section 0 de `GUIDE_UTILISATION.md`, entre les balises
      `guide-integre:debut / fin`, lu à chaque ouverture via `GET /api/guide` (`autopilot/guide.py`) : un seul texte.
      Parcours en 3 étapes, rôle des 4 espaces avec « Comment demander (exemples de prompts à copier) » (✅ À faire avec
      bouton 📋 Copier / ❌ À éviter avec la raison), lexique (Mission, Jauge de carburant, Match entre IA, Carnet de bord,
      Apport). L'ancienne rubrique « Les mots de Brain » renvoie à la section 0.
- [x] `app_url` / `app_label` (défaut « 🌐 Ouvrir l'interface du projet ») : registre, `./brain create-project --app-url
      --app-label`, `POST /api/autopilot/projects`, exposés par `/api/spaces`. En-tête d'un projet : « 🌐 Ouvrir
      l'application » (nouvel onglet, `rel=noopener`) + ✏️, sinon « 🔗 Définir l'URL de l'interface ».
      `POST /api/autopilot/app-url` : projets seulement (403 Horizon, 400 autres espaces), `http(s)://` uniquement, sans
      identifiants, espaces ni caractères spéciaux, 300 caractères ; copie du registre dans `var/` ; adresse vide = retrait.
- [x] `oral-trainer` : `app_url: https://fidia.cloud/oral/` (décision de Clément) ; l'inscription d'oral-trainer dans
      `projects.yaml` est désormais commitée. Le relais `/oral/` n'existe pas encore (réponse 401 du mot de passe général).
- [x] Tests : 142 verts (11 nouveaux : `GuideTest`, `AppUrlTest`, `RealRegistryTest`). Chromium 1 440 / 390 px : guide,
      Échap, boutons par espace, refus de `javascript:` affiché ; aucune autre erreur. `fidia-brain` redémarré à 14:02.

### Livré — vocabulaire clair, Atelier & veille des modèles `brain-clarity-1.0` (12/12/2026)
- [x] Décision de Clément (12/12) : l'ancienne console Horizon (radar, dépôt, RAG, plan à 3 voix, IA pouvant agir sur
      Horizon) est conservée telle quelle comme espace séparé `horizon-console` « 🛠️ Console Horizon (historique) » ;
      ses fils (9 messages) y ont été migrés une seule fois (`chat_meta.general_vers_console`).
- [x] `general` = « 💬 Chat Généraliste (Réflexion libre) » : prompt conversationnel pur, Gemini par défaut (Claude, Codex
      au choix), aucun fichier injecté ; moteur dans l'enveloppe, dossier vide `var/chat-libre`, aucun chemin en écriture
      hors dossiers internes du moteur, outils retirés (Claude `--tools ""`, Codex `--sandbox read-only`). Vérifié en réel :
      Gemini et Claude répondent, Claude confirme n'avoir aucun outil, `var/chat-libre` reste vide.
- [x] Vocabulaire et mini-exemples : « 🧪 Atelier (Tester, documenter & cadrer) », « 🤖 Robot Ouvrier (Exécution
      automatique) », « 🔒 Fidia Horizon (Lecture seule — Vitrine protégée) », mission / jauge de carburant / match /
      carnet de bord ; tiroir « ⚙️ Réglages & Système » (modèles, statistiques, radar) ; messages de `./brain` alignés.
      Boutons « 🚀 Transformer en nouveau projet » (Chat Généraliste, avec la conversation ou un apport comme note d'origine)
      et « 📋 Envoyer en mission au Robot Ouvrier » (projet).
- [x] Apports (`autopilot/apports.py`) : analyse sans écriture (pré-contrôle par empreinte et recouvrement des sections,
      puis avis JSON d'une IA sans outils : verdict / existant cité / plan ou angles) ; « ✅ Intégrer » = `docs/apports/`,
      ligne au journal de STATE.md, mission créée, commit sur la branche du projet ; refusé sur Horizon (403), hors projet,
      robot actif ou dossier non propre ; tout est annulé si une étape échoue.
- [x] Veille des modèles (`autopilot/models.py`, `./brain check-models [--sans-test] [--appliquer moteur=modèle]`) :
      catalogues réels (`agy models`, `~codex/.codex/models_cache.json`, modèle Claude lu dans une réponse JSON),
      recommandation = même famille plus récente ou remplaçant officiel, jamais de retour en arrière ; application testée
      avant et après, sauvegarde dans `var/`, retour automatique. Planification interne au service (lundi 10:00 Paris,
      rattrapage après 8 jours, jamais 23:25–01:20) : aucune écriture dans `/etc`. Vérifié en réel : claude-opus-5-5,
      gpt-6.3-astra (absent du catalogue local, plus ancien que lui : pas de recommandation), gemini-4-neon-high.
- [x] Tests : 131 verts (dont 36 nouveaux : `test_web_console.py` étendu, `tests/test_models_check.py`) ; tous les dossiers
      de test sous `var/tests` (plus rien dans /tmp) ; preuve en enveloppe réelle que le Chat Généraliste ne peut créer
      aucun fichier. Chromium 1 440 / 390 px : 0 erreur JavaScript.
- [x] `fidia-brain` redémarré à 13:46 Paris (aucun échange en cours).
- [ ] Non vérifié en réel : une analyse puis une intégration d'apport dans `oral-trainer` (laissée à Clément, écrit dans le projet).

### Livré — console web multi-projets `brain-cockpit-1.0` (12/12/2026)
- [x] Espaces de travail : `general` (chat historique, droits et prompt inchangés), chaque projet de `projects.yaml`,
      `fidia-horizon` protégé en lecture seule (`autopilot/webconsole.py`).
- [x] Conversations cloisonnées par espace dans `var/brain.sqlite` (tables `chat_threads`, `chat_messages`, `chat_active`) ;
      un fil d'un autre espace est refusé ; « Nouveau fil » / Relais ferment le fil sans rien supprimer ; l'ancien
      `history/chat_history.json` est repris une seule fois dans `general` (fichier laissé en place ; 9 messages repris).
- [x] Chat projet : contexte `PROJECT.md` + `STATE.md` + `REFERENTIEL_PEDAGOGIQUE.md` (12 000 car. chacun) ; moteur dans
      l'enveloppe systemd (écriture = `allowed_paths` seulement, `.git` verrouillé) ; espace protégé : aucun chemin du dépôt
      en écriture, enveloppe obligatoire. Refus si le runner traite ce projet, et pendant le créneau 23:25–01:20.
      État « occupé » par espace (un chat projet ne bloque plus les autres espaces).
- [x] API : `GET /api/autopilot/status`, `GET /api/autopilot/projects/<id>`, `POST /api/autopilot/{control, projects,
      tasks, compete, compete-accept, compete-abandon, advise}` — réutilisent `cli.cmd_start/cmd_stop`, `Queue`,
      `create_project`, `compete.accept/abandon`, `metrics.advise` ; écriture refusée (403) sur l'espace protégé.
      Duel lancé en unité systemd transitoire `fidia-brain-compete-*` (survit à un redémarrage de la console ;
      journal `var/logs/compete-<projet>-t<n>.log`).
- [x] `index.html` : barre « Espace de travail » (pastille, dossier cible, 🔒 Lecture seule), onglets « 💬 Atelier » /
      « 🤖 Autopilote, Tâches & Compétition », sélecteur de fil, rafraîchissement 7 s si runner ou duel actif.
      Vérifié dans Chromium 1 440 / 390 px : 0 erreur JavaScript.
- [x] 95 tests verts (`python3 -m unittest discover -s tests`), dont 24 nouveaux (`tests/test_web_console.py`).
- [x] `fidia-brain` redémarré à 12:36 Paris (aucun chat en cours) ; endpoints vérifiés en réel.
- [ ] Non vérifié en réel : un chat projet complet avec un vrai moteur et un duel lancé depuis la console (à faire par Clément).

### Livré — orchestration multi-moteurs `brain-orchestra-1.0` (12/12/2026)
- [x] 3 moteurs dans `projects.yaml` : Claude, Codex (`-m gpt-6.3-astra`, `--config approval_policy="never"`,
      `--skip-git-repo-check`), Gemini CLI 1.5.23 (`agy`, prompt NDJSON / réponse « result », format repris de `app.py`).
      Repli par défaut claude → codex → gemini.
- [x] `./brain check-engines [--ping]` : vérifié en réel, les 3 moteurs répondent « OK » dans l'enveloppe systemd.
- [x] Relais `STATE.md` : bloc « ### Relais — tâche #N » exigé du moteur + bloc factuel tenu par le runner (marqueurs,
      8 derniers) ; reprise après quota avec le travail partiel injecté dans le prompt du moteur suivant.
- [x] `./brain compete` (worktrees dans `/srv/projects/.brain-worktrees`, enveloppe, garde-fou, verify_cmd, arbitre
      anonymisé ou grille objective, mémoire totale 4000M partagée), `compete-accept` (fusion + re-vérification +
      nettoyage), `compete-abandon`. Vérifié en réel : demo-autopilote #2, Claude vs Codex arbitré par Gemini,
      gagnant Codex fusionné (commit `a2f6f69`).
- [x] `./brain advise` + `var/metrics.json` (réussite 1er essai, durée, quotas, duels ; le choix humain fait foi).
- [x] 71 tests (`python3 -m unittest discover -s tests`), dont 33 nouveaux (faux moteurs ; 1 compétition dans l'enveloppe réelle).

### Livré — autopilote `brain-autopilot-1.0` (12/12/2026)
- [x] Registre des univers projet `projects.yaml` (defaults, moteurs, 10 zones protégées, projets).
- [x] `./brain create-project` : dossier `/srv/projects/<id>`, Git (`main` + branche `brain/<id>`), PROJECT.md, STATE.md,
      AGENTS.md, CLAUDE.md (`@AGENTS.md`), test de démarrage, inscription au registre, première file de tâches.
- [x] File de tâches persistante SQLite (`var/brain.sqlite`, hors Git) ; runner à contexte frais (`autopilot/runner.py`).
- [x] Quotas / débit : détection (Claude, Codex, 429, 529), heure de reprise lue dans le message sinon backoff
      5 → 60 min, repli moteur claude → codex, pause enregistrée en base (survit au redémarrage du runner).
- [x] Contrat de preuve : `verify_cmd` (projet ou tâche) obligatoire avant validation ; 3 tentatives puis « bloquée ».
- [x] Garde-fou : enveloppe `systemd-run` (disque en lecture seule sauf `allowed_paths` + dossiers internes du moteur,
      `.git` verrouillé, /tmp privé, MemoryMax 2500M) + contrôle après chaque cycle (fichiers hors `allowed_paths`,
      dépôts protégés, branche). Contrôle sans verrou Git : l'index de Horizon n'est jamais réécrit.
- [x] Un seul worker (verrou `var/runner.lock`) ; créneau sacré 23:25–01:20 Paris respecté (aucune tâche ne déborde dessus).
- [x] `GUIDE_UTILISATION.md` ; 38 tests (`python3 -m unittest discover -s tests`), dont 4 dans l'enveloppe réelle.
- [x] Vérification réelle : projet `demo-autopilote`, tâche #1 traitée par Claude dans l'enveloppe, tests verts,
      commit `97d9f0b` sur `brain/demo-autopilote` ; `./brain start` / `./brain stop` vérifiés.
- [x] Console web : pilotage de l'autopilote ajouté le 12/12/2026 (`brain-cockpit-1.0`, voir ci-dessus).

## 2. Journal
- 20/12/2026 17:52 [Claude Code] `fidia-brain` redémarré (HEAD en ligne), contrôles OK, Horizon intact, aucun commit.
- 20/12/2026 17:55 [Claude Code] `brain-kiss-1.1` : `/api/health`, voyants VPS/Base et Travail, HEAD, 171/171 tests ;
  `bascule.sh` relancé (redémarrage de `fidia-brain`). Horizon intact. Aucun commit.
- 20/12/2026 17:35 [Claude Code] `brain-kiss-1.0` : Studio et ancienne console retirés, console unique à 4 blocs,
  `test_console_kiss.py`, classes de tests HTTP/UI de l'ancienne console retirées de `test_model_trial.py` et
  `test_zip_import.py` (153/153 OK). Archive `/root/archive_fidia_brain_20261220.tar.gz`. Aucun commit, aucun
  redémarrage, Caddy et unités systemd inchangés (bascule préparée dans `/root/brain_kiss_bascule/`).
- 20/12/2026 17:37 [Claude Code] Bascule `brain-kiss-1.0` appliquée avec l'accord de Clément (`bascule.sh`) : Caddy
  rechargé, `fidia-brain-studio` arrêté et désactivé, `fidia-brain` redémarré, contrôles HTTP OK. Horizon intact. Aucun commit.

- 12/12/2026 10:30 [Claude Code] Autopilote livré (voir § 1). Aucun fichier de `/srv/fidia-horizon` ni d'un autre projet
  modifié ; `app.py`, `index.html`, `fidia-brain.service` inchangés. Seule création hors de Brain : `/srv/projects/`.

- 12/12/2026 11:05 [Claude Code] Orchestration multi-moteurs livrée (`brain-orchestra-1.0`, voir § 1). Aucune écriture
  dans `/srv/fidia-horizon` (ses fichiers modifiés datent du 08/12 et du 11/12, hors de cette session) ; `app.py` inchangé.

- 12/12/2026 12:45 [Claude Code] Console web multi-projets livrée (`brain-cockpit-1.0`, voir § 1). Aucune écriture dans
  `/srv/fidia-horizon` ni dans `/srv/projects/*` (seule création de base : fil vide de l'espace `oral-trainer` dans
  `var/brain.sqlite`) ; `projects.yaml` (ajout d'oral-trainer, antérieur) laissé tel quel, non commité.

- 12/12/2026 13:50 [Claude Code] `brain-clarity-1.0` livré (voir § 1). Aucune écriture dans `/srv/fidia-horizon` ni
  dans `/srv/projects/*` ; écritures réelles limitées à `var/` (base, `models_status.json`, `chat-libre/` vide) ;
  `projects.yaml` (ajout d'oral-trainer, antérieur) toujours non commité.

- 12/12/2026 14:10 [Claude Code] `brain-guide-1.0` livré (voir § 1). Écritures : dépôt Brain et `var/` (copie du registre)
  seulement ; ni `/etc/caddy` ni Oral Trainer modifiés (relais et écoute locale = prochaine étape).

- 12/12/2026 17:20 [Claude Code] `brain-voice-diag-1.0` livré (voir § 1). Écritures : dépôt Brain, `var/` (copies du
  registre et d'`index.html`, base migrée, mission #7 d'oral-trainer) ; rien dans `/srv/fidia-horizon` ni dans
  `/srv/projects/*` ; ni `/etc` ni Caddy modifiés (le relais `/oral/` existait déjà).

- 13/12/2026 12:30 [Claude Code] (Robot Ouvrier, tâche #8) `brain-zip-import-1.0` livré (voir § 1). Écritures : dépôt
  Brain seulement (`autopilot/zip_import.py`, `autopilot/webconsole.py`, `autopilot/cli.py`, `app.py`, `index.html`,
  `tests/`, guide, `PROJECT.md`, `STATE.md`) ; essais dans `var/tests` effacés ; aucun service redémarré, aucun commit.

- 14/12/2026 07:50 [Claude Code] Mission nuit `brain-git-impact-1.0` livrée (voir § 1 et `var/RAPPORT_NUIT_GIT_IMPACT.md`).
  Écritures : dépôt Brain (non commité), `var/`, `/etc/systemd/system/fidia-brain-git-sync.{service,timer}` (timer
  activé). Rien dans `/srv/fidia-horizon` ni dans `/srv/projects/*` ; aucun `.env`, clé ou base lu ; aucun service redémarré.

### Relais — tâche #8
- **Fait** : import sécurisé d'archives .zip (contrôle, décompression bornée dans `var/imports/`, inventaire, comparaison,
  avis d'IA sans outils, mission, nouveau projet avec commit « import initial »), route HTTP, bouton de l'Atelier,
  commande `./brain import-zip`, guide (section 0 + section 21). Vérifié par les tests et un essai réel de la CLI.
- **Fichiers touchés** : `autopilot/zip_import.py` (nouveau), `autopilot/webconsole.py`, `autopilot/cli.py`, `app.py`,
  `index.html`, `tests/test_zip_import.py` (nouveau), `tests/test_scope_guard.py`, `GUIDE_UTILISATION.md`, `PROJECT.md`, `STATE.md`.
- **Tests** : `python3 -m unittest discover -s tests` → `Ran 200 tests … OK` (code 0) ; `node --check` du JavaScript → 0.
- **Points d'attention** : la route d'envoi est `api/imports/archive` (corps brut) et doit rester AVANT la limite JSON de
  3 Mo et avant la route `…/upload` de `do_POST` ; le contenu décompressé reste dans `var/imports/` (pas de purge
  automatique : à prévoir) ; l'avis de l'IA tourne en arrière-plan avec `claim_space` (si l'espace est occupé : avis
  automatique, sans IA) ; la mission pointe vers le dossier `var/imports/…/contenu` (lisible par le robot, jamais exécuté).
  Non vérifiés : vrai navigateur, vraie IA.
- **Prochaine étape exacte** : dans la console, espace `📁 oral-trainer` → 🧪 Atelier → « 📦 Importer une archive » avec un
  .zip réel, puis vérifier l'inventaire, le comparatif et l'avis (hors 23:25–01:20).

- 13/12/2026 21:15 [Claude Code] (Robot Ouvrier, tâche #9) `brain-model-trial-1.0` livré (voir § 1). Écritures : dépôt
  Brain seulement (`autopilot/model_trial.py`, `config.py`, `sandbox.py`, `webconsole.py`, `cli.py`, `app.py`,
  `index.html`, `tests/test_model_trial.py`, guide, `PROJECT.md`, `STATE.md`) ; essais dans `var/tests` ; aucun
  service redémarré, aucun commit, `/srv/sandboxes` non créé.

### Relais — tâche #9
- **Fait** : bac à sable « 🧪 Essai de modèle » (copie `git clone --local --no-hardlinks` dans `/srv/sandboxes/`,
  branche `essai/<modele>/<sujet>`, `data/` en lecture seule, aucun accès à systemctl, tests avant / après, commit
  sur la branche d'essai, `RAPPORT.md` + `essai.patch`), API, CLI, bloc de l'Atelier, guide (section 0 + section 22).
  Vérifié par les tests (faux moteur, enveloppe systemd réelle, serveur HTTP réel).
- **Fichiers touchés** : `autopilot/model_trial.py` (nouveau), `autopilot/config.py`, `autopilot/sandbox.py`,
  `autopilot/webconsole.py`, `autopilot/cli.py`, `app.py`, `index.html`, `tests/test_model_trial.py` (nouveau),
  `GUIDE_UTILISATION.md`, `PROJECT.md`, `STATE.md`.
- **Tests** : `python3 -m unittest discover -s tests` → `Ran 223 tests … OK` (code 0) ; `node --check` du JavaScript → 0.
- **Points d'attention** : (1) `SocketBindDeny=any` n'est PAS appliqué par systemd 255 ici (vérifié) : la protection
  réelle des ports = arrêt de tous les processus de l'enveloppe en fin d'essai + consigne ; un port de production déjà
  occupé ne peut de toute façon pas être repris. (2) L'essai tourne dans un fil du service : un redémarrage de
  `fidia-brain` l'interrompt (affiché « ⚠️ interrompu », la copie reste). (3) Seul le dernier commit du projet est
  copié (fichiers non enregistrés absents, signalé dans le rapport). (4) Pas de purge automatique de `/srv/sandboxes`
  (bouton 🧹 / `./brain essai-nettoyer`). (5) Les routes `/essais` et `/essais/doc` de `do_GET` sont placées avant les
  correspondances larges (`history`, `status`, `audit`) : à garder ainsi. (6) Le verrou d'essai est indépendant de
  celui du Robot Ouvrier (les deux peuvent tourner en même temps, mémoire plafonnée par `memory_max`).
- **Prochaine étape exacte** : dans la console, espace `📁 demo-autopilote` → 🧪 Atelier → « 🧪 Essai de modèle » →
  moteur codex, consigne courte → vérifier rapport, .patch et projet d'origine inchangé (hors 23:25–01:20).

- 17/12/2026 08:50 [Claude Code] Tâche #10 (accueil de Fidia Studio) non réalisée : tous les livrables sont dans `studio/`,
  absent des `allowed_paths`. Aucun fichier de `studio/` modifié ; seul `STATE.md` est mis à jour. Aucun commit, aucun
  redémarrage.

### Relais — tâche #10
- **Fait** : analyse seulement. **Aucun livrable de la mission n'est réalisé.** Les fichiers demandés (`studio/index.html`,
  `studio/static/`, `studio/GUIDE_UTILISATION.md`, `studio/tests/`) sont hors des chemins autorisés au robot : y écrire
  aurait déclenché le garde-fou (tâche bloquée, runner arrêté).
- **Fichiers touchés** : `STATE.md` uniquement.
- **Tests** (état de départ, sans changement de code) : `python3 -m unittest discover -s tests` → 242 tests OK ;
  `python3 -m unittest discover -s studio/tests` → 17 tests OK.
- **Points d'attention** : (1) Si le runner affiche cette tâche « VALIDÉE », c'est un faux positif : la `verify_cmd` ne teste
  que `tests/`, et un moteur ne peut pas déclarer une tâche bloquée. (2) Ouvrir `studio/` au robot est une décision de
  Clément : `PROJECT.md` présente Studio comme un ajout isolé, avec son propre service. (3) Pour la reprise :
  `studio/index.html` a déjà une section `#help`, ouverte par « Comment ça fonctionne » et « Aide », à compléter plutôt
  qu'à dupliquer ; tout bouton `data-panel` ou `data-example` est câblé par `studio/static/app.js` ; la CSP interdit les
  scripts en ligne, donc la mémorisation de l'encart (`localStorage`) va dans `app.js`. (4) `studio/server.py` relit la
  page, le CSS et le JS à chaque requête : ces changements seraient visibles en ligne dès l'écriture, sans redémarrage.
- **Prochaine étape exacte** : Clément ajoute `- /srv/fidia-brain/studio` sous `allowed_paths` du projet `fidia-brain`
  dans `projects.yaml` et enregistre ce changement (le robot refuse un dossier non propre), puis recrée la mission #10
  avec la vérification `python3 -m unittest discover -s tests && python3 -m unittest discover -s studio/tests`.

## 3. Parking lot
- (20/12) Redémarrage système en attente (paquets noyau `linux-image-6.8.0-155`, `libc6`) : à planifier hors créneau
  avec Clément ; c'est la seule raison du WARN actuel.
- (20/12) `autopilot/webconsole.py` : fonctions de l'ancienne console devenues mortes (chat, apports, `prompt_helper_api`
  qui importe `user_profiles`, supprimé) ; ne garder que `zip_analyse` (CLI) et `models_tick`, en lot dédié.
- (20/12) Après bascule : supprimer `/etc/systemd/system/fidia-brain-studio.service` et décider du sort de
  `/var/lib/fidia-brain-studio/` (archivé, conservé en place).
- (20/12) Console : historique des dernières exécutions (aujourd'hui, seule la dernière sortie est gardée en mémoire).
- (17/12) Robot Ouvrier : permettre à un moteur de déclarer une tâche « bloquée » (motif affiché) au lieu d'une fausse
  validation quand la `verify_cmd` passe sans livrable.
- (17/12) Création de mission : avertir quand la consigne cite un chemin hors des `allowed_paths` du projet.
- (14/12) Afficher le dernier `var/sync_github_report.md` dans le 🩺 Diagnostic de la console.
- (14/12) Tenir `impact_rules` à jour automatiquement (détection du service systemd et de la route Caddy) plutôt qu'à la main.
- (14/12) Liste d'exceptions par dépôt (`.secretsallow`) si le filtre « faux jetons de test » se révèle trop étroit.
- 🧪 Essais : purge automatique des copies de `/srv/sandboxes` de plus de 14 jours (rapports et .patch conservés).
- 🧪 Essais : « 📋 Créer une mission depuis ce .patch » (le Robot Ouvrier l'applique et le valide par les tests).
- 🧪 Essais : lancer le même essai sur 2 modèles et comparer les .patch côte à côte (pont avec le Match entre IA).
- 🧪 Essais : blocage effectif des ports (espace réseau privé avec relais vers les API des moteurs) si systemd ne
  sait pas appliquer `SocketBindDeny`.
- Notification (e-mail / Hermes) quand une tâche passe « bloquée » ou qu'une alerte du garde-fou est levée.
- `./brain add-tasks --fichier taches.yaml` pour charger un lot de tâches d'un coup.
- Réveil plus rapide sur `./brain stop` quand la file est vide (aujourd'hui jusqu'à 60 s).
- Conseiller → runner : choisir automatiquement le moteur conseillé par catégorie (aujourd'hui : ordre fixe du projet).
- `./brain compete --auto` : lancer d'office un duel quand le conseiller l'estime utile (aujourd'hui : manuel).
- Console : graphique des métriques par moteur et par catégorie (aujourd'hui : compteurs texte).
- Atelier : accepter aussi PDF / Word dans les apports (extraction de texte) ; aujourd'hui .md, .txt, .csv, .json.
- Veille des modèles : notification (Hermes / e-mail) quand un nouveau modèle est conseillé.
- Guide intégré : recherche plein texte et lien direct vers une carte (ex. `#guide/projets`).
- `app_url` : petit indicateur « application joignable / injoignable » à côté du bouton 🌐.
- Chat Généraliste : recherche web facultative (aujourd'hui : connaissances du modèle seulement, par conception).
- Console : choix des moteurs et de l'arbitre d'un duel par menus plutôt que par saisie libre.
- Voix : synthèse vocale côté serveur (voix française plus naturelle) si la voix du navigateur déçoit.
- Diagnostic : planification hebdomadaire avec notification si 🔴 ; historique des relevés.
- ✨ Assistant : mémoriser les propositions retenues pour affiner le style des missions.
- Profils : sélection du profil dans l'interface (aujourd'hui : Clément par défaut, paramètre `user` de l'API).
- 📦 Imports : purge automatique des dossiers `var/imports/` de plus de 30 jours (aujourd'hui : conservés).
- 📦 Imports : aperçu côte à côte d'un fichier modifié (diff lisible dans la console) et accepter aussi `.tar.gz`.
- 📦 Imports : « intégrer directement les fichiers nouveaux » sans passer par le robot (copie + commit, après accord).

## Relais inter-moteurs (tenu par le runner — ne pas effacer les marqueurs)
<!-- brain:relais:debut -->
- **17/12/2026 08:47** · tâche #10 « Clarifier l'accueil de Fidia Studio : par où commencer » · moteur **claude** · essai 1 · 3 min 30 s · **VALIDÉE**
  - Fichiers touchés : STATE.md
  - Vérification : `python3 -m unittest discover -s tests` OK
- **13/12/2026 20:54** · tâche #9 « Bac à sable isolé « 🧪 Essai de modèle » sur copie locale Git » · moteur **claude** · essai 1 · 12 min 43 s · **VALIDÉE**
  - Fichiers touchés : GUIDE_UTILISATION.md, PROJECT.md, STATE.md, app.py, autopilot/cli.py, autopilot/config.py, autopilot/model_trial.py, autopilot/sandbox.py, autopilot/webconsole.py, index.html, tests/test_model_trial.py
  - Vérification : `python3 -m unittest discover -s tests` OK
- **13/12/2026 12:25** · tâche #8 « Import sécurisé d'archives .zip et comparaison de projet » · moteur **claude** · essai 1 · 12 min 5 s · **VALIDÉE**
  - Fichiers touchés : GUIDE_UTILISATION.md, PROJECT.md, STATE.md, app.py, autopilot/cli.py, autopilot/webconsole.py, autopilot/zip_import.py, index.html, tests/test_scope_guard.py, tests/test_zip_import.py
  - Vérification : `python3 -m unittest discover -s tests` OK
<!-- brain:relais:fin -->
