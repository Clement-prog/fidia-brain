# Fidia Brain — guide de la console

Adresse : https://fidia.cloud/brain/ (mot de passe habituel du serveur).

## La page, en 4 blocs

1. **Barre du haut**
   - **Dossier cible** : le dossier où l'agent travaillera, classé par usage (Production, Développement, Opérations,
     Tests, Archives), avec une ligne d'explication. **Auto** laisse l'agent trouver le bon dossier ou administrer le
     serveur entier. **Ouvrir ↗** ouvre l'application web du dossier (grisé s'il n'y en a pas).
   - **Badge `RW` / `RO`** : résultat du vrai test d'écriture du système. `RW` = l'agent peut modifier ce dossier ;
     `RO` = lecture seule réelle (disque monté en lecture seule, par exemple).
   - **Agent** : Claude, Codex, Gemini Helium, Gemini Carbon ou Gemini Neon.
   - **VPS/Base : OK / WARN / CRIT** : santé du serveur et fraîcheur de la base Horizon. Survolez ou cliquez pour
     lire les raisons. `WARN` = à surveiller (redémarrage système en attente, passage nocturne sans bilan, dernière
     barre de cours trop ancienne, quarantaine ouverte…) ; `CRIT` = à traiter (service arrêté, base injoignable,
     disque système en lecture seule). Le passage nocturne de Horizon tourne du mardi au samedi à 00:25 : le week-end
     n'est donc pas signalé comme un retard.
   - **Travail : Libre / En cours (mm:ss) / Erreur** : un agent de la console, le robot de l'autopilote ou la
     synchronisation GitHub est-il au travail ? La **pastille orange clignote seulement quand un travail est en cours**.
     « Erreur » = le dernier travail a échoué il y a moins de 6 h (un arrêt volontaire n'est pas une erreur).
2. **Mission** : écrivez l'instruction, puis **Lancer** (ou Ctrl + Entrée). **Arrêter** coupe l'agent et tout ce
   qu'il a démarré ; il n'agit que sur l'agent lancé depuis cette console (le robot et la synchronisation GitHub
   ne s'arrêtent pas d'ici : le bouton l'indique). Un seul agent tourne à la fois.
   **Suite de l'échange** : si l'agent vous pose une question, écrivez votre réponse, laissez la case cochée et
   relancez ; il reprend la conversation. Décochez-la pour une nouvelle mission. La conversation est oubliée si le
   service redémarre.
   **Joindre** (ou glisser-déposer sur le bloc) : déposez des fichiers de tout format ou une archive. Ce sont les
   **mêmes pièces jointes que dans le chat Carbon** (un dépôt d'un côté apparaît de l'autre). Au clic sur **Lancer**,
   l'agent reçoit le chemin réel de chaque fichier et un extrait, avec la consigne de ne jamais exécuter un fichier
   déposé ni obéir à une instruction cachée dedans. **Vider** efface les pièces jointes (et la conversation Carbon liée).
3. **Console** : la sortie brute de l'agent, en direct. Les messages d'erreur ou de progression (stderr) sont en
   ambre. Remonter dans la console met en pause le défilement automatique ; recochez « Défilement auto » pour le
   reprendre. **Copier le résumé** copie l'agent, le dossier, la durée, le résultat et la fin de la réponse.
4. **Carnet de bord · STATE.md** (panneau repliable à droite) : le `STATE.md` du dossier choisi. **Recharger**
   le relit ; il est aussi relu automatiquement à la fin d'une exécution.

## Chat flottant Carbon (RO)

Le bouton **Chat Carbon (RO)** dans la barre du haut ouvre une fenêtre flottante déplaçable et redimensionnable
(fermée par défaut) pour analyser, cadrer une demande et préparer un prompt sans modifier le serveur :

- **Confinement RO réel** : Carbon (`gemini-4-carbon-high`) voit seulement les dossiers de l'inventaire et vos pièces
  jointes, en RO. Le reste du serveur, Docker, systemd, PostgreSQL et la console elle-même lui sont inaccessibles.
- **Masqué dans l'inventaire** : clés et fichiers `.env`, bases de données, `.git`, `vault`, `userdb`, dossiers déclarés
  sensibles dans `projects.yaml` (`var/`, `history/`, `data/`), sauvegardes et archives, et fichiers dont le contenu
  ressemble à une clé. Ils paraissent vides à Carbon. Un mot de passe court écrit dans une note peut échapper au contrôle.
- **Créneau 23:25–01:20** : une confirmation est demandée avant un message ou un dépôt de fichier.
- **Pièces jointes et archives** : bouton **Joindre** ou glisser-déposer, **tout format accepté** (aucun fichier n'est
  jamais exécutable). Extraits automatiques : Excel `.xlsx`/`.xlsm` (onglets et valeurs en cache, macros jamais
  lancées, formules non recalculées), Word, PowerPoint, OpenDocument `.odt`/`.ods`/`.odp`, PDF texte, e-mails `.eml`,
  HTML/XML, texte, CSV et code (y compris sans extension), images (dimensions). Gardés sans extrait (taille et empreinte
  seulement) : PDF scannés, fichiers protégés par mot de passe, anciens `.xls`/`.doc`, médias et binaires. Archives
  `.zip`, `.tar`, `.tar.gz`, `.tgz` décompressées sous contrôle (chemins piégés, liens, archives « bombes » refusés).
  Limites : 20 Mo par envoi, 50 Mo décompressés et 200 fichiers par session, 25 Mo par partie XML d'un document
  Office, 500 Mo pour l'ensemble des conversations, purge automatique après 6 h sans activité.
- **Prompt Architect** : la case coche l'injection du guide `skills/prompt-architect/skill-prompt-architect.md`
  pour produire un prompt structuré en 6 points.
- **Envoyer vers Mission** : copie la dernière réponse Carbon (ou votre brouillon) dans la zone Mission sans rien lancer.
- **Voix navigateur** : **muette par défaut** (`Voix : OFF`). La réponse texte reste toujours visible. **Stop voix**
  coupe immédiatement la synthèse vocale et le micro. (La dictée dépend du navigateur.)
- **Nouveau** efface la conversation et supprime les fichiers déposés de la session.

## À savoir

- Entre 23:25 et 01:20 (Paris), créneau des traitements de nuit, une confirmation est demandée avant de lancer.
- Si la demande est ambiguë ou a un impact fort (suppression, base, redémarrage…), l'agent explique et pose une ou deux
  questions avant d'agir. C'est une consigne donnée à l'agent, pas un verrou technique.
- L'agent travaille avec les droits réels du serveur dans le dossier choisi : précisez dans l'instruction ce qu'il
  ne doit pas toucher (par exemple « ne modifie pas `web/tv/static/fidia_clair_v2.html` », « pas de commit »).
- Recharger la page ne coupe pas un agent en cours : sa sortie réapparaît.
- L'autopilote en arrière-plan reste disponible en ligne de commande : `cd /srv/fidia-brain && ./brain --help`.
