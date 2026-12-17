# Guide d'utilisation — Autopilote Fidia Brain

Ce guide explique, pas à pas, comment confier du travail à Fidia Brain **sans surveiller** :
il crée un projet isolé, enchaîne les tâches tout seul, se met en pause quand un quota d'IA
est atteint, reprend ensuite, et ne valide une tâche que si les tests passent.

> Toutes les commandes se tapent dans le terminal du serveur, **après** s'être placé dans
> le dossier de Brain. Copiez-collez chaque bloc tel quel.

```bash
cd /srv/fidia-brain
```

---

## 0. Prise en main express (le même texte que le bouton « 📖 Guide d'utilisation » de la console)

<!-- guide-integre:debut -->
<!-- Ce passage est affiché tel quel, en cartes, par le bouton « 📖 Guide d'utilisation » de https://fidia.cloud/brain/.
     Le modifier ici suffit : la console le relit à chaque ouverture. Garder la mise en forme : ### rubrique,
     #### carte, « - ✅ À faire : », « - ❌ À éviter : », « > » pour un exemple. -->
Fidia Brain est un atelier où plusieurs IA travaillent pour vous. Une idée y suit toujours le même chemin : on y **réfléchit**, on la **prépare**, puis un robot la **réalise** et la vérifie.

### 🧭 Le parcours d'une idée en 3 étapes

#### 1. 💬 Chat Généraliste — réfléchir librement
On discute de n'importe quel sujet, comme avec un collègue très cultivé. **Rien n'est modifié** : aucun fichier n'est lu ni écrit.
> Ex. : « Aide-moi à structurer mon idée d'outil de suivi des rendez-vous clients. »
- Quand l'idée est mûre : bouton **🚀 Transformer en nouveau projet**.

#### 2. 🧪 Atelier (dans un projet) — tester et préparer
On vérifie que l'idée tient debout, on dépose des notes ou des documents, et on prépare les missions.
- **📄 Ajouter un document ou une idée** : l'IA compare d'abord à ce qui existe (tri anti-doublon) et dit *Nouveau & utile*, *Complémentaire* ou *Déjà couvert*.
> Ex. : vous collez « idées de quiz » → *Complémentaire*, la fiche du projet est citée, un plan est proposé.
- Quand la demande est claire : bouton **📋 Envoyer en mission au Robot Ouvrier**.

#### 3. 🤖 Robot Ouvrier — réaliser automatiquement
Le robot exécute les missions validées **une par une**, et ne les déclare finies que si les tests du projet passent.
- **⛽ Jauge de carburant** : le quota restant de chaque IA ; jauge vide = le robot attend ou passe à une autre IA.
- **🏁 Match entre IA** : deux IA font la même mission, vous choisissez le gagnant.
> Ex. : mission « Ajouter un minuteur de 2 minutes » → code écrit, tests passés, enregistré.

### 🗂️ Le rôle de chaque espace

#### 💬 Chat Généraliste (Réflexion libre)
Pour penser à voix haute, se faire expliquer un sujet ou comparer des options. Gemini est proposé par défaut ; Claude ou Codex au choix.
- **Peut** : répondre, structurer, proposer des plans. **Ne peut pas** : lire ou modifier un fichier.
**Comment demander (exemples de prompts à copier)**
- ✅ À faire : « Aide-moi à structurer mon idée d'outil de suivi des rendez-vous : objectif, utilisateurs, 3 fonctions essentielles. »
- ✅ À faire : « Compare SCPI et ETF immobilier pour un client de 45 ans, en 5 critères, sous forme de tableau. »
- ❌ À éviter : « Modifie le fichier de mon projet. » → ici rien n'est modifiable : passez par l'espace du projet.
- ❌ À éviter : « Fais un truc sur l'immobilier. » → trop vague : dites le but, le public et la forme attendue.

#### 📁 Projets actifs (écriture autorisée dans leur dossier)
Un espace par projet (ex. `📁 oral-trainer`). L'IA connaît la fiche du projet, son carnet de bord et son référentiel, et **n'écrit que dans son dossier**. Le bouton **🌐 Ouvrir l'application** ouvre le résultat dans un nouvel onglet.
**Comment demander (exemples de prompts à copier)**
- ✅ À faire : « Ajoute un minuteur de 2 minutes visible sur l'écran d'entraînement ; il devient rouge à 15 secondes de la fin. »
- ✅ À faire : « Est-ce faisable d'exporter le débriefing en PDF ? Réponds sans rien modifier : étapes, risques, durée. »
- ✅ À faire : « Que reste-t-il à faire selon le carnet de bord ? Propose les 3 prochaines missions. »
- ❌ À éviter : « Améliore l'application. » → le robot ne peut pas vérifier « mieux » : décrivez un résultat observable.
- ❌ À éviter : « Corrige aussi Fidia Horizon au passage. » → un projet ne touche jamais un autre dossier.

#### 🧠 Fidia Brain — Console & Autopilote (Brain lui-même)
L'espace `🧠 fidia-brain` sert à faire évoluer cette console. **L'Atelier y est en lecture seule** : on discute, on cadre. Seul le **Robot Ouvrier** modifie Brain, après tests réussis, puis la console redémarre toute seule 3 secondes plus tard (jamais entre 23:25 et 01:20).
**Comment demander (exemples de prompts à copier)**
- ✅ À faire : « Ajoute un bouton 📋 Copier sous chaque réponse du Chat Généraliste. Ne casse pas l'envoi des messages. Ajoute un test. »
- ✅ À faire : « Dans l'Atelier : quelles questions trancher avant d'ajouter un mode sombre automatique ? Ne modifie rien. »
- ❌ À éviter : « Change la file des missions du robot. » → la file (`var/`) et le registre `projects.yaml` restent verrouillés.
- ❌ À éviter : un match entre IA sur Brain → refusé : une mission simple suffit, vérifiée par les tests.

#### 🔒 Fidia Horizon (Lecture seule — Vitrine protégée)
Pour comprendre la plateforme Horizon : comment un indicateur est calculé, où se trouve une règle. **Zéro modification possible** (disque verrouillé).
**Comment demander (exemples de prompts à copier)**
- ✅ À faire : « Explique-moi en clair comment est calculé le Radar QVM, avec un exemple chiffré. »
- ✅ À faire : « Où sont décrites les règles de l'onglet Portefeuille CLT Live ? Cite les fichiers. »
- ❌ À éviter : « Ajoute une colonne au Radar. » → refusé ici : c'est la Console Horizon historique qui agit sur Horizon.

#### 🛠️ Console Horizon (historique)
L'ancienne console, inchangée : radar du serveur, fichiers joints, recherche documentaire, plan à 3 voix, et une IA **qui peut agir sur Fidia Horizon**. À réserver aux interventions voulues sur Horizon.
**Comment demander (exemples de prompts à copier)**
- ✅ À faire : « Contrôle le dernier passage nocturne d'Horizon et résume les anomalies éventuelles. »
- ✅ À faire : « Plan à 3 voix : comment ajouter un filtre secteur à l'onglet Radar QVM ? Ne modifie rien avant mon accord. »
- ❌ À éviter : « Lance une grosse mise à jour à 23 h 30. » → créneau réservé 23:25–01:20 : aucune opération lourde.
- ❌ À éviter : une question générale (« Qu'est-ce qu'une SCPI ? ») → le Chat Généraliste est fait pour ça.

### ✨ Formuler, parler, estimer, vérifier

#### ✨ M'aider à formuler
Vous écrivez (ou dictez) une idée en vrac ; l'IA (Gemini) la transforme en demande claire. **Rien n'est envoyé ni modifié** tant que vous n'avez pas cliqué **✅ Utiliser ce prompt**. **🎙️ Ajuster à la voix** corrige la proposition en une phrase.
- Dans le **💬 Chat Généraliste** : une question claire et structurée.
- Dans l'**🧪 Atelier** : un objectif et des questions de cadrage.
- Dans le **🤖 Robot Ouvrier** : une mission bornée et testable (*Ce qu'il faut faire / Ce qu'il ne faut pas casser / Tests*) et sa durée estimée.
**Comment demander (exemples de prompts à copier)**
- ✅ À faire : « euh faudrait un truc pour que le client voie ses rendez-vous de la semaine, genre une liste simple »
- ✅ À faire : « minuteur deux minutes rouge à la fin pas toucher au score »
- ❌ À éviter : cliquer « ✅ Utiliser » sans relire → vérifiez surtout la rubrique *Ce qu'il ne faut pas casser*.

#### 🎙️ La voix
- **🎙️ Parler** : vous dictez, le texte s'écrit dans la zone de saisie ; arrêt automatique après un court silence.
- **🎧 Discussion vocale** : vous parlez, l'IA répond **à voix haute** (sans lire les symboles, emojis ni le code), puis vous écoute de nouveau.
- **⏹️ Interrompre** : coupe immédiatement la lecture et l'écoute.
> Ex. : « Explique-moi en deux minutes la différence entre SCPI et OPCI. » → réponse lue, puis « Et pour un client de 60 ans ? ».
- Navigateurs conseillés : Chrome, Edge ou Safari (autoriser le micro la première fois).

#### ⏱️ Durée estimée & ⏳ Tâche longue
Chaque mission reçoit une durée : `5-10 min`, `10-15 min`, `30 min`, `1h` ou `+1h`, avec sa raison (périmètre, tests, redémarrage). **⏱️ Estimer la durée** est immédiat ; **🧠 Faire estimer par Claude** donne un second avis.
- **⏳ Tâche longue (ne pas couper trop tôt)** : le robot dispose d'un délai étendu (30 min → 1 h, 1h → 2 h, +1h → 4 h). Il s'arrête **toujours** avant 23:25 et reprend après 01:20.
> Ex. : « Refaire l'écran de débriefing et ses tests » → *1h* → cochez ⏳ Tâche longue.

#### 🩺 Diagnostic
Le bouton **🩺 Diagnostic** (barre du haut) fait le tour du serveur, des projets et des IA, **sans rien modifier**, puis affiche 🟢 *Tout est sain*, 🟠 *Points d'attention* ou 🔴 *Action requise*.
- **🔄 Relancer** refait le tour ; **📋 Copier le rapport** le copie pour le transmettre.
- **🛠️ Créer une mission de correction** prépare la mission du robot sur un projet modifiable.
> Ex. : « 🟠 Tests en échec [oral-trainer] » → 🛠️ → mission « Réparer les tests en échec » créée.

### 📦 Importer une archive .zip

#### 📦 Importer une archive (dans l'Atelier d'un projet)
Vous avez une version d'un projet dans un fichier `.zip` (envoyée par un collègue, produite ailleurs) ? Le bouton **📦 Importer une archive** la contrôle, la décompresse **à part** (jamais dans le projet, **aucun fichier n'est exécuté**), puis compare chaque fichier au projet : *identique*, *modifié*, *nouveau* ou *absent*. Une IA sans outils donne ensuite son avis.
- **Contrôles automatiques** : chemins piégés (`..`, chemins absolus), liens symboliques et « zip bomb » refusés ; 50 Mo compressé, 200 Mo décompressé, 5 000 fichiers au plus.
- **Inventaire** : arborescence, tailles, empreintes, types reconnus (ex. *HTML autonome*, *tests présents*).
- **📋 Créer une mission** : le comparatif devient une mission du Robot Ouvrier, qui intègre ce qui est utile et le vérifie par les tests.
- **🚀 Nouveau projet depuis l'archive** : un projet isolé est créé avec le contenu de l'archive (enregistrement « import initial »).
> Ex. : vous importez « oral-trainer-v2.zip » → 3 modifiés, 2 nouveaux, 1 absent → « 📋 Créer une mission » pour intégrer la v2.

### 🧪 Essai de modèle (bac à sable isolé)

#### 🧪 Essai de modèle (dans l'Atelier d'un projet)
Vous voulez voir ce qu'un modèle d'IA précis ferait d'une idée, **sans aucun risque pour le projet** ? Le bloc **🧪 Essai de modèle** crée une **copie locale** du projet dans `/srv/sandboxes/`, sur une branche dédiée `essai/<modèle>/<sujet>`, y fait travailler le moteur et le modèle choisis, lance les tests avant et après, puis rend un **rapport** et un fichier **.patch**.
- **Isolement** : copie complète (pas un lien vers le projet) ; le projet d'origine, sa branche principale et son historique ne sont **jamais modifiés**.
- **Garde-fous** : le dossier `data/` reste en lecture seule (toute modification annule l'essai) ; aucun service n'est redémarré ; aucun port fixe n'est ouvert ; un seul essai à la fois ; refusé sur Fidia Horizon et pendant 23:25–01:20.
- **Restitution** : tests avant / après, fichiers nouveaux ou modifiés (+lignes / −lignes), boutons 📄 Voir le rapport, 🩹 Voir le .patch, ⬇️ Télécharger le .patch, 🧹 Supprimer la copie (le rapport et le .patch restent).
- **Rien n'est appliqué automatiquement** : vous relisez le .patch, puis vous l'appliquez vous-même si vous le jugez bon.
> Ex. : moteur *codex*, modèle « gpt-6.3 », sujet « export-pdf », consigne « Ajouter l'export PDF du débriefing » → branche `essai/gpt-6.3/export-pdf`, 2 fichiers nouveaux, tests ✅ avant et après → 🩹 .patch prêt à relire.

### 📚 Le petit lexique

#### 📋 Mission
Une consigne claire que le Robot Ouvrier réalise seul, puis vérifie par des tests.
> Ex. : « Ajouter un écran de score à la fin de l'entraînement. »

#### ⛽ Jauge de carburant
Le quota d'utilisation de chaque IA. Quand une jauge est vide, le robot attend l'heure de reprise ou passe à une autre IA.
> Ex. : « Claude : vide, reprise à 15:00 » → Codex prend le relais.

#### 🏁 Match entre IA
Deux ou trois IA réalisent la même mission en parallèle ; vous comparez et choisissez le gagnant.
> Ex. : Claude et Codex écrivent chacun le minuteur ; vous gardez la version la plus claire.

#### 📒 Carnet de bord (STATE.md)
Le fichier qui dit où en est un projet : ce qui est fait, la prochaine étape exacte, les idées pour plus tard.
> Ex. : « Prochaine étape : tester le quiz avec 3 personnes. »

#### 📄 Apport
Un document ou une idée ajouté à un projet après analyse, rangé dans `docs/apports/`.
> Ex. : « Grille de débriefing » → *Complémentaire* → intégrée et transformée en mission.

#### ⏳ Tâche longue
Une mission à laquelle le robot laisse plus de temps avant de l'interrompre, selon sa durée estimée.
> Ex. : mission estimée *+1h* → jusqu'à 4 h de travail, arrêt automatique avant 23:25.

#### 📦 Archive importée
Un fichier `.zip` contrôlé puis rangé à part (`var/imports/`), jamais exécuté, en attendant votre décision : mission ou nouveau projet.
> Ex. : « site-vitrine.zip » → *HTML autonome* → 🚀 Nouveau projet depuis l'archive.
#### 🩹 Fichier .patch
Le résumé exact des changements d'un essai, ligne par ligne, prêt à être relu puis appliqué à la main sur le projet.
> Ex. : `essai.patch` d'un essai *gpt-6.3* → `+++ b/export.py` (nouveau fichier) ; « git apply --check » confirme qu'il s'applique.
<!-- guide-integre:fin -->

---

## 1. Créer un nouveau projet (une seule commande)

```bash
./brain create-project mon-projet --titre "Mon projet" --objectif "Ce que je veux obtenir, en une phrase."
```

- `mon-projet` est l'identifiant : **minuscules, chiffres et tirets**, sans espace ni accent
  (ex. `veille-immo`, `site-cabinet`).
- Cette commande crée automatiquement :
  - le dossier isolé `/srv/projects/mon-projet/` ;
  - un dépôt Git, avec une branche de travail `brain/mon-projet` ;
  - `PROJECT.md` (objectif et règles), `STATE.md` (avancement), `AGENTS.md` (consignes pour les IA) ;
  - l'inscription du projet dans le registre `projects.yaml` ;
  - une première tâche dans la file (rédiger le plan de travail).

Pour donner directement vos propres premières tâches :

```bash
./brain create-project site-cabinet --titre "Site du cabinet" \
  --tache "Créer une page d'accueil HTML simple avec le nom du cabinet" \
  --tache "Ajouter une page Contact"
```

👉 Conseil : ouvrez ensuite `/srv/projects/mon-projet/PROJECT.md` et précisez l'objectif.
Plus il est clair, meilleur est le travail.

## 2. Ajouter des tâches

```bash
./brain add-task mon-projet "Titre court de la tâche" --description "Consigne détaillée, en français."
```

Les tâches sont traitées dans l'ordre d'arrivée. Pour en faire passer une en premier : `--priorite 10`.

## 3. Lancer le runner autonome

```bash
./brain start
```

- Il tourne **en arrière-plan** : vous pouvez fermer le terminal, il continue.
- Il traite les tâches de **tous** les projets, une par une (un seul worker à la fois, pour la mémoire du serveur).
- Pour un seul projet : `./brain start --projet mon-projet`

Ce qu'il fait à chaque tâche :
1. il lance une IA **neuve** (Claude, puis Codex, puis Gemini en secours), qui lit `PROJECT.md` et `STATE.md` ;
2. il vérifie qu'**aucun fichier n'a été modifié hors du projet** ;
3. il lance la **vérification** du projet (les tests) ;
4. si tout est vert, il **enregistre** le travail dans Git ; sinon, il réessaie (3 fois au plus) en montrant l'erreur à l'IA.

Il se met **en pause tout seul** :
- quand un quota d'IA est atteint : il passe au moteur de secours, ou attend l'heure de reprise, puis repart ;
- pendant le **créneau sacré 23h25 → 01h20** (heure de Paris), pour ne pas gêner Fidia Horizon.

## 4. Suivre l'avancement

```bash
./brain status
```

Affiche : runner actif ou arrêté, tâche en cours, pauses de quota, compteurs par projet, alertes.

```bash
./brain tasks mon-projet --details     # liste des tâches et motif du dernier échec
./brain logs                           # journal du runner (40 dernières lignes)
./brain logs --suivre                  # journal en direct (Ctrl+C pour quitter, le runner continue)
./brain projects                       # tous les projets + zones protégées
```

Le détail de chaque essai (ce que l'IA a répondu, résultat des tests) est dans
`/srv/fidia-brain/var/logs/<projet>/`. L'avancement rédigé par l'IA est dans `/srv/projects/<projet>/STATE.md`.

## 5. Arrêter proprement

```bash
./brain stop
```

Le runner **termine la tâche en cours**, puis s'arrête. Pour couper tout de suite
(la tâche en cours est remise en file, sans pénalité) :

```bash
./brain stop --maintenant
```

Pour relancer plus tard : `./brain start` (il reprend là où il s'était arrêté).

---

## 6. Si une tâche est « BLOQUÉE »

Une tâche est bloquée après 3 échecs, ou si le garde-fou s'est déclenché.

```bash
./brain tasks mon-projet --details     # lire le motif
./brain retry 12                       # la relancer (12 = numéro de la tâche) après avoir précisé la consigne
./brain cancel 12                      # ou l'abandonner
```

## 7. Le garde-fou (ce qui vous protège)

- L'IA travaille dans une **enveloppe système** : tout le disque est en lecture seule pour elle,
  sauf le dossier de son projet. Une écriture dans `/srv/fidia-horizon` est **refusée par Linux lui-même**.
- Le dossier `.git` du projet est aussi verrouillé : seul le runner enregistre, après vérification.
- Après chaque tâche, Brain contrôle que tous les fichiers modifiés sont dans le périmètre autorisé
  (`allowed_paths`). Sinon : tâche bloquée, **aucun enregistrement**, runner arrêté,
  alerte dans `/srv/fidia-brain/var/ALERTES.md` (visible aussi dans `./brain status`).
- Zones protégées (jamais modifiées) : Fidia Horizon, Fidia Brain et les autres projets de `/srv`
  (liste complète : `./brain projects`).
- Mémoire de l'IA plafonnée à 2,5 Go (4 Go au total en compétition) ; un seul worker à la fois.

## 8. Récupérer le travail d'un projet

Le travail validé est sur la branche `brain/<projet>` du dépôt `/srv/projects/<projet>`.
Pour voir l'historique :

```bash
git -C /srv/projects/mon-projet log --oneline
```

## 9. Démarrage automatique après un redémarrage du serveur (optionnel)

`./brain start` ne survit pas à un redémarrage du serveur. Pour qu'il reparte tout seul, un
modèle de service est fourni (`ops/fidia-brain-runner.service`). Son installation écrit dans
`/etc` : à faire seulement si vous le décidez.

```bash
cp /srv/fidia-brain/ops/fidia-brain-runner.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now fidia-brain-runner
```

Avec ce service installé, `./brain stop` reste la façon propre d'arrêter
(utilisez ensuite `systemctl disable fidia-brain-runner` pour qu'il ne reparte pas au redémarrage).

## 10. Les 3 moteurs d'IA

Brain sait utiliser **Claude Code**, **Codex** (modèle `gpt-6.3-astra`) et **Gemini CLI** (modèle `gemini-4-neon-high`).
Pour vérifier en un coup d'œil qu'ils sont installés, leur version et s'ils sont en pause de quota :

```bash
./brain check-engines           # sans aucun appel payant
./brain check-engines --ping    # + un vrai mini-appel à chacun (consomme un tout petit peu de quota)
```

🟢 prêt · 🟠 en pause de quota (heure de reprise affichée) · 🔴 non installé.

## 11. Passage de relais entre moteurs

À la fin de chaque tâche, `STATE.md` du projet reçoit **deux** comptes rendus :
- celui de l'IA (« ### Relais — tâche #N ») : ce qui est fait, fichiers, tests, points d'attention, prochaine étape ;
- celui de Brain lui-même (section « Relais inter-moteurs ») : moteur, durée, fichiers réellement touchés, résultat des tests.
  Si l'IA a oublié son compte rendu, Brain le signale dans le sien.

Si un moteur est coupé par un quota **au milieu** d'une tâche, le moteur suivant reçoit la liste du travail
déjà commencé et le reprend au lieu de tout refaire.

## 12. Mode compétition : faire travailler 2 IA sur la même tâche

```bash
./brain add-task mon-projet "Titre" --description "…"        # note le numéro affiché, ex. 7
./brain compete mon-projet 7                                  # les 2 premiers moteurs disponibles
./brain compete mon-projet 7 --moteurs claude,codex --arbitre gemini
./brain compete mon-projet 7 --trois                          # les 3 moteurs en parallèle
```

- Chaque IA travaille dans **sa propre copie** du projet (`/srv/projects/.brain-worktrees/…`) : elles ne se gênent pas,
  et le projet lui-même n'est pas touché tant que vous n'avez rien validé.
- Chaque copie passe le garde-fou et les tests. Les candidats valides sont départagés par le **3e moteur**
  (qui ne voit pas qui a écrit quoi) ou, à défaut, par une **grille objective** : tests verts, puis modification la plus
  courte, puis le plus rapide (`--arbitre grille` pour l'imposer).
- La mémoire est partagée : 4 Go au total pour les candidats (réglage `compete_memory_total` dans `projects.yaml`).
- Impossible pendant que `./brain start` tourne (un seul worker à la fois) ni pendant le créneau sacré.

Brain affiche un tableau comparatif et la commande à copier pour **valider le gagnant** :

```bash
./brain compete-accept mon-projet 7 codex     # fusionne, relance les tests, supprime les copies
./brain compete-abandon mon-projet 7          # ou tout abandonner (la tâche revient dans la file)
```

Une tâche en compétition apparaît « À VALIDER » dans `./brain tasks` tant que vous n'avez pas choisi.

## 13. Le conseiller : quel moteur pour quelle tâche ?

```bash
./brain advise --projet mon-projet --tache "Corriger le bug d'import du fichier CSV"
```

Brain classe la tâche (tests, interface, données/scripts, bug, refonte, documentation, général) et compare
les moteurs sur **votre** historique réel : réussite dès le 1er essai, durée, incidents de quota, duels gagnés.
Un moteur en pause de quota est écarté. Quand l'historique est encore mince ou que deux moteurs sont au coude à coude,
il conseille un **duel** (mode compétition). L'historique est dans `/srv/fidia-brain/var/metrics.json`.

## 14. La console web : un espace par projet

Ouvrez `https://fidia.cloud/brain/`. La barre **« Espace de travail »** est toujours visible :

| Espace | À quoi il sert | Exemple |
|---|---|---|
| **💬 Chat Généraliste (Réflexion libre)** | discuter de n'importe quel sujet (idées, patrimoine, questions générales). Aucun fichier n'est lu ni modifié. Gemini est proposé par défaut ; Claude ou Codex au choix. | « Quels critères pour choisir une SCPI ? » |
| **📁 un projet** (`oral-trainer`…) | travailler sur ce projet seulement : l'IA connaît sa fiche, son carnet de bord et son référentiel, et n'écrit que dans son dossier. | « Ajoute un minuteur de 2 minutes » |
| **🔒 Fidia Horizon (Lecture seule — Vitrine protégée)** | poser des questions sur Horizon. Zéro modification possible (disque verrouillé). | « Explique le calcul du Radar QVM » |
| **🛠️ Console Horizon (historique)** | l'ancienne console, inchangée : radar, fichiers joints, recherche documentaire (RAG), plan à 3 voix, IA capable d'agir sur Horizon. Vos anciens échanges y sont. | « Contrôle le passage nocturne » |

Chaque espace a **ses propres fils de discussion** : rien n'est mélangé. « Nouveau fil » n'efface rien ; le menu
« Fil de cet espace » rouvre un ancien fil.

Chaque espace a deux vues :

1. **🧪 Atelier (Tester, documenter & cadrer)** — le banc d'essai : on discute, on vérifie qu'une idée tient debout,
   on dépose des notes. Rien n'est lancé automatiquement.
   - dans le Chat Généraliste : **« 🚀 Transformer en nouveau projet »** crée un projet isolé et y range la conversation
     comme note d'origine ;
   - dans un projet : **« 📋 Envoyer en mission au Robot Ouvrier »** transforme la dernière demande (et le cadrage
     obtenu) en mission.
2. **🤖 Robot Ouvrier (Exécution automatique)** — il réalise seul, une par une, les missions validées, et ne les
   déclare finies que si les tests du projet passent. On y trouve : Lancer / Arrêter, la **⛽ jauge de carburant**
   (quotas des 3 IA), les **📋 missions** (ajout avec « 🧭 Demander conseil au Conseiller », relance, annulation),
   les **🏁 matchs entre IA** (deux IA font la même mission, vous choisissez le gagnant) et le **📒 carnet de bord** (STATE.md).

Dans l'en-tête d'un projet, **🌐 Ouvrir l'application** ouvre son interface dans un nouvel onglet (adresse `app_url` de
`projects.yaml`, ex. `https://fidia.cloud/oral/` pour `oral-trainer`). Sans adresse, le bouton discret
**🔗 Définir l'URL de l'interface** permet de la saisir (`https://…` uniquement ; une copie du registre est gardée dans
`var/`). En ligne de commande : `./brain create-project mon-projet --app-url https://fidia.cloud/mon-projet/`.

Le bouton **📖 Guide d'utilisation** (barre du haut) ouvre la section 0 de ce guide en cartes ; Échap ou un clic à
côté la referme.

Le tiroir **⚙️ Réglages & Système** (fermé par défaut) regroupe ce qui est technique : versions des IA, statistiques,
radar du serveur.

Garde-fous : un chat projet est refusé pendant que le robot travaille sur ce même projet, et toute IA se repose
pendant le créneau 23:25–01:20 (sauf la Console Horizon historique, inchangée) ; un match exige que le robot soit à l'arrêt.

## 15. Ajouter un document ou une idée à un projet

Dans l'Atelier, ouvrez **« 📄 Ajouter un document ou une idée au projet »**, collez un texte ou choisissez un fichier
(`.md`, `.txt`, `.csv`, `.json`, 1 Mio au plus), puis **« 🔍 Analyser (aucune modification) »**.

L'IA compare votre apport à la fiche du projet, à son carnet de bord, à son référentiel et aux apports déjà enregistrés,
**sans rien modifier**, et répond en 3 points :

1. **Verdict** : *Nouveau & utile*, *Complémentaire* ou *Déjà couvert (redondant)* ;
2. **Ce qui existe déjà** : les fichiers et sections qui traitent déjà le sujet, avec une courte citation ;
3. **Suite proposée** : le plan d'intégration, ou 2 à 3 angles différents si le sujet est déjà couvert.

Exemple : vous collez « idées de quiz pour l'oral » → *Complémentaire* ; « PROJECT.md § Objectif » est cité ; plan :
« ajouter une section Quiz et un écran de score ».

**« ✅ Intégrer dans le projet »** range alors le document dans `docs/apports/` du projet, ajoute une ligne au carnet
de bord, crée la mission correspondante pour le Robot Ouvrier et enregistre le tout dans le Git du projet.
Un document identique à un apport déjà enregistré est reconnu tout de suite comme « Déjà couvert ».
Impossible sur Fidia Horizon (analyse seule) ; refusé si le robot travaille sur ce projet.

## 16. Veille des modèles d'IA

Chaque IA fonctionne avec un « modèle » (son cerveau), qui évolue. Brain vérifie **chaque lundi à 10:00**
(rattrapage plus tard si le serveur était arrêté ; jamais entre 23:25 et 01:20) :
- le modèle réellement utilisé par chaque IA (Claude suit seul son dernier modèle ; Codex et Gemini ont un réglage) ;
- s'il existe une version plus récente **de la même famille**, ou le remplaçant officiel d'un modèle annoncé comme retiré.

Résultat dans **⚙️ Réglages & Système** (et dans la jauge de carburant), avec le bouton
**« 🔄 Vérifier / Mettre à jour les modèles »**. Si un nouveau modèle est conseillé, le bouton
**« ⬆️ Appliquer en sécurité »** le teste d'abord ; seulement s'il répond, il est inscrit dans `projects.yaml`
(copie de sauvegarde gardée), puis testé à nouveau — en cas de souci, retour automatique à l'ancien modèle.

En ligne de commande : `./brain check-models` (avec mini-tests réels) ou `./brain check-models --sans-test` ;
appliquer : `./brain check-models --appliquer codex=<modèle>`. Rapport : `var/models_status.json`.

## 17. Estimation de durée & mode « ⏳ Tâche longue »

Toute mission reçoit une **durée estimée** parmi 5 tranches : `5-10 min`, `10-15 min`, `30 min`, `1h`, `+1h`,
avec une phrase de justification (périmètre, tests à écrire, redémarrage éventuel).

- **Dans la console** (🤖 Robot Ouvrier → 📋 Missions du projet) : liste « Durée estimée » (*Automatique* par
  défaut), bouton **⏱️ Estimer la durée** (immédiat, par règles), bouton **🧠 Faire estimer par Claude** (avis
  d'une IA sans outils ni fichiers ; repli sur l'estimation rapide si elle ne répond pas), case
  **⏳ Tâche longue (ne pas couper trop tôt)**, bouton **✏️ Modifier** sur une mission en attente ou bloquée.
- **En ligne de commande** :

```bash
./brain add-task oral-trainer "Refaire l'écran de débriefing" --duree 1h --tache-longue
```

Délai maximal du robot pour une mission :

| Mode | Délai du moteur | Délai des tests |
|---|---|---|
| normal | réglage du projet (`task_timeout_s`, 1 h par défaut) | `verify_timeout_s` (30 min) |
| ⏳ Tâche longue `30 min` | 1 h | au moins 30 min |
| ⏳ Tâche longue `1h` | 2 h | au moins 30 min |
| ⏳ Tâche longue `+1h` | 4 h | au moins 30 min |

Le délai n'est jamais plus court qu'en mode normal, et il est **toujours** raccourci pour s'arrêter une minute avant
23:25 : la mission reprend après 01:20, sans pénalité. Cocher « Tâche longue » sur une mission estimée
`5-10 min` la passe à `30 min`.

## 18. L'espace « 🧠 fidia-brain » : faire évoluer Brain lui-même

`fidia-brain` est déclaré dans `projects.yaml` (dossier `/srv/fidia-brain`, branche `master`,
application `https://fidia.cloud/brain/`, réglage `self_project: true`). Garde-fous propres à cet espace :

1. **Atelier en lecture seule** : on y discute et on cadre ; aucun fichier ne peut être écrit (disque verrouillé).
   Pas d'apport intégré, pas de match entre IA.
2. **Robot Ouvrier encadré** : il ne peut changer que `app.py`, `index.html`, `autopilot/`, `static/`, `tests/`,
   `voice_service.py`, `user_profiles.py`, `users.yaml`, `GUIDE_UTILISATION.md`, `STATE.md`, `PROJECT.md`.
   `.git`, `var/` (la file des missions), `projects.yaml`, `ops/`, `history/` sont verrouillés dans l'enveloppe.
   Tout autre fichier modifié bloque la mission, sans enregistrement.
3. **Dossier propre exigé** : s'il reste des modifications non enregistrées dans Brain, la mission est bloquée
   (pour ne jamais mêler un travail en cours au commit du robot).
4. **Redémarrage détaché** : après une mission validée qui touche `app.py`, `index.html` ou `autopilot/`, le robot
   lance `nohup sh -c 'sleep 3 && systemctl restart fidia-brain' >/dev/null 2>&1 &`. La console redémarre 3 s
   plus tard ; le robot, qui tourne dans sa propre unité, n'est pas coupé. Pendant le créneau 23:25–01:20, le
   redémarrage est reporté après 01:20.

Exemple de mission :

> Ajoute un bouton « 📋 Copier » sous chaque réponse du Chat Généraliste.
> Ce qu'il ne faut pas casser : l'envoi des messages et la discussion vocale.
> Tests : un test qui vérifie la présence du bouton dans index.html ; relancer toute la suite.

## 19. 🩺 Diagnostic Serveur & Projets

Bouton **🩺 Diagnostic** de la barre du haut (ou `GET /brain/api/diagnostic`, `?tests=0` pour aller plus vite).
**Lecture seule stricte** : rien n'est écrit sur le disque ; les tests d'un projet tournent dans l'enveloppe
système avec tout le disque verrouillé et 45 secondes au plus (résultat gardé 5 minutes en mémoire).

| Volet | Ce qui est relevé |
|---|---|
| Serveur | durée de fonctionnement, charge du processeur, mémoire, disque `/`, services `fidia-brain`, `caddy`, `postgresql`, port `8765` (alerte 🔴 s'il écoute sur `0.0.0.0` au lieu de `127.0.0.1`) |
| Projets | chemin, branche, dernier enregistrement, fichiers non enregistrés, `PROJECT.md` / `STATE.md`, missions, tests (non lancés pour Horizon ni pour Brain lui-même) |
| Moteurs & sécurité | les 3 IA (`claude`, `codex`, `gemini`), modèles actifs (`var/models_status.json`), quotas, Robot Ouvrier, créneau protégé |

Indicateur global : 🟢 *Tout est sain* · 🟠 *Points d'attention* · 🔴 *Action requise* (service arrêté, port exposé,
disque ≥ 90 %, mémoire ≥ 95 %, aucune IA, alerte de sécurité récente). Boutons : **🔄 Relancer**,
**📋 Copier le rapport**, **🛠️ Créer une mission de correction** (projets modifiables seulement ; la mission
reste modifiable avant le lancement du robot).

## 20. ✨ Assistant de formulation & 🎙️ voix

**✨ M'aider à formuler** (Chat Généraliste, Atelier, ajout de mission) : si la zone est vide, le micro s'ouvre ;
sinon le texte écrit est repris. Gemini (sans outils, sans fichier, dans le dossier vide du Chat Généraliste)
renvoie une proposition ; seul un extrait de `PROJECT.md` de l'espace courant lui est fourni.

| Mode | Résultat |
|---|---|
| Chat Généraliste | une question claire et structurée |
| Atelier | objectif + 3 à 5 questions de cadrage |
| Mission | titre, *Ce qu'il faut faire*, *Ce qu'il ne faut pas casser*, *Tests*, durée estimée |

Deux boutons : **✅ Utiliser ce prompt** (remplit la zone ou le formulaire ; rien n'est envoyé) et
**🎙️ Ajuster à la voix** (« plutôt pour l'équipe », « sans toucher au score »…).

Modèles de prompts (idée brute → ce que l'assistant en fait) :

- « faut un export pdf du débriefing » → mission : *Ajouter un export PDF du débriefing* ; ne pas casser le calcul
  de la note ; tests : un test d'export ; durée `30 min`.
- « je veux comprendre les frais d'un contrat d'assurance vie » → question : *Explique les 4 types de frais d'un
  contrat d'assurance vie, avec un exemple chiffré sur 100 000 €.*

**Voix** : 🎙️ *Parler* (dictée), 🎧 *Discussion vocale* (écoute → silence détecté → envoi → réponse lue → nouvelle
écoute), ⏹️ *Interrompre*. La voix est celle de l'appareil : aucun son n'est envoyé à un service extérieur.
Le serveur ne fait que nettoyer le texte à lire (`POST /api/voice/speak`).

**Module réutilisable** (Oral Trainer et autres applications) : `voice_service.py` (côté serveur, bibliothèque
standard) + `static/voice-widget.js` (côté navigateur, sans dépendance, chargé par un lien **relatif**
`static/voice-widget.js`) + `user_profiles.py` / `users.yaml`.

**Profils** : Clément (« Clément », « Clem », profil par défaut) utilise automatiquement les moteurs et les clés du
serveur, sans rien saisir ; le modèle reste au choix. Pour ajouter quelqu'un, copier le modèle commenté de
`users.yaml` : nom, alias, moteur et modèle par défaut, et si besoin `api_key_env`, le **nom** d'une variable
d'environnement du serveur qui porte sa clé dédiée (jamais la clé elle-même dans un fichier).

**Liens relatifs** : la page appelle `api/…` et `static/…` relativement à son adresse ; elle fonctionne donc en
accès direct (`http://127.0.0.1:9144/`) comme derrière un préfixe (`https://fidia.cloud/brain/`). L'adresse
`/brain` sans barre finale est redirigée vers `/brain/`.

## 21. 📦 Importer une archive .zip

**Depuis la console** : espace d'un projet → onglet 🧪 Atelier → **« 📦 Importer une archive (.zip) »** →
**📦 Importer une archive**, puis choisir le fichier. **En ligne de commande** :

```bash
./brain import-zip oral-trainer ~/oral-trainer-v2.zip            # contrôle, inventaire, comparaison, avis de l'IA
./brain import-zip oral-trainer ~/v2.zip --sans-ia --mission     # avis automatique seul + mission créée
./brain import-zip oral-trainer ~/site.zip --nouveau-projet site-vitrine
```

**Ce que fait Brain, dans l'ordre :**

1. **Contrôle sans rien écrire** (lecture du sommaire de l'archive). Refus immédiat de : tout chemin absolu
   (`/etc/…`, `C:/…`) ou contenant `..` ; tout lien symbolique ou fichier spécial ; une entrée chiffrée ou en double ;
   plus de **50 Mo** compressés, **200 Mo** décompressés ou **5 000 fichiers** ; un taux de compression anormal
   (au-delà de 100:1 sur un fichier de plus de 1 Mo, ou 50:1 sur l'ensemble au-delà de 10 Mo : signature d'une
   « zip bomb »). Les dossiers `.git`, `__pycache__`, `node_modules`, `__MACOSX` sont ignorés.
2. **Décompression à part**, dans `var/imports/<projet>/<date>-<nom>/contenu/` (hors de tout dépôt Git) : les octets
   sont comptés pendant l'écriture (une taille annoncée mensongère arrête tout), les fichiers sont créés **sans droit
   d'exécution**, et **aucun fichier n'est jamais lancé**. En cas de refus, rien ne reste sur le disque.
3. **Inventaire** (`inventaire.json` à côté du contenu) : arborescence, taille et empreinte SHA-256 de chaque fichier,
   types détectés (*HTML autonome* = page sans fichier local lié, *tests présents*, *projet Python*, *scripts — jamais
   lancés*…). Un dossier racine unique (ex. `oral-trainer-main/`) est retiré pour comparer.
4. **Comparaison** fichier par fichier avec le projet : *identique* (même empreinte), *modifié* (avec lignes
   ajoutées / retirées), *nouveau* (seulement dans l'archive), *absent* (seulement dans le projet).
5. **Avis d'une IA sans outils** (le moteur choisi dans l'Atelier) : résumé, recommandation, points à vérifier. Le
   contenu de l'archive lui est présenté comme des données, jamais comme des consignes. Si l'IA est indisponible ou
   occupée, Brain donne l'avis de son pré-contrôle automatique.

**Deux actions :**

- **📋 Créer une mission** : consigne pour le Robot Ouvrier (fichiers modifiés et nouveaux, avis, risques, chemin du
  contenu à copier ; ne rien supprimer sans raison ; tests verts) avec sa durée estimée. Rien n'est lancé tout de suite.
- **🚀 Nouveau projet depuis l'archive** : un projet isolé est créé dans `/srv/projects/<id>` (gabarit Fidia Brain,
  `git init`), le contenu y est copié puis enregistré par un commit **« import initial »**. Si l'archive contient
  déjà un `PROJECT.md` ou un `STATE.md`, ses versions sont gardées dans `docs/import/originaux/` ; l'inventaire
  complet est rangé dans `docs/import/INVENTAIRE.md`. Une première mission « Reprise du projet importé » est créée.

Impossible sur Fidia Horizon (vitrine protégée) ; refusé pendant le créneau 23:25–01:20. Dans le Chat Généraliste,
l'import est possible (tous les fichiers sont alors « nouveaux ») mais seule l'action 🚀 est proposée.

> Ex. : « oral-trainer-v2.zip » → 12 identiques, 3 modifiés (`web/app.js` +40 / −12 lignes), 2 nouveaux, 1 absent →
> avis « intégrer app.js et le nouvel écran, garder l'ancien fichier de score » → 📋 mission #14 (30 min).

## 22. 🧪 Essai de modèle : bac à sable isolé sur copie locale Git

**Depuis la console** : espace d'un projet → onglet 🧪 Atelier → **« 🧪 Essai de modèle (bac à sable isolé) »** →
choisir le moteur, éventuellement le modèle (champ actif seulement si le moteur permet de le choisir, ex. codex),
un sujet court et la consigne → **🧪 Lancer l'essai (copie isolée)**. La liste se met à jour toute seule.
**En ligne de commande** :

```bash
./brain essai oral-trainer "Ajouter l'export PDF du débriefing" --moteur codex --modele gpt-6.3 --sujet export-pdf
./brain essais oral-trainer                       # liste des essais (statut, branche, copie présente ou non)
./brain essai-nettoyer oral-trainer <nom>         # supprime la copie (rapport et .patch conservés)
```

Déroulé :

1. **Copie locale** : `git clone --local --no-hardlinks <projet> /srv/sandboxes/<projet>-<modèle>-<AAAAMMJJ-HHMMSS>`,
   à partir de la branche du projet (sinon sa branche courante). Pas de `git worktree` : le `.git` d'origine n'est
   jamais écrit. `--no-hardlinks` copie les objets au lieu de les partager ; le lien « origin » est ensuite retiré
   (aucun `git push` possible vers le projet). Seul le **dernier commit** est copié : les fichiers non enregistrés du
   projet n'y sont pas (le rapport le signale).
2. **Branche dédiée** `essai/<modèle>/<sujet>` (ex. `essai/gpt-6.3/export-pdf`).
3. **Tests de référence** dans la copie (commande `verify_cmd` du projet), puis la copie revient à l'état de départ.
4. **Le modèle travaille** dans l'enveloppe habituelle (`systemd-run`, disque en lecture seule) : seule la copie est
   inscriptible ; `data/`, le `.git` de la copie et le projet d'origine sont verrouillés ; pas d'accès au gestionnaire
   de services (`systemctl` échoue : aucun service redémarré) ; `SocketBindDeny=any` refuse les ports fixes là où
   systemd sait l'appliquer (sur ce serveur, systemd 255 l'accepte sans l'appliquer — vérifié le 13/12/2026 — le
   garde-fou effectif est donc l'arrêt de tous les processus de l'enveloppe à la fin de l'essai, plus la consigne) ;
   variables `PORT=0`, `HOST=127.0.0.1`, `BRAIN_ESSAI=1`. Hors enveloppe (`sandbox: false`), `data/` est mis en
   lecture seule puis contrôlé par empreintes SHA-256.
5. **Contrôles** : projet d'origine identique (références, branche, fichiers, configuration Git), `data/` identique,
   aucun commit fait par le modèle → sinon l'essai est **⛔ refusé** et aucun .patch n'est produit.
6. **Tests après**, commit par Brain sur la branche d'essai, puis restitution dans
   `/srv/sandboxes/rapports/<nom>/` : `RAPPORT.md`, `essai.patch` (`git format-patch`), `essai.json`, `moteur.log`,
   `tests.log`.

Résultats possibles : ✅ réussi (tests verts, patch prêt) · 🟠 tests en échec (patch tout de même relisible) ·
⚪ aucune modification · ⛔ refusé par les garde-fous · ❌ échec du moteur · ⌛ délai dépassé · ⚠️ interrompu.

Appliquer un essai (à la main, après relecture) :

```bash
cd /srv/projects/oral-trainer
git apply --check /srv/sandboxes/rapports/<nom>/essai.patch   # vérifie, ne modifie rien
git am /srv/sandboxes/rapports/<nom>/essai.patch              # applique avec son commit (ou : git apply …)
```

Le délai du moteur est celui des missions du projet (`task_timeout_s`, 1 h par défaut, `--delai` pour le changer),
toujours arrêté une minute avant 23:25. API : `GET api/essais?project=…`, `GET api/essais/doc?project=…&name=…&what=
patch|rapport|moteur|tests`, `POST api/essais/start`, `POST api/essais/remove-clone` (403 sur Fidia Horizon, 409
pendant 23:25–01:20 ou si un essai tourne déjà).

> Ex. : essai *codex · gpt-6.3* « export-pdf » → 2 fichiers nouveaux (+48 / −0), tests 41 ✅ → 42 ✅ → `essai.patch`
> relu, puis `git am` dans le projet ; ou mission au Robot Ouvrier citant le .patch.

## Les mots de Brain (petit lexique)

Voir la section 0 (« 📚 Le petit lexique »), affichée aussi par le bouton « 📖 Guide d'utilisation » de la console.
Anciens noms encore visibles dans la ligne de commande : « tâche » = mission, « runner » = Robot Ouvrier, « duel » = match.

## Aide-mémoire

| Je veux… | Commande |
|---|---|
| créer un projet | `./brain create-project mon-projet --titre "…" --objectif "…"` |
| ajouter une tâche | `./brain add-task mon-projet "titre" --description "…"` |
| lancer | `./brain start` |
| voir où on en est | `./brain status` |
| lire le journal | `./brain logs --suivre` |
| arrêter proprement | `./brain stop` |
| relancer une tâche bloquée | `./brain retry <numéro>` |
| état des 3 moteurs | `./brain check-engines` |
| quel moteur choisir ? | `./brain advise --projet mon-projet --tache "…"` |
| duel entre IA | `./brain compete mon-projet <numéro>` |
| valider le gagnant | `./brain compete-accept mon-projet <numéro> <moteur>` |
| veille des modèles d'IA | `./brain check-models` |
| vérifier que Brain est sain | `python3 -m unittest discover -s tests` |
| mission longue (délai étendu) | `./brain add-task mon-projet "titre" --duree 1h --tache-longue` |
| diagnostic serveur & projets | bouton « 🩺 Diagnostic » de la console |
| importer une archive .zip | `./brain import-zip mon-projet archive.zip` (ou 📦 dans l'Atelier) |
| essayer un modèle sans risque | `./brain essai mon-projet "consigne" --moteur codex --modele gpt-6.3 --sujet export-pdf` (ou 🧪 dans l'Atelier) |


## Brain Studio — 2026-12-14 : le parcours simplifié

Ouvrir https://fidia.cloud/brain/studio/. Depuis l’accueil, décrire une idée ou choisir « En parler de vive voix ». L’atelier propose une conversation, une fiche modifiable, puis une maquette visuelle isolée. « Préparer la construction » permet de relire la fiche avant de la confier au Robot sur un projet existant. La voix seule ne lance aucune action.

« Mon serveur » permet de choisir une voix chaleureuse ou posée ; on peut interrompre la réponse, couper le micro et terminer l’appel. Audio transmis à Google pendant la conversation, API facturée du compte existant ; limites et confidentialité expliquées dans l’interface. Les outils avancés restent dans la console habituelle. Guide complet des boutons et limites : `studio/GUIDE_UTILISATION.md`.


### Studio : suivre les travaux

Dans Studio, le repère près de « Travaux » clignote lentement uniquement lorsqu’une mission s’exécute. Le nombre de missions en attente et à examiner reste distinct. Cliquez pour voir le détail. Actualisation automatique environ toutes les 20 secondes, page visible ; en cas de perte du suivi, le repère devient neutre et la dernière lecture reste datée. Aucun travail n’est lancé par cet indicateur.


### Studio : documents, images, HTML et ZIP

« Joindre des fichiers » ou le glisser-déposer importe les fichiers dans un espace privé, sans action IA ni modification d’application. « Voir » ouvre l’inventaire et les lectures locales ; « Analyser la sélection » transmet les pièces cochées à l’assistant. ZIP décompressé avec son arborescence, sans exécution ; formats illisibles et extraits signalés. Guide complet des limites, formats et confidentialité : `studio/GUIDE_UTILISATION.md`.


### Entrée Studio et console complète — 14 décembre 2026

L’adresse https://fidia.cloud/brain/ ouvre désormais Studio, pour préparer les idées, joindre les fichiers et suivre les travaux. La console complète reste à https://fidia.cloud/brain/console.html : ses outils ne sont pas supprimés. Le bouton « Studio » de son en-tête revient au parcours simplifié ; le lien « Console complète » dans Studio permet le trajet inverse. Le même accès protégé s’applique aux deux vues.
