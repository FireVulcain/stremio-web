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
| `auto` (défaut) | comme `samples`, puis toute la piste si une coupure apparaît ou si les extraits sont peu fiables (voir le garde-fou ci-dessous) ; en repli audio, toute la piste d'emblée | selon l'étape | usage courant |
| `samples` | 3 fenêtres de 2 min à 5 %, 48 % et 85 % de la vidéo, élargies à 4 min si besoin | sans coupures, détection du framerate | analyse rapide seule |
| `window` | les 15 premières minutes | sans coupures, détection du framerate | flux où le seek ne marche pas |
| `full` | toute la piste | avec coupures | montages différents ; lit tout le fichier |

Les extraits de 2 min ne sont élargis à 4 min que si une fenêtre a moins de 8
répliques de référence (ou moins de 25 en tout). Si les fenêtres donnent des
décalages différents de plus de 400 ms avec assez de répliques chacune (coupure
probable), ou si les répliques correspondent mal, `auto` passe directement à
l'analyse complète. Garde-fou :
- fichier de moins de `auto_full_max_bytes` (8 Go par défaut) : analyse complète ;
- au-delà, si la piste de référence est indexée dans les Cues d'un fichier
  distant (debrid), c'est la durée estimée de la lecture ciblée qui décide :
  analyse complète si elle est sous `auto_full_max_targeted_s` (600 s, soit
  10 min), sinon correction par zones. Le rapport donne la décision et
  l'estimation (`autoFull`) ;
- sinon (piste non indexée, torrent, repli audio) : pas d'analyse complète
  d'office, le toast la propose avec la taille à lire (ou la durée estimée).

**Pendant un long calcul.** Un toast de progression donne l'étape et, quand le
service la connaît, le temps restant estimé (lecture ciblée : mesuré au fil des
requêtes ; ffmpeg : taille / débit). Il est remplacé au changement d'étape ou au
plus toutes les 10 s. Avant l'analyse complète d'`auto`, le résultat obtenu
jusque-là (zones si la lecture ciblée est possible, sinon les extraits) est
appliqué tout de suite comme résultat provisoire (toast « provisoire »). À la fin,
le résultat définitif le remplace sans couper la lecture, avec le délai manuel à
0 ; s'il est identique au provisoire à 50 ms près sur chaque réplique, la piste
n'est pas rechargée. Si un autre sous-titre a été choisi entre-temps, le
définitif est ajouté sans être sélectionné.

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
blocs voulus, environ 1 Kio chacun, au lieu de toute la vidéo de la fenêtre :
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
Mo) par seconde, attente exponentielle sur erreur ou coupure (et `Retry-After`
respecté), puis retour à ffmpeg si le serveur refuse (statut 403, Range ignoré,
erreurs répétées). User-Agent `autosync-service/<version>`, aucune rotation de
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

## Installation et lancement (Windows)

```powershell
powershell -ExecutionPolicy Bypass -File autosync-service\scripts\install.ps1
```

```powershell
powershell -ExecutionPolicy Bypass -File autosync-service\scripts\run.ps1
```

`install.ps1` crée `.venv`, installe les dépendances Python et télécharge alass
v2.0.0 (empreinte SHA-256 vérifiée) dans `bin/`. ffmpeg et ffprobe doivent être
dans le PATH (`winget install Gyan.FFmpeg`).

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

- `GET /health` renvoie `{ok, version, missing, defaultMode, running}`.
- `POST /sync` avec
  ```json
  {
    "video": {"url": "...", "streamUrl": "...", "streamingServerUrl": "http://127.0.0.1:11470", "key": "..."},
    "subtitle": {"url": "..."} ou {"bodyBase64": "...", "name": "fichier.srt"} ou {"body": "..."},
    "mode": "samples",
    "options": {"sampleMinutes": 4, "samplePositions": [0.05, 0.48, 0.85], "windowMinutes": 15},
    "audio": {"ordinal": 1, "lang": "kor", "label": "Original"}
  }
  ```
  renvoie un job : `{jobId, status, step}`.
- `GET /jobs/<jobId>` renvoie `{status: queued|running|done|error, step, error?, result?}`.
  `result` contient `summary` (texte du toast), `srtUrl` et le `report` complet.
- `GET /result/<clé>.srt` renvoie le sous-titre corrigé.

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
`auto_full_max_targeted_s` (600).

## Cache et logs

`data/references/` garde la référence extraite par (vidéo, mode, fenêtres) : essayer
un autre sous-titre sur la même vidéo saute ffmpeg. `data/results/` garde les
résultats par (référence, contenu du sous-titre). Les logs vont dans la console et
dans `data/logs/service.log`, une ligne par étape avec sa durée.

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
la connexion, plafond de débit, et retour à ffmpeg avec le même résultat.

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
