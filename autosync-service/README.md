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
5. **Fallback** (étape 4 du projet, pas encore fait) : sans piste texte, la
   référence vient de l'audio (détection de voix).

Le résultat est un SRT servi sur `/result/<clé>.srt`.

## Modes

| Mode | Référence lue | alass | Usage |
| --- | --- | --- | --- |
| `samples` (défaut) | 3 fenêtres de 4 min à 5 %, 48 % et 85 % de la vidéo, avec seek | sans coupures, détection du framerate | meilleur compromis données/précision sur les flux distants |
| `window` | les 15 premières minutes | sans coupures, détection du framerate | flux où le seek ne marche pas |
| `full` | toute la piste | avec coupures | montages différents ; lit tout le fichier |

En modes `samples` et `window`, la référence ne couvre que les fenêtres, mais le
candidat est complet : alass trouve un seul décalage et un seul ratio pour tout le
fichier et les applique directement.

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
`--no-cache`, `-o SORTIE.srt`.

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
    "options": {"sampleMinutes": 4, "samplePositions": [0.05, 0.48, 0.85], "windowMinutes": 15}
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
anglais) et trois candidats : décalage constant, timing 25 fps, et une coupure. Le
second lance chaque cas dans chaque mode et compare au résultat attendu.
`tests\serve_media.py` sert un dossier en HTTP avec support des Range, pour tester
comme un flux distant.
