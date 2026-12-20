# Fidia Brain — Console & Autopilote

## Objectif
Fidia Brain est la console de Clément (Fidia Patrimoine) : une page unique pour lancer un agent (Claude, Codex ou
Gemini) dans un dossier du serveur, ou sur tout le serveur (mode Auto), et suivre sa sortie, plus un autopilote en arrière-plan (`./brain`) qui réalise des
missions validées par les tests. Adresse : https://fidia.cloud/brain/ (service systemd `fidia-brain`,
`127.0.0.1:9144`, derrière le relais Caddy et son mot de passe).

## Architecture (où se trouve quoi)
- `app.py` : serveur HTTP (bibliothèque standard), routes `/brain/api/{folders,state,run,stop,output,health}`, page
  `index.html`, veille hebdomadaire des modèles en tâche de fond.
- `index.html` : page unique à 4 blocs (dossier + badge RW/RO réel + agent + voyants « VPS/Base » et « Travail » ;
  Mission ; sortie brute ; STATE.md). `/api/health` : lecture seule (systemd, `/proc`, PostgreSQL en read-only, bloc
  `HORIZON_HEALTH`, file de l'autopilote), cache 45 s.
- `projects.yaml`, section `console` : agents proposés et inventaire des dossiers (`label`, `description`, `status`,
  `url`). Ce `status` d'affichage est distinct du `status: active` des projets, lu par le robot et la synchronisation.
- `autopilot/` : registre (`registry.py`), file des missions (`taskqueue.py`, SQLite `var/brain.sqlite`), robot
  (`runner.py`), enveloppe système (`sandbox.py`), garde-fou (`scope_guard.py`), moteurs (`engines.py`),
  veille des modèles (`models.py`), import d'archives (`zip_import.py`), essais de modèle (`model_trial.py`),
  diagnostic (`diagnostic.py`), fonctions de l'ancienne console encore utilisées par la CLI (`webconsole.py`).
- `ops/` : synchronisation GitHub anti-secrets et unités systemd modèles.
- `tests/` : `python3 -m unittest discover -s tests` (doit rester vert) ; `test_console_kiss.py` couvre la console (+ banc Chromium
  `ui_console_kiss.cjs`, API simulée).
- `GUIDE_UTILISATION.md` : guide court de la console.
- `STATE.md` : carnet de bord de Brain (jamais celui de Fidia Horizon).

## Règles non négociables
- Créneau protégé 23:25–01:20 (Paris) : aucune opération lourde, aucun appel à quota, aucun redémarrage sans
  validation ; la console demande une confirmation avant tout lancement, et l'agent n'écrit qu'après accord.
- Le robot de l'autopilote n'écrit que dans les `allowed_paths` de son projet ; `var/`, `projects.yaml`, `ops/` et
  `.git` restent verrouillés pour lui.
- La console lance l'agent directement dans le dossier choisi, avec les droits réels affichés (`RW` / `RO`) :
  tout agent reçoit `CONSIGNE` (`app.py`) : en cas d'ambiguïté ou d'impact fort, il explique et questionne avant d'agir. `fidia_clair_v2.html` de Horizon n'est jamais modifié.
- Aucun secret dans les fichiers ; les clés restent dans l'environnement du serveur.
- Style : français clair, pédagogique et professionnel ; « Fidia » (seul le F en majuscule), jamais « FIDIA ».
- Pas de commit ni de redémarrage de service sans accord explicite de Clément.
