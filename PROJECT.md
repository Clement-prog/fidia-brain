# Fidia Brain — Console & Autopilote

## Objectif
Fidia Brain est la console de pilotage de Clément (Fidia Patrimoine) : un chat de réflexion, un espace par projet
(Atelier) et un Robot Ouvrier qui réalise seul des missions validées par les tests. Adresse : https://fidia.cloud/brain/
(service systemd `fidia-brain`, `127.0.0.1:9144`, derrière le relais Caddy et son mot de passe).

## Architecture (où se trouve quoi)
- `app.py` : serveur HTTP (bibliothèque standard), routes `/brain/api/*`, page `index.html`, fichiers `static/`.
- `index.html` : toute l'interface (HTML, CSS, JavaScript), liens **relatifs** (`api/…`, `static/…`).
- `autopilot/` : registre (`registry.py`), file des missions (`taskqueue.py`, SQLite `var/brain.sqlite`), robot
  (`runner.py`), enveloppe système (`sandbox.py`), garde-fou (`scope_guard.py`), console (`webconsole.py`),
  durée (`estimate.py`), diagnostic (`diagnostic.py`), assistant de formulation (`prompt_helper.py`), guide (`guide.py`),
  import sécurisé d'archives .zip (`zip_import.py`, décompression dans `var/imports/` seulement, jamais exécutée),
  🧪 essai de modèle (`model_trial.py` : copie `git clone --local --no-hardlinks` dans `/srv/sandboxes/`, branche
  `essai/<modèle>/<sujet>`, `data/` en lecture seule, rapport + `.patch` dans `/srv/sandboxes/rapports/`).
- `voice_service.py` + `static/voice-widget.js` : module vocal partagé (aussi pour Oral Trainer).
- `user_profiles.py` + `users.yaml` : profils (Clément = clés du serveur ; autres profils extensibles).
- `tests/` : `python3 -m unittest discover -s tests` (doit rester vert).
- `GUIDE_UTILISATION.md` : guide ; sa section 0 est affichée par le bouton « 📖 Guide d'utilisation ».
- `STATE.md` : carnet de bord de Brain (jamais celui de Fidia Horizon).

## Règles non négociables
- Ne jamais écrire dans `/srv/fidia-horizon` ni dans un autre projet ; ne pas toucher `var/`, `projects.yaml`,
  `ops/`, `.git` (verrouillés pour le robot).
- Créneau protégé 23:25–01:20 (Paris) : aucune opération lourde, aucun appel à quota, aucun redémarrage.
- Aucun secret dans les fichiers ; les clés restent dans l'environnement du serveur.
- Style : français clair, pédagogique et professionnel ; « Fidia » (seul le F en majuscule), jamais « FIDIA ».
- Tout nouvel écran ou bouton arrive avec son explication dans le guide et ses tests.
- Ne redémarre pas toi-même le service : après une mission validée qui touche `app.py`, `index.html` ou
  `autopilot/`, le robot redémarre `fidia-brain` 3 secondes plus tard, de façon détachée.


## Brain Studio — 2026-12-14

Ajout isolé autorisé : `studio/`, aperçu https://fidia.cloud/brain/studio/, service séparé `fidia-brain-studio` sur 9146 sous codex, base privée hors dépôt `/var/lib/fidia-brain-studio/studio.sqlite`. Guide `studio/GUIDE_UTILISATION.md`, tests `studio/tests/`. Les fichiers et le service de la console historique restent distincts. Rapport `/home/codex/fidia-audit/20261214-brain-studio/Rapport.md`. Aucune nouvelle permission de modification des autres projets ne découle de cet ajout.


## Brain Studio en production — 2026-12-14T23:27:47+01:00

Demande explicite utilisateur appliquée : `/brain` et `/brain/` redirigent vers `/brain/studio/`, désormais entrée principale de Brain. Console complète conservée à `/brain/console.html` avec bouton Studio ; trois liens inverses mis à jour dans Studio. Le nom de fichier conserve les chemins relatifs API/static historiques. Protection existante inchangée. Sources HTML et routage Caddy seuls modifiés ; aucun redémarrage applicatif, seul rechargement Caddy, aucune tâche ni donnée modifiée.

28 contrôles DOM/audio simulés et 13 contrôles HTTPS/non-régression réussis ; JS et IDs historiques de la console conservés. Rendu appareil non certifié. Rapport `/home/codex/fidia-audit/20261214-brain-production/Rapport.md`. Sauvegarde `/var/backups/fidia-brain-studio/production-20261214T222649Z`. Les mentions antérieures « Studio aperçu » et console principale `/brain/` décrivent désormais l’état précédent. Drive reporté.
