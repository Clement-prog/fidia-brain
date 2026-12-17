# Carte d'architecture — Fidia Brain (index pour audit externe)

> À l'attention des relecteurs externes (Gemini, ChatGPT…) branchés **en lecture seule** sur les dépôts GitHub privés.
> Objectif : comprendre l'architecture sans explorer à l'aveugle. Ce document ne contient aucun secret ; les clés
> vivent uniquement dans l'environnement du serveur, jamais dans Git.
> Mise à jour : 14/12/2026.

## 1. Vue d'ensemble du serveur

```
                    Internet (HTTPS)
                          │
                 ┌────────▼────────┐  relais Caddy (TLS + mot de passe)
                 │  fidia.cloud    │
                 └──┬──────────┬───┘
       /brain*      │          │   /oral/*
   ┌────────────────▼──┐   ┌───▼──────────────────────┐
   │ Fidia Brain       │   │ Oral Trainer             │
   │ /srv/fidia-brain  │   │ /srv/projects/oral-trainer│
   │ service           │   │ service                  │
   │ fidia-brain       │   │ oral-trainer             │
   │ 127.0.0.1:9144    │   │ 127.0.0.1:8765           │
   └──┬─────────┬──────┘   └───▲──────────────────────┘
      │         │ pilote       │ missions du Robot Ouvrier (commits sur brain/oral-trainer)
      │         ▼              │
      │   Robot Ouvrier (runner) ──► univers projet /srv/projects/<id>  (oral-trainer, demo-autopilote, …)
      │         │ systemd-run par tâche, périmètre allowed_paths, contrôle après chaque cycle
      │         ▼
      │   var/brain.sqlite (file de tâches, hors Git)
      │
      └──► lecture seule ──► /srv/fidia-horizon (production financière, JAMAIS modifiée par Brain)
```

| Brique | Rôle | Dépôt GitHub (privé) |
|---|---|---|
| `/srv/fidia-brain` | Console web de Clément (chat, Atelier par projet, Robot Ouvrier), CLI `./brain`, registre des projets | `Clement-prog/fidia-brain` (branche `master`) |
| `/srv/projects/oral-trainer` | Application d'entraînement à l'oral (communication, négociation, leadership) | `Clement-prog/oral-trainer` (branche `brain/oral-trainer`) |
| `/srv/projects/demo-autopilote` | Projet de démonstration du Robot Ouvrier | aucun (local) |
| `/srv/fidia-horizon` | Plateforme d'analyse financière en production — **hors périmètre** de Brain | séparé, non concerné |

## 2. Fidia Brain — points d'entrée

| Fichier / dossier | Rôle |
|---|---|
| `app.py` | Serveur HTTP (bibliothèque standard), routes `/brain/api/*`, sert `index.html` et `static/`. Lancé en `python3 -I` par le service `fidia-brain`. |
| `index.html`, `static/` | Toute l'interface (HTML/CSS/JS), liens relatifs. |
| `brain` | CLI en français : `./brain create-project`, `add-task`, `start/stop/status`, `logs`, `check-engines`… (→ `autopilot/cli.py`). |
| `projects.yaml` | **Registre** : `defaults`, `engines` (Claude, Codex, Gemini), `protected` (chemins intouchables), `projects` (un univers par projet : chemin, branche, `allowed_paths`, `verify_cmd`, `github_repo`, `impact_rules`). |
| `autopilot/` | Cœur de l'autopilote (voir § 3). |
| `ops/` | Exploitation : `sync_github_all.py` (synchronisation GitHub anti-secrets), unités systemd modèles (`fidia-brain-runner.service`, `fidia-brain-git-sync.{service,timer}`). |
| `voice_service.py`, `user_profiles.py`, `users.yaml` | Module vocal (prévu pour être partagé avec Oral Trainer ; non branché à ce jour) et profils utilisateurs (aucune clé dans le fichier). |
| `tests/` | Suite `unittest` (voir § 5). |
| `STATE.md`, `PROJECT.md`, `GUIDE_UTILISATION.md` | Carnet de bord, fiche projet, guide utilisateur. |
| `CLAUDE.md`, `GEMINI.md`, `BRIDGE.md` | Liens vers les consignes partagées d'agents (dans Horizon — lecture seule). |

## 3. Autopilote (`autopilot/`)

| Module | Rôle |
|---|---|
| `registry.py` | Lecture/écriture verrouillée et atomique de `projects.yaml` ; fusion `defaults` + projet ; contrôle des chemins protégés. |
| `create_project.py` | Crée un univers projet : dossier, gabarits (`templates/`), `.gitignore` durci, dépôt Git (`main` + `brain/<id>`), remote `origin` GitHub, entrée registre (`github_repo`, squelette `impact_rules`), première tâche. |
| `taskqueue.py` | File de tâches persistante SQLite + journal d'événements. |
| `runner.py` | Boucle autonome à contexte frais : un worker, une tâche à la fois, `verify_cmd` obligatoire avant commit. |
| `sandbox.py` | Enveloppe `systemd-run` par tâche (mémoire, chemins inscriptibles limités). |
| `scope_guard.py` | Vérifie après chaque cycle qu'aucun chemin hors `allowed_paths` / protégé n'a changé. |
| `engines.py`, `quota.py`, `metrics.py`, `models.py` | Moteurs d'IA, détection de quotas et reprise, performances, veille des modèles. |
| `handoff.py` | Relais structuré inter-moteurs dans le `STATE.md` du projet. |
| `compete.py`, `model_trial.py` | Mise en concurrence de moteurs et essais de modèles dans des copies Git isolées. |
| `zip_import.py`, `apports.py` | Import sécurisé d'archives et de documents (jamais exécutés). |
| `webconsole.py`, `guide.py`, `diagnostic.py`, `estimate.py`, `prompt_helper.py` | Cockpit web, guide intégré, diagnostic serveur, estimation de durée, aide à la formulation. |
| `templates/` | `AGENTS.md`, `PROJECT.md`, `STATE.md`, test de fumée des nouveaux projets (avec « Contrôle d'impact pré-clôture » et règle d'audit externe). |

## 4. Flux principaux

1. **Création d'un projet** : console ou `./brain create-project <id>` → univers `/srv/projects/<id>` + registre + dépôt
   `git@github.com:Clement-prog/<id>.git` (créé via `gh` si disponible, sinon commande consignée dans le `STATE.md` du projet).
2. **Mission** : tâche en file → runner → moteur d'IA dans l'enveloppe systemd → `verify_cmd` → commit sur `brain/<id>`
   par le runner (jamais par l'agent) → contrôle de périmètre.
3. **Synchronisation GitHub** (`ops/sync_github_all.py`, timer `fidia-brain-git-sync.timer` toutes les 2 h de 02:10 à
   22:10, Paris) : pour chaque projet actif avec `origin`, scan de l'index et des commits non poussés (jetons
   `AIza…`, `sk-…`, `pplx-…`, `ghp_…`, `PRIVATE KEY`, fichiers `.env`, `*.db`, `*.sqlite*`, `*.pem`, `*.key` + motifs
   du registre) → projet **bloqué** au moindre soupçon (alerte dans `var/sync_github_report.md`), sinon
   `git push origin <branche>` des commits déjà validés si `auto_push: true`. Jamais de `git add`, de commit ni de `--force`.
4. **Audit externe** : les relecteurs lisent GitHub ; leurs propositions arrivent sur une branche `audit/<sujet>` ou
   sont rejouées localement, puis validées par `verify_cmd` avant fusion.

## 5. Stratégie de tests

- Commande unique par projet : `python3 -m unittest discover -s tests` (Brain : 240+ tests, ~1 min 30).
- Isolation : chaque test de Brain travaille dans un dossier temporaire (registre, file, projets, faux dépôt
  « protégé » jouant Horizon) ; moteurs d'IA simulés (`tests/fake_engine.py`) ; aucune création de dépôt GitHub réel
  (`BRAIN_NO_GITHUB=1`), dépôts distants simulés par des dépôts nus locaux.
- Fichiers clés : `test_create_project.py`, `test_scope_guard.py`, `test_orchestration.py`, `test_quota_and_runner.py`,
  `test_git_impact.py` (`.gitignore`, `github_repo`, `impact_rules`, détection de secrets, `--dry-run`).
- Règle : toute fonctionnalité livrée ajoute ou étend un test ; une modification qui casse un test existant est annulée.

## 6. Règles de sécurité

- **Secrets** : jamais dans Git. `.gitignore` des nouveaux projets : `.env*`, `*.pem`, `*.key`, `*.sqlite*`, `*.db*`,
  `*.zip`, `*.log`, `*.bak*`, `__pycache__/`, `.pytest_cache/`, `.venv/`, `data/*.db`, `data/*.sqlite*`, `history/`.
  Double barrière : la synchronisation bloque tout push suspect.
- **Chemins protégés** (`protected` du registre) : production Horizon, Brain lui-même (pour le robot), projets
  historiques, documentation d'exploitation. Le robot ne peut écrire que dans les `allowed_paths` de son projet.
- **Créneau sacré** 23:25–01:20 (Paris) : aucune opération lourde, aucun appel réseau à quota, aucun push.
- **Services** : la cartographie `impact_rules` de chaque projet (service systemd, route Caddy, dépendances
  partagées, motifs sensibles) sert au « Contrôle d'impact pré-clôture » ; jamais de redémarrage à l'aveugle.
- **Données** : `var/` (file de tâches, journaux, rapports) et `history/` ne sont jamais versionnés.

## 7. Cartographie d'impact (extrait de `projects.yaml`)

| Projet | Service systemd | Route publique | Dépendances partagées |
|---|---|---|---|
| `fidia-brain` | `fidia-brain.service` | `https://fidia.cloud/brain/` | Caddy, port local 9144, `/srv/projects`, file `var/brain.sqlite`, runner transitoire |
| `oral-trainer` | `oral-trainer.service` | `https://fidia.cloud/oral/` | Caddy, port local 8765, `data/` hors Git, runner Fidia Brain |
| `demo-autopilote` | — | — | runner Fidia Brain |


## Brain Studio — 2026-12-14

Exception plus spécifique à `/brain*` : `/brain/studio*` → `127.0.0.1:9146` (`fidia-brain-studio.service`, codex). Code `studio/`, stockage privé `/var/lib/fidia-brain-studio/studio.sqlite`. Le relais remplace l’en-tête d’identité par l’utilisateur réellement authentifié. Lecture des projets/missions via l’API locale 9144 ; seul un POST de mission explicitement confirmé peut ajouter une tâche par le circuit existant. Aucun accès SQL direct à la base Brain, aucune commande système offerte à l’IA.

Conversation et maquettes : Gemini Flash ; voix native : Gemini Live, jeton temporaire à usage unique et connexion navigateur directe, aucun enregistrement audio conservé. Configuration fournisseur chargée par systemd depuis l’environnement existant. Limites service 192 Mio / 20 % CPU ; pas de timer. Guide détaillé : `studio/GUIDE_UTILISATION.md`. Rapport : `/home/codex/fidia-audit/20261214-brain-studio/Rapport.md`.


## Brain Studio — imports de fichiers et ZIP (2026-12-14T23:21:58+01:00)

Ajout autorisé et installé : pièces jointes multiples, glisser-déposer, décompression ZIP privée, inventaire/recherche/lecture, images et aperçu HTML statique isolé. Les imports sélectionnés alimentent la conversation, la fiche, la maquette et les références d’une mission explicitement validée. Nouveau module `studio/attachments.py`, stockage `/var/lib/fidia-brain-studio/attachments/` séparé par accès ; aucun changement du schéma SQLite. Formats non lus et couverture partielle explicitement signalés. Aucun programme importé exécuté.

16 tests serveur, 27 contrôles DOM/audio simulés, lecture réelle HTML/image/PDF par le modèle et parcours HTTPS ZIP réussis. Fichier de test supprimé après contrôle. Seul Studio redémarré à 23 h 20 Paris, avant le créneau protégé ; Brain, Horizon et les tâches inchangés. Rapport `/home/codex/fidia-audit/20261214-brain-imports/Rapport.md`, guide `studio/GUIDE_UTILISATION.md`. Sauvegarde `/var/backups/fidia-brain-studio/imports-20261214T222033Z`. Rendu réel sur appareil encore à confirmer ; Drive reporté.


## Brain Studio en production — 2026-12-14T23:27:47+01:00

Demande explicite utilisateur appliquée : `/brain` et `/brain/` redirigent vers `/brain/studio/`, désormais entrée principale de Brain. Console complète conservée à `/brain/console.html` avec bouton Studio ; trois liens inverses mis à jour dans Studio. Le nom de fichier conserve les chemins relatifs API/static historiques. Protection existante inchangée. Sources HTML et routage Caddy seuls modifiés ; aucun redémarrage applicatif, seul rechargement Caddy, aucune tâche ni donnée modifiée.

28 contrôles DOM/audio simulés et 13 contrôles HTTPS/non-régression réussis ; JS et IDs historiques de la console conservés. Rendu appareil non certifié. Rapport `/home/codex/fidia-audit/20261214-brain-production/Rapport.md`. Sauvegarde `/var/backups/fidia-brain-studio/production-20261214T222649Z`. Les mentions antérieures « Studio aperçu » et console principale `/brain/` décrivent désormais l’état précédent. Drive reporté.
