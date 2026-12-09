# autosync-service

Service local qui synchronise le sous-titre sélectionné dans Stremio avec la
vidéo, grâce à ffmpeg et [alass](https://github.com/kaegi/alass). Il est appelé
par le bouton "Synchro auto (alass)" de ce fork (code dans `src/custom/autosync/`).

## Fonctionnement

1. **Référence.** ffprobe liste les pistes de sous-titres de la vidéo. Le service
   choisit une piste texte (SRT, ASS, SSA, WebVTT) : anglais d'abord, piste normale
   avant SDH, pistes forcées en dernier. ffmpeg l'extrait en gardant les horodatages
   d'origine.
2. **Candidat.** Le sous-titre sélectionné (téléchargé depuis son URL, ou envoyé
   tel quel pour un fichier glissé) est décodé (détection de l'encodage) puis
   converti en SRT.
3. **alass** aligne le candidat sur la référence. Il corrige le décalage, le
   framerate (23,976 contre 25 par exemple) et, en analyse complète, les coupures.
4. **Vérification.** Chaque fenêtre est réalignée seule contre le résultat. Si les
   résidus diffèrent d'une fenêtre à l'autre, il y a des coupures : le toast
   propose alors l'analyse complète.
5. **Repli audio.** Sans piste texte (aucune piste, ou seulement PGS/VobSub), la
   référence est la piste audio que le player joue : l'UI envoie son rang parmi
   les pistes audio (`0:a:N` pour ffmpeg), sa langue et son libellé. Le service la
   décode en WAV 8 kHz mono, fenêtre par fenêtre (silence ailleurs, pour garder les
   positions), et alass aligne sur la détection de voix. Si le rang ne correspond
   pas (langue différente), le service prend la première piste de cette langue,
   sinon la piste par défaut. Une piste texte reste toujours prioritaire.
   Précision mesurée en analyse complète : 10 à 60 ms sur la vidéo de test,
   60 à 100 ms sur un vrai épisode (en avance ou en retard selon les cas), contre
   quelques ms avec une piste texte. Les extraits ne sont pas fiables en audio
   sur un vrai film (musique et bruit autour de fenêtres courtes) : `auto` lance
   directement l'analyse complète. Le choix de la piste compte : un doublage ou
   une voix off décalée donne un sous-titre calé sur elle.

Le résultat est un SRT servi sur `/result/<clé>.srt`.

## Modes

| Mode | Référence lue | alass | Usage |
| --- | --- | --- | --- |
| `auto` (défaut) | piste texte : calage progressif, d'abord autour de la position de lecture (voir plus bas) ; repli audio : toute la piste, ou les extraits au-delà du garde-fou | par extrait | usage courant |
| `samples` | 3 fenêtres de 2 min à 5 %, 48 % et 85 % de la vidéo, élargies à 4 min si besoin | sans coupures, détection du framerate | analyse rapide seule |
| `window` | les 15 premières minutes | sans coupures, détection du framerate | flux où le seek ne marche pas |
| `full` | toute la piste | avec coupures | montages différents ; lit tout le fichier |

Les extraits de 2 min ne sont élargis à 4 min que si une fenêtre a moins de 8
répliques de référence (ou moins de 25 en tout).

**Calage progressif (`auto` avec une piste texte).** L'UI envoie la position de
lecture avec la demande, puis à chaque saut (seek) et toutes les 15 s
(`POST /jobs/<jobId>/position`). Ordre de calcul :
1. **Scène en cours.** Un extrait centré sur la position, élargi pas à pas
   (25 s de rayon, puis 30, 35... jusqu'à 2 min) jusqu'à un décalage net : tous
   les décalages sont essayés sur ±`first_max_shift_s` (600 s) par pas de 250 ms,
   le meilleur doit battre nettement celui qui arrive ensuite à plus de 3 s
   (contraste), puis alass l'affine sur ±5 s. Ce décalage est appliqué tout de
   suite à tout le fichier (toast « Calé sur la scène en cours »).
2. **Partie à venir.** Des extraits de `progressive_window_s` (60 s) tous les
   `progressive_spacing_s` (360 s) après la position, en avançant, chacun cherché
   autour du décalage de ses voisins (±`cut_search_max_shift_s`). Deux extraits
   voisins en désaccord encadrent une coupure : un extrait est lu au milieu,
   jusqu'à une précision de `cut_search_precision_s` (60 s), puis les répliques de
   référence placent la coupure une par une. Une zone nouvelle n'est retenue que
   si un extrait voisin la confirme (dialogue répétitif). Le ratio de framerate
   n'est changé que s'il range les extraits en deux fois moins de zones, ou réduit
   la dérive de 500 ms au moins sur 10 min et 3 extraits.
3. **Partie déjà vue**, en partant de la position vers le début.
4. **Analyse complète** seulement si les zones restent peu fiables à la fin
   (coupure imprécise, trop peu d'extraits fiables), avec le garde-fou ci-dessous ;
   sinon les zones sont le résultat final.

Un saut pendant le calcul fait passer la nouvelle position en premier (toast
« Calé sur la nouvelle position »). Le service publie un résultat intermédiaire
seulement si une réplique bouge de plus de 50 ms : tout de suite pour la scène,
après un saut, ou si le changement touche les `interim_horizon_s` (600 s) qui
suivent la position ; sinon au plus toutes les `interim_min_interval_s` (30 s).
L'UI n'applique un résultat intermédiaire que si le résultat final n'est pas
prêt 3 s après le clic (`interimDelayMs` dans `localStorage`, clé
`autosyncAlass`) : un calcul rapide ne donne que le final. Chaque résultat
appliqué recharge la piste sans couper la lecture, délai manuel à 0. Le player
ne sait pas retirer une piste, et ignore une piste dont l'id existe déjà (pas de
remplacement) : l'UI masque donc dans le menu les entrées « synchro auto »
remplacées par une plus récente, pour garder une seule entrée par sous-titre
d'origine (« FR · synchro auto (partiel N) » pendant le calcul, « FR · synchro
auto » à la fin). Le final remplace toujours le partiel, même à horodatages
identiques, et un partiel qui arrive après la fin du job est ignoré. Seul un
sous-titre choisi à la main dans le menu entre-temps empêche la sélection : le
résultat est alors ajouté sans être sélectionné (toast qui le dit). Un partiel
calculé avant la décision sur le framerate n'a pas encore le ratio : juste
autour de la position, il dérive ensuite (environ 2,7 s à 45 min pour
24/23,976) jusqu'à l'arrivée du final.

Garde-fou de l'analyse complète :
- fichier de moins de `auto_full_max_bytes` (8 Go par défaut) : analyse complète ;
- au-delà, si la piste de référence est indexée dans les Cues d'un fichier
  distant (debrid), c'est la durée estimée de la lecture ciblée qui décide :
  analyse complète si elle est sous `auto_full_max_targeted_s` (600 s, soit
  10 min), sinon zones et un avertissement. Le rapport donne la décision et
  l'estimation (`autoFull`) ;
- sinon (piste non indexée, torrent) : pas d'analyse complète d'office, le toast
  la propose avec la taille à lire (ou la durée estimée).

**Pendant un long calcul.** Un toast de progression donne l'étape (« Partie à
venir : extrait vers 1 h 12 », « Localisation d'une coupure vers 27 min »...) et,
quand le service la connaît, le temps restant estimé. Il est remplacé au
changement d'étape ou au plus toutes les 10 s.

En repli audio, `auto` lance l'analyse complète sans passer par les extraits,
avec le même garde-fou : au-delà de `auto_full_max_bytes`, il fait les extraits
et le toast prévient qu'ils sont peu fiables et propose le complet avec la taille.
En modes `samples` et `window` choisis à la main, le toast prévient aussi que le
résultat audio est peu fiable.

Une réplique dont le début corrigé tombe avant 0 commence à 0 (elle est retirée
si sa fin tombe aussi avant 0). Aucune n'est retirée ni déplacée en fin de film.

Les répliques de plus de 15 s (génériques de release, panneaux) sont exclues du
calage : alass les prendrait pour de la parole. Elles reçoivent la correction de
leur voisine.

En modes `samples` et `window`, la référence ne couvre que les fenêtres, mais le
candidat est complet : alass trouve un seul décalage et un seul ratio pour tout le
fichier et les applique directement.

En analyse complète, alass place chaque coupure au mieux pour tout le fichier et
peut ranger la dernière réplique avant une coupure (ou la première après) du
mauvais côté, à plusieurs secondes de sa ligne. Les répliques voisines de chaque
coupure sont donc revues une par une, en partant de la coupure : celle qui tombe
sur une réplique de la référence avec le décalage de l'autre côté, et pas avec le
sien, change de côté. La première qui ne le fait pas arrête la revue.

**Correction par zones.** Quand les extraits sont en désaccord (coupure) et que
l'analyse complète ne tourne pas (mode `samples`, ou `auto` au-delà de
`auto_full_max_bytes`), chaque fenêtre reçoit son propre décalage (alass sur
cette fenêtre seule, recherche bornée à `cut_search_max_shift_s`, 2 min par
défaut, autour du décalage global des extraits). Un décalage de fenêtre n'est
retenu que s'il bat nettement tous les autres décalages de la plage de recherche
(contraste) : dans un dialogue dense, un faux décalage met encore la moitié des
répliques à moins de 750 ms. Un ratio de framerate n'est
retenu que s'il explique toutes les fenêtres, ou à défaut le plus de fenêtres
voisines : jamais pour absorber des coupures. Entre deux fenêtres voisines en
désaccord, un extrait est lu au milieu, et ainsi de suite jusqu'à ce que la
coupure tienne dans moins de `cut_search_precision_s` (60 s), dans la limite de
`cut_search_max_bytes` lus (4 Go par défaut). Les répliques de référence des deux
fenêtres qui encadrent la coupure disent ensuite, une par une, quel décalage
tient, ce qui place la coupure. Une fois les extraits en plus lus, le ratio est
choisi à nouveau sur toutes les fenêtres : un autre ratio n'est pris que si, mesuré
par alass fenêtre par fenêtre, il range les fenêtres en moins de zones à décalage
constant (une dérive 24/23,976 que trois extraits ne distinguent pas de coupures),
puis la recherche reprend à ce ratio. Des extraits sont aussi lus au début et à la
fin de la vidéo, hors des extraits de départ, pour voir un générique ou une
ouverture différents. Le toast donne le nombre de coupures, leur
position approximative et le nombre d'extraits en plus. Si le budget est
atteint, il le dit et propose l'analyse complète.

**Lecture ciblée (Cues Matroska).** mkvmerge indexe chaque bloc d'une piste de
sous-titres dans les Cues (position et durée). Quand la piste de référence y
figure, le service lit l'index (quelques dizaines de Kio) puis seulement les
blocs voulus, environ 1 Kio chacun, au lieu de toute la vidéo de la fenêtre.
L'alignement n'utilise que les temps des répliques de référence, pas leur texte :
quand chaque point de la piste a sa durée (`CueDuration`, écrite par mkvmerge),
les temps viennent de l'index seul, sans lire un seul bloc
(`index_timings_only`, oui par défaut). Le rapport compte ces lectures dans
`indexRead.timingReads`. Sinon :
- extraits et localisation des coupures : toujours en lecture ciblée ; le budget
  `cut_search_max_bytes` ne vaut alors plus que pour les fichiers non indexés ;
- analyse complète : lecture ciblée ou ffmpeg selon l'estimation la plus courte
  (taille / débit mesuré, contre nombre de requêtes x temps par requête, plafond
  compris). Le rapport donne la décision et l'estimation (`fullRead`) ;
- torrents (fichier servi par le streaming server local) : lecture ciblée pour les
  extraits seulement, chaque lecture ramenant une pièce entière ;
- fichiers non indexés (MP4, Cues absents) et repli audio : ffmpeg, comme avant.

Règles pour les serveurs distants (debrid) : une seule connexion persistante, au
plus `index_max_requests_per_s` requêtes (4) et `index_max_bytes_per_s` octets (4
Mo) par seconde, pause sur 429, 500, 502, 503 et 504 (`Retry-After` respecté,
sinon attente exponentielle depuis `index_backoff_s`), de même sur erreur ou
coupure, puis retour à ffmpeg si le serveur refuse (statut 403, Range ignoré,
erreurs répétées). Lecture bloc par bloc (index sans durées) : au plus
`index_max_requests_per_job` requêtes par job (1000, index compris, soit au plus
environ 4 min à 4 requêtes par seconde) ; au-delà, le
calage progressif s'arrête avec ce qu'il a lu (problème « budget », sans passer
à ffmpeg) et une analyse complète prend ffmpeg. Les blocs lus sont gardés dans
le cache (`data/references/*.blocks.json`, par vidéo et piste) : une autre
synchro sur la même vidéo ne redemande que les blocs manquants (épisode : 191
requêtes au premier passage, 14 au second). Le rapport donne les requêtes faites
(`indexRead.requests`, et `timeline.requests` en `auto`). User-Agent `autosync-service/<version>`, aucune rotation de
connexions. Real-Debrid ne gère pas les requêtes multi-plages (il renvoie tout le
fichier) : les plages partent une par une, et une réponse plus longue que demandé
est coupée en fermant la connexion.

Le mode `window` ne voit que le début : une coupure plus loin dans le film passe
inaperçue, et le toast le rappelle.

Ratios reconnus : toutes les paires parmi 23,976, 24, 25, 29,97 et 30 i/s. 24/23,976
et 30/29,97 donnent le même ratio (1001/1000) et sont affichés ensemble. Ce ratio
ne décale que de 3 ms entre deux répliques, mais d'environ 7 s en fin de film : le
ratio retenu est celui qui minimise la dérive totale du décalage sur tout le fichier.

Le rapport de chaque synchro contient `read` : octets lus dans la vidéo par ffprobe
(`probeBytes`) et par chaque extraction (`extractBytes`), d'après les statistiques
de libavformat.

## Meilleur FR

Bouton « Meilleur FR » du menu sous-titres : le service choisit ET synchronise
le meilleur sous-titre français proposé par les addons (`autosync/best.py`).

**Déclenchement.** Au clic, ou tout seul au chargement d'une vidéo (réglage
« Meilleur FR automatique », oui par défaut), une fois que la liste des FR des
addons ne bouge plus depuis 4 s (20 s au plus). L'automatique ne tourne que si
la piste de référence est indexée avec ses durées (temps tirés des Cues, aucune
requête par candidat) : sinon le service répond « non lancé » tout de suite,
sans rien télécharger. Pas d'automatique non plus après un choix fait à la
main dans le menu ou un clic sur « Synchro auto ». Repli audio : au clic
seulement.

**Candidats.** Les sous-titres FR des addons, OpenSubtitles d'abord puis les
autres addons dans l'ordre du menu, jamais nos pistes synchronisées ni un
fichier glissé, jusqu'à N (réglable dans Paramètres > Lecteur > Autosync /
perso, 5 par défaut ; le service plafonne à `best_max_candidates_cap`, 10).

**Une seule lecture de la référence.** La sonde (ffprobe), le lecteur de plages
et l'index Matroska sont partagés par tous les candidats. Avec les durées dans
l'index, toute la référence vient de l'index : aucune requête vers Real-Debrid
par candidat. Sans durées (lecture bloc par bloc) ou sans index (ffmpeg), les
extraits lus pour le premier candidat sont les seuls que voient les suivants :
aucune lecture de plus dans la vidéo. En repli audio, l'audio extrait pour le
premier candidat est en cache disque et resservi aux suivants.

**Classement, sur la qualité APRÈS correction** :
1. part des répliques corrigées qui tombent à moins de 750 ms d'une réplique de
   la référence (repli audio : d'un début de son, `silencedetect`) ;
2. simplicité de la correction : décalage seul, puis décalage et framerate,
   puis zones avec coupures ;
3. couverture : part des répliques de la référence qui ont une réplique du
   candidat à moins de 3 s (trous, fin trop tôt). Sous `best_recall_ok` (75 %),
   ce qui manque est retiré du score ; moins d'un quart des répliques de la
   référence : piste forcée, -30 points. En repli audio : nombre de répliques
   face au candidat le plus fourni, et part du film atteinte ;
4. à égalité : celui qui était déjà calé sans correction, puis l'ordre de
   l'addon.

Score = (1) moins les pénalités de (3). Les candidats à moins de `best_tie`
(3 points) du meilleur score sont à égalité sur (1) et départagés par (2), puis
(3) par pas de 5 %, puis (4). Un FR décalé de 4 s mais fait pour la même
version bat donc un FR calé d'origine qui demande des coupures.

**Arrêt anticipé** (piste texte) : un candidat qui tombe déjà sur la référence
sans correction (au moins `best_early_match`, 80 %, et couverture correcte)
gagne tout de suite ; les suivants ne sont pas téléchargés.

**Livraison.** Le gagnant est ajouté et sélectionné déjà synchronisé : la
version corrigée (« FR · meilleur FR (synchro auto) »), ou la piste d'origine
de l'addon si elle était déjà calée. Délai manuel à 0. Un choix fait à la main
pendant la recherche (ou depuis le chargement, pour l'automatique) n'est jamais
écrasé : le gagnant est alors ajouté sans être sélectionné. Toast : « Meilleur
FR : 3/5 testés · score 91 % · décalage +1,20 s · OpenSubtitles v3 ».

**Téléchargements.** Un à la fois, `best_download_interval_s` (1 s) d'écart,
`max_subtitle_bytes` (5 Mio) par fichier, `best_max_download_bytes` (20 Mio)
par recherche, en cache par vidéo dans `data/subtitles/` (gardé
`best_cache_days`, 14 jours) : relancer la recherche ne retélécharge rien.

**Journal.** Chaque candidat (rang, addon, langue, score, correspondance,
couverture, simplicité, déjà calé, erreur) et le choix vont dans
`service.log`, par le service et par l'UI (`best-start`, `best-skipped`,
`best-candidate`, `best-chosen`, `best-error`), ceux des miniatures
(`thumbs-index`, `thumb-requested`, `thumb-cache`, `thumb-extracted`,
`thumb-cancelled`, `thumb-paused`, `thumb-refused`, `thumb-budget`,
`thumb-unavailable`), et ceux du tiroir des
sources de l'UI (`sources-open`, `source-chosen`, `source-loaded`,
`source-failed`, `source-subtitles`).

Mesure du 9 décembre 2026, test 1 (98 Go, Real-Debrid), deux candidats servis en
local : le FR d'une autre release (score 88 %, zones) seul en 8,8 s et 7
requêtes (celles de l'index) ; avec en plus la piste de la même release, 2,5 s
et aucune requête (index en cache) : la piste de la même release gagne, gardée
telle quelle.

## Miniatures de la barre de lecture

Au survol de la barre de lecture, l'UI montre l'image de la position
(`src/custom/thumbs/`). Le service la lit à la demande (`autosync/thumbs.py`),
seulement pour les fichiers indexés : Matroska avec sommaire (Cues) de la piste
vidéo, MP4 en H.264 ou HEVC (tables d'échantillons du `moov`). Sans index, pas
de miniature : jamais de lecture ffmpeg ni de planche générée d'avance.

- **Index.** Le sommaire Matroska est celui de la synchro
  (`mkvindex.read_index`, format 2 : piste vidéo en plus), dans le même cache
  disque par vidéo (`data/references/<vidéo>.mkvindex.json`) : lu une fois pour
  les deux. Le `moov` d'un MP4 va dans `<vidéo>.mp4index.json`, un fichier sans
  index dans `<vidéo>.noindex`. L'UI le demande au chargement de la vidéo
  (`/thumbs/prepare`), pour que le premier survol soit immédiat. Les 64 premiers
  Kio du fichier servent à reconnaître le format puis à l'index : sur un MKV,
  Info et Tracks y sont en général, et l'index coûte 3 requêtes.
- **Une image clé, une requête.** Celle du sommaire la plus proche de la
  position. MKV : la taille d'une image clé n'est connue qu'une fois lue ; la
  lecture prend le plus petit de 1,5 fois la plus grosse déjà vue (une
  estimation par le débit au départ) et de la distance jusqu'à l'image clé
  suivante dans le sommaire, qui la borne à coup sûr. Plus grosse que prévu :
  une seconde lecture du reste, exactement. La longueur de l'en-tête de cluster,
  apprise à la première lecture, permet ensuite de lire à partir de l'image clé
  elle-même. MP4 : la taille exacte vient des tables. L'image est décodée en
  local (un petit MKV d'une image, ou un flux H.264/HEVC brut avec ses
  paramètres), réduite à `thumbs_width` (240 px), en JPEG.
- **HDR.** PQ ou HLG, déclaré dans la piste ou trouvé dans l'image clé elle-même
  (les remux le laissent souvent hors de la piste) : passage en SDR (zscale et
  tonemap hable). Le résultat de la détection est gardé avec l'index.
- **Même lecteur que la synchro.** `mkvindex.RangeReader` : une connexion
  persistante, le plafond de débit partagé avec les jobs de synchro (même hôte,
  même plafond), et aucune reprise : un 429, un refus ou une coupure arrête les
  miniatures de la vidéo pour 30 s, puis 60 s, jusqu'à 15 min ; une réussite
  remet le délai à zéro. Pendant un job de synchro, seules les miniatures déjà en
  cache sont servies (`busy` sinon).
- **Une extraction à la fois.** Une demande qui n'est plus la dernière quand
  vient son tour est abandonnée sans aucune lecture (`cancelled`) ; l'UI
  l'annule aussi quand le curseur quitte la barre ou que le lecteur charge.
- **Cache disque** par vidéo et position de la grille (`data/thumbs/`),
  `thumbs_cache_max_bytes` (200 Mio) : les plus anciens partent d'abord
  (jusqu'à 80 %).
- **Budget** de requêtes par vidéo, index compris (l'UI le choisit, 300 par
  défaut, `thumbs_budget_cap` 2000 au plus). Au-delà : `budget`, seules les
  miniatures en cache restent.
- **Torrents** (lien du streaming server `/<infohash>/<fichier>`) : refusés
  (`disabled`) sauf si l'UI les autorise (réglage désactivé par défaut).

Mesures du 9 décembre 2026 sur Real-Debrid (preuve de concept,
`tests/thumb_poc.py`, rapports dans `data/thumb-poc/`), 10 miniatures par cas :
WEB-DL 1080p MKV 1 requête, 0,22 à 0,31 s ; MP4 1080p 1 requête de 37 à
132 Ko, 0,20 à 0,27 s ; remux 4K HDR 1 requête, 0,31 à 0,45 s. Avec un ffmpeg
par miniature : 5 à 6 requêtes, 4 à 48 Mo, 0,8 à 1,6 s. Aucun refus de
Real-Debrid.

## Installation et lancement (Windows)

Pour l'usage courant, installer le launcher (`launcher/README.md`) : il installe
le service dans `%LOCALAPPDATA%\StremioAutosync` et le lance avec Stremio, dans
le même processus que l'UI. Les scripts ci-dessous servent au développement,
depuis le dépôt.

```powershell
powershell -ExecutionPolicy Bypass -File autosync-service\scripts\install.ps1
```

```powershell
powershell -ExecutionPolicy Bypass -File autosync-service\scripts\run.ps1
```

`install.ps1` crée `.venv`, installe les dépendances Python et télécharge alass
v2.0.0 (empreinte SHA-256 vérifiée) dans `bin/`. ffmpeg et ffprobe doivent être
dans le PATH (`winget install Gyan.FFmpeg`).

Une seule instance à la fois : au démarrage, le service prend un verrou exclusif
sur `data/service.lock` (qui contient son PID). Si une autre instance le tient
déjà, il l'écrit dans le log et s'arrête avec le code 3, sans ouvrir de port.
Avec le venv sous Windows, `.venv\Scripts\python.exe` lance l'interpréteur de
base en processus enfant : deux processus `python -m autosync.server` pour une
seule instance, c'est normal (seul l'enfant écoute).

## Ligne de commande

Depuis `autosync-service` :

```powershell
.venv\Scripts\python -m autosync.cli VIDEO SOUS-TITRE.srt --mode samples --json
```

VIDEO est un fichier local ou une URL http(s). Options : `--mode samples|window|full`,
`--sample-minutes`, `--sample-positions 0.05,0.48,0.85`, `--window-minutes`,
`--audio-track N` (rang de la piste audio jouée, 0 = première), `--audio-only`
(ignore les pistes texte, pour tester le repli audio), `--no-cache`, `-o SORTIE.srt`.

## API HTTP

Chaque requête doit porter un `Origin` de la liste autorisée et un `Host` égal à
`127.0.0.1:<port>` ou `localhost:<port>`. Sinon : 403.

- `GET /health` renvoie `{ok, version, apiVersion, missing, defaultMode, running}`.
  `apiVersion` (5) change quand l'API change de façon incompatible : l'UI le
  compare au sien et prévient par un toast en cas d'écart.
- `POST /sync` avec
  ```json
  {
    "video": {"url": "...", "streamUrl": "...", "streamingServerUrl": "http://127.0.0.1:11470", "key": "..."},
    "subtitle": {"url": "..."} ou {"bodyBase64": "...", "name": "fichier.srt"} ou {"body": "..."},
    "mode": "samples",
    "options": {"sampleMinutes": 4, "samplePositions": [0.05, 0.48, 0.85], "windowMinutes": 15},
    "audio": {"ordinal": 1, "lang": "kor", "label": "Original"},
    "position": {"ms": 5400000, "playing": true}
  }
  ```
  renvoie un job : `{jobId, status, step}`. `position` : temps du player (0 à
  48 h), pour le calage progressif.
- `POST /jobs/<jobId>/position` avec `{"ms": ..., "playing": ...}` : nouvelle
  position (saut, ou rappel toutes les 15 s). Un saut de plus de 5 s par
  rapport à la position attendue fait passer cette zone en premier.
- `GET /jobs/<jobId>` renvoie `{status: queued|running|done|error, step, error?, interim?, result?}`.
  `result` contient `summary` (texte du toast), `srtUrl` et le `report` complet.
  Pendant le calcul, `interim` donne le dernier résultat intermédiaire :
  `{seq, reason: scene|seek|ahead|progress, summary, srtUrl, report}` (fichier
  supprimé à la fin du job).
- `GET /result/<clé>.srt` renvoie le sous-titre corrigé.
- `POST /best` avec `{video, candidates: [{url, label, origin, lang}], max,
  trigger: "auto"|"click"|"switch", audio?, position?}` : Meilleur FR (voir plus haut).
  `switch` (après un changement de source dans le tiroir des sources) : comme
  `click`, sauf en repli audio, où le service répond « non lancé » (`skipped`).
  Renvoie un job ; à la fin, `result.report` donne `kind: "best"`, `skipped`
  (automatique non lancé) ou `winner` (rang dans `candidates`), `keepOriginal`,
  `tested`, `limit`, `candidates` (scores), `requests`, et `result.srtUrl` la
  version corrigée (`null` si le gagnant est gardé tel quel). Un seul à la fois
  par vidéo.
- `POST /thumbs/prepare` avec `{video, budget?, allowTorrent?}` : index de la
  vidéo pour les miniatures (cache disque, sinon lu tout de suite). Renvoie
  `{status: "ready", kind, durationMs, keyframes, cached, requests, bytes, ms}`
  ou `{status, reason, retryInS?}` (`unsupported`, `disabled`, `refused`,
  `budget`, `busy`).
- `POST /thumbs/frame` avec `{video, positionMs, gridMs, token, budget?,
  allowTorrent?}` : la miniature de la position arrondie à la grille. Renvoie
  `{status: "ok", image (data:image/jpeg;base64,...), source: "cache" |
  "extracted", positionMs, keyframeMs?, requests, bytes, ms}` ou `{status,
  reason?, retryInS?}` (`cancelled`, `busy`, `unsupported`, `disabled`,
  `refused`, `budget`, `error`).
- `POST /thumbs/cancel` avec `{token?}` : la demande en attente ne sera pas lue.
- `POST /ui-log` avec `{"events": [{event, jobId?, at, details}]}` : événements
  de synchro de l'UI (voir `src/custom/autosync/uiLog.ts`), écrits dans le
  journal du service (logger `autosync.ui`) pour diagnostiquer un problème à
  partir des logs seuls. Renvoie `{ok, written}`. Détails dans `autosync/uilog.py`.

## Sécurité

- Écoute sur 127.0.0.1 uniquement (non paramétrable).
- CORS strict : l'Origin doit être dans `allowed_origins`, pour toutes les
  requêtes, preflight ou non. Le preflight répond
  `Access-Control-Allow-Private-Network: true`.
- Le Host doit désigner l'adresse loopback (protection contre le DNS rebinding).
- L'URL vidéo doit être en http(s), et son hôte doit être un streaming server de
  `streaming_servers`, le streaming server loopback envoyé par la page, ou l'hôte
  de l'URL du stream connue du player.
- ffmpeg et ffprobe sont lancés sans shell, avec
  `-protocol_whitelist http,https,tcp,tls,crypto` (plus `file` pour la CLI seulement).
- Limites : taille de la requête et du sous-titre (`max_subtitle_bytes`, 5 Mio),
  jobs simultanés (`max_concurrent_jobs`, 2), jobs en attente (`max_queued_jobs`, 8),
  et un timeout sur chaque étape externe.
- `/thumbs/*` : mêmes contrôles d'Origin et de Host, même validation de l'URL
  vidéo que `/sync`, corps limité à 16 Kio, ffmpeg et ffprobe en local
  seulement (`-protocol_whitelist pipe`, image passée par l'entrée standard).
- `/ui-log` : mêmes contrôles d'Origin et de Host, corps limité à 32 Kio,
  50 événements par requête, 600 par minute. Seuls les noms d'événements connus
  sont écrits, avec au plus 12 champs de valeurs simples (chaînes de 200
  caractères au plus, sans retour à la ligne). Les URL sont masquées (`<url>`)
  et les champs qui pourraient contenir une adresse de flux ou du texte de
  sous-titre (`url`, `srtUrl`, `text`, `body`, `subtitle`...) sont refusés.
  L'id du job est réduit à ses 8 premiers caractères, comme dans les autres lignes.

## Réglages

Les valeurs par défaut sont dans `autosync/config.py`. Pour les changer : un
`config.json` à côté de ce README (ignoré par git), ou des variables
d'environnement `AUTOSYNC_<NOM>`, par exemple `AUTOSYNC_PORT=11500` ou
`AUTOSYNC_ALLOWED_ORIGINS=https://firevulcain.github.io,https://localhost:8080`.

Réglages de lecture : `auto_full_max_bytes` (8 Go), `cut_search_max_bytes`
(4 Go), `cut_search_precision_s` (60), `cut_search_max_shift_s` (120),
`index_read` (lecture ciblée, oui), `index_max_requests_per_s` (4),
`index_max_bytes_per_s` (4 Mo), `index_max_retries` (4), `index_backoff_s` (1),
`assumed_throughput_bytes_per_s` (30 Mo/s, tant que rien n'est mesuré),
`auto_full_max_targeted_s` (600), `index_timings_only` (oui),
`index_max_requests_per_job` (1000).

Calage progressif : `progressive_window_s` (60), `progressive_spacing_s` (360),
`first_max_shift_s` (600), `interim_horizon_s` (600),
`interim_min_interval_s` (30).

Miniatures : `thumbs_width` (240), `thumbs_cache_max_bytes` (200 Mio),
`thumbs_budget_default` (300, si l'UI n'en donne pas), `thumbs_budget_cap`
(2000), `thumbs_backoff_s` (30), `thumbs_backoff_max_s` (900),
`thumbs_timeout_decode_s` (20).

Meilleur FR : `best_max_candidates` (5, si l'UI n'en demande pas),
`best_max_candidates_cap` (10), `best_early_match` (0,8), `best_recall_ok`
(0,75), `best_tie` (0,03), `best_download_interval_s` (1),
`best_max_download_bytes` (20 Mio), `best_cache_days` (14).

## Cache et logs

`data/references/` garde la référence extraite par (vidéo, mode, fenêtres) : essayer
un autre sous-titre sur la même vidéo saute ffmpeg. `data/results/` garde les
résultats par (référence, contenu du sous-titre). Les logs vont dans la console et
dans `data/logs/service.log` (rotation à 2 Mo, 3 anciens fichiers gardés), une ligne par
étape avec sa durée. Les lignes `ui <événement> job=<id> at=<heure UTC> ...`
viennent de l'UI (`POST /ui-log`) : avec les lignes `job <id>` du service, elles
retracent un job du clic à la piste sélectionnée.

## Tests

Depuis `autosync-service` :

```powershell
.venv\Scripts\python tests\make_test_media.py
```

```powershell
.venv\Scripts\python tests\run_cases.py
```

Le premier crée un MKV synthétique de 40 min (pistes anglais forcé, allemand ASS,
anglais) et six candidats : décalage constant, timings 25/23,976, 24/23,976,
30/29,97 et 25/24, et une coupure. Le second lance chaque cas dans chaque mode et
compare au résultat attendu.

```powershell
.venv\Scripts\python -m unittest tests.test_align
```

Tests unitaires de la mesure du ratio et du décalage (toutes les paires de framerates,
1001/1000 avec et sans coupure).

```powershell
.venv\Scripts\python tests\make_audio_media.py
```

```powershell
.venv\Scripts\python tests\run_audio_cases.py
```

```powershell
.venv\Scripts\python tests\run_zone_cases.py
```

Correction par zones sur `test.mkv` : candidats à deux coupures, en mode
`samples` et en `auto` au-delà du garde-fou. Vérifie les deux coupures (à 1 min
près), le placement des répliques et l'absence de ratio inventé.

```powershell
.venv\Scripts\python tests\run_index_cases.py
```

Lecture ciblée : mêmes répliques qu'ffmpeg sur chaque piste texte de `test.mkv`,
un faux identifiant de bloc dans l'en-tête du cluster sans lecture énorme,
puis un serveur HTTP local qui se comporte mal exprès (429, 403, Range ignoré,
réponse trop longue) : nouvelle tentative, refus sans lire le corps, coupure de
la connexion, plafond de débit, et retour à ffmpeg avec le même résultat ; enfin
les temps lus dans l'index seul, identiques à ceux des blocs, et une synchro qui
ne fait plus que les requêtes de l'index ; en lecture bloc par bloc, une seconde
synchro servie par le cache des blocs (aucune requête), et le budget de requêtes
par job (arrêt sans erreur, sans dépasser).

```powershell
.venv\Scripts\python tests\run_best_cases.py
```

Meilleur FR sur `test.mkv` servi en HTTP : le décalage seul bat le framerate
et la coupure ; la piste exacte est gardée telle quelle et arrête la recherche
(le candidat suivant n'est pas téléchargé) ; une piste forcée et une copie
coupée à mi-film perdent ; automatique sur le MP4 (pas d'index) : non lancé,
rien téléchargé ; clic sur le MP4 (ffmpeg) : aucune lecture de la vidéo pour le
second candidat ; après un changement de source (`switch`) : non lancé en
repli audio (`test_audio.mkv`, rien téléchargé), lancé sur le MP4 ; seconde
recherche : tout vient du cache.

```powershell
.venv\Scripts\python tests\run_thumb_cases.py
```

Miniatures sur des fichiers servis en HTTP : index MKV lu une fois et partagé
avec la synchro (pistes de sous-titres et vidéo), une requête par miniature,
lecture bornée par l'image clé suivante, cache sans requête, index relu depuis
le disque après un redémarrage ; MP4 lu exactement ; MPEG-TS sans index : une
seule lecture puis plus rien ; budget ; demande dépassée abandonnée sans
lecture ; 429 : arrêt immédiat puis pause sans requête ; HDR PQ trouvé dans
l'image clé ; cache trop gros purgé ; liens torrent reconnus.

Repli audio (Windows uniquement, voix System.Speech). Le premier crée
`test_audio.mkv` sans sous-titres, avec deux pistes audio : 0 rus par défaut (voix
off 1,5 s en retard) et 1 kor (à l'heure). Le second synchronise les candidats sur
la piste 1 (modes auto et complet, tolérance 250 ms), puis sur la piste 0 et sans
sélection, où il attend le retard de 1,5 s.

### Test sur un vrai film

Avec une release MULTI qui a une piste FR complète (non forcée) et une piste EN :

1. Lancer la coquille avec le port de débogage (machine de test uniquement) et
   lire le film.
2. `node tests\current_stream.mjs` affiche l'URL du flux en cours.
3. `.venv\Scripts\python tests\real_film.py URL --name titre`

La piste FR sert de vérité terrain. Le script en tire des copies dégradées
(décalage, 25/23,976, 24/23,976, coupure), les synchronise dans chaque mode avec la
FR exclue du choix de la référence, et écrit dans `data\real-tests\titre\` un
rapport : erreur résiduelle par réplique (médiane, P90, max) et volume lu par mode
(probe, ouverture et seek, lecture).
`tests\serve_media.py` sert un dossier en HTTP avec support des Range, pour tester
comme un flux distant.

### Rejouer des cas réels sans la vidéo

```powershell
.venv\Scripts\python tests\replay_cases.py
```

Chaque dossier de `data\real-tests\` qui a un `case.json` est rejoué depuis la
référence que le service avait extraite (`reference.srt` pour les fenêtres d'une
piste texte, `reference.wav` pour l'audio complet) et le sous-titre candidat
(`candidate.srt`). Le script vérifie qu'aucune réplique n'est perdue, envoyée
après la fin ou écrasée à 0, puis mesure fenêtre par fenêtre l'écart avec la
référence texte, ou l'écart entre le début des répliques et le début du son
(fins de silence de ffmpeg `silencedetect`). Repère : des sous-titres calés à la
main démarrent environ 80 ms avant ce début de son (mesuré sur un épisode avec
sa piste russe). Cas actuels : les deux tests à l'œil du 8 décembre 2026.

Si le dossier contient aussi `reference-full.srt` (toute la piste de référence,
gardée après une analyse complète en lecture ciblée), les extraits en plus de la
correction par zones sont de vrais extraits, comme la lecture ciblée les
donnerait. Avec `result-full-targeted.srt`, le script compare le résultat à
l'analyse complète : part des répliques à moins de 750 ms d'une réplique de
référence, par tranche (`compareRegionsMin` dans `case.json`), et écart réplique
par réplique. Test 1 (98 Go, FR d'une autre release) : 4 zones (+15,1, +108,7,
+128,3, +141,9 s, ratio 24/23,976) contre +14,7, +108,7, +128,3, +141,9 s en
complet ciblé, 87 % des répliques à moins de 750 ms contre 88 %.

### Calage progressif : mesures

```powershell
.venv\Scripts\python tests\replay_progressive.py --positions 10,30,50,70,90,110,130,150
```

Rejoue le calage progressif du test 1 sans la vidéo, en comptant chaque bloc lu
comme une requête au plafond (4 par seconde) : c'est le cas d'un fichier dont
l'index n'a pas les durées. `--seek 6:120` simule un saut après 6 lectures.

```powershell
.venv\Scripts\python tests\real_progressive.py URL CANDIDAT.srt --position 90 --reference REF.srt --cold
```

Même calcul sur le vrai flux, dans ce processus (pas besoin du service) : temps
jusqu'au premier calage, jusqu'à la partie à venir calée, total, requêtes.
`--truth` compare à une vérité réplique par réplique, `--seek 20:120` simule un
saut, `--cold` relit l'index.

Mesures du 8 décembre 2026 sur Real-Debrid, index relu à chaque fois (« à froid ») :

| Cas | Position | Premier calage | Partie à venir | Total | Requêtes | Qualité |
| --- | --- | --- | --- | --- | --- | --- |
| Test 1, 98 Go, 2 h 57, 4 zones | 30 min | 3,3 s | 4,2 s | 4,6 s | 7 | 87 % (complet ciblé : 88 %) |
| Test 1 | 90 min | 3,6 s | 4,7 s | 5,4 s | 7 | 88 % |
| Test 1 | 150 min | 3,6 s | 3,6 s | 4,9 s | 7 | 88 % |
| Épisode, 2 coupures | 15 min | 2,2 s | 2,4 s | 2,6 s | 7 | écart max 5 ms |

Qualité du test 1 : part des répliques à moins de 750 ms d'une réplique de
référence (les deux releases ne découpent pas les répliques pareil, 88 % est
le plafond du complet). Les 7 requêtes sont celles de l'index (2,5 Mo pour les
41 pistes du test 1). Le premier calage est presque entièrement ce temps
d'ouverture (ffprobe 0,5 s, index 2,6 s).

Avant les temps tirés de l'index (un bloc lu par réplique, au plafond) : test 1
à 30 min, premier calage 7,4 s, partie à venir 91,5 s, total 135 s, 533 requêtes ;
à 90 min (dialogue clairsemé), premier calage 14,9 s, total 151 s, 595 requêtes ;
saut de 30 à 120 min après 20 s, calage à la nouvelle position 4,8 s après le
saut. Épisode : premier calage 4,0 s, total 49 s, 195 requêtes. Ce chemin reste
celui des fichiers dont l'index n'a pas les durées.
