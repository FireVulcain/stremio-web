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
   Précision attendue : environ 150 ms de biais (début des voix, amorce AAC),
   contre quelques ms avec une piste texte. Le choix de la piste compte : un
   doublage ou une voix off décalée donne un sous-titre calé sur elle.

Le résultat est un SRT servi sur `/result/<clé>.srt`.

## Modes

| Mode | Référence lue | alass | Usage |
| --- | --- | --- | --- |
| `auto` (défaut) | comme `samples`, puis toute la piste si une coupure apparaît ou si les extraits sont peu fiables | selon l'étape | usage courant |
| `samples` | 3 fenêtres de 2 min à 5 %, 48 % et 85 % de la vidéo, élargies à 4 min si besoin | sans coupures, détection du framerate | analyse rapide seule |
| `window` | les 15 premières minutes | sans coupures, détection du framerate | flux où le seek ne marche pas |
| `full` | toute la piste | avec coupures | montages différents ; lit tout le fichier |

Les extraits de 2 min ne sont élargis à 4 min que si une fenêtre a moins de 8
répliques de référence (ou moins de 25 en tout). Si les fenêtres donnent des
décalages différents de plus de 400 ms avec assez de répliques chacune (coupure
probable), ou si les répliques correspondent mal, `auto` passe directement à
l'analyse complète. Elle n'est pas lancée d'office si le fichier dépasse
`auto_full_max_bytes` (8 Go par défaut) : le toast la propose avec la taille à
lire. Chaque étape s'affiche dans un toast.

Les répliques de plus de 15 s (génériques de release, panneaux) sont exclues du
calage : alass les prendrait pour de la parole. Elles reçoivent la correction de
leur voisine.

En modes `samples` et `window`, la référence ne couvre que les fenêtres, mais le
candidat est complet : alass trouve un seul décalage et un seul ratio pour tout le
fichier et les applique directement.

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
