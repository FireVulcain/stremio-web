# Launcher Stremio Autosync (Windows)

Une entrée du menu Démarrer, « Stremio Autosync », qui ouvre la coquille
officielle de Stremio sur l'UI du fork, avec la synchro auto des sous-titres.
Le service démarre à ce moment-là et s'arrête quand Stremio se ferme : rien ne
tourne au démarrage de Windows. Windows seulement.

Pas de NO_CORS, pas de port de débogage, pas de proxy.

## Un seul processus Python

Le launcher est le service lui-même (`python -m autosync.launcher`, lancé par
`pythonw.exe`, sans console). Le même processus sert :

- le service de synchro sur 127.0.0.1:11488 ;
- l'UI web sur 127.0.0.1:80, pour le Host `local.strem.io` seulement
  (`autosync/uiserver.py` : pas de service worker, `index.html` en no-store).

Sous Windows, le `pythonw.exe` d'un venv lance l'interpréteur de base en
enfant : le Gestionnaire des tâches montre donc deux `pythonw.exe` pour une
seule instance. Seul l'enfant travaille.

## Démarrage, dans l'ordre

1. **Job Object.** Le processus entre dans un Job Windows avec
   `KILL_ON_JOB_CLOSE`. Ses enfants en héritent : la coquille, son streaming
   server, les WebView2, les ffmpeg et alass en cours. Tout s'arrête avec le
   launcher, même s'il est tué.
2. **Une seule instance.** Verrou exclusif sur `data\service.lock` (avec le PID).
   S'il est pris : message « déjà lancé », et rien d'autre.
3. **Coquille déjà ouverte** (`stremio-shell-ng.exe`, lancée sans la synchro) :
   question Oui/Non. Oui : elle est fermée (avec ses enfants), puis le
   démarrage continue. Non : rien n'est lancé.
4. **Stremio officiel au démarrage de Windows** (clés Run, dossier Démarrage) :
   question Oui/Non pour le désactiver, comme le fait le Gestionnaire des tâches
   (réversible dans l'onglet Applications de démarrage). Une réponse Non est
   retenue, la question ne revient pas. Une entrée commune à tous les
   utilisateurs est seulement signalée (il faut les droits administrateur).
5. **`local.strem.io`** doit résoudre vers 127.0.0.1 seulement. Sinon : message
   avec la ligne à ajouter au fichier hosts, et arrêt.
6. **Ports 80 et 11488** : ils doivent être libres. Sinon : message qui nomme le
   processus qui les tient (nom, PID, chemin ; « System (PID 4) » pour le
   service HTTP de Windows), et arrêt.
7. **Mise à jour de l'UI** depuis la release `latest` (voir plus bas). Jamais
   bloquante : en cas d'échec, la version installée reste.
8. **Compatibilité** : le launcher écrit dans le journal la version d'API dont
   l'UI a besoin (`serviceApiVersion` de `version.json`) et celle du service. Si
   elles diffèrent : une ligne d'erreur qui demande `update-service.ps1`, et
   l'UI affiche son toast « service incompatible ».
9. **Service et UI** démarrent dans le processus. S'ils n'écoutent pas (port pris
   entre-temps) : message et arrêt.
10. **Coquille** : `stremio-shell-ng.exe --webui-url=http://local.strem.io/`.
    `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--unsafely-treat-insecure-origin-as-secure=http://local.strem.io`
    est défini pour ce processus seulement, jamais en variable globale. Les
    autres variables `WEBVIEW2_*` héritées (un port de débogage, par exemple) et
    `NO_CORS` ne lui sont pas transmises. Si une variable globale
    `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` ouvre un port de débogage, le
    launcher le signale à chaque démarrage.
11. **Fermeture** : le launcher attend la fin réelle du processus de la coquille,
    pas celle de sa fenêtre (elle peut rester dans la zone de notification). Si
    la coquille passe la main à un autre `stremio-shell-ng.exe` du Job, il
    attend aussi celui-là. Ensuite il arrête le service et l'UI, vérifie que les
    ports sont fermés (sinon une erreur dans le journal), puis se termine : le
    Job arrête ce qui reste.

## Mise à jour de l'UI

Source : la release `latest` du fork, publiée par
`.github/workflows/autosync-release.yml` (`webui.zip`, `version.json`,
`attestation.sigstore.json`).

1. Lire `version.json`. Rien à faire si cette version est déjà installée.
2. Télécharger les deux autres fichiers dans un dossier temporaire neuf.
3. Comparer le SHA-256 de `webui.zip` à celui de `version.json`.
4. `gh attestation verify` sur `webui.zip` et `version.json`, avec le bundle,
   `--repo FireVulcain/stremio-web` et
   `--signer-workflow FireVulcain/stremio-web/.github/workflows/autosync-release.yml`.
   Pas besoin de compte GitHub connecté.
5. Extraire l'archive en refusant les chemins absolus, les `..` et les liens.
   Il faut un `index.html`.
6. Installer dans `webui\<version>\` et l'inscrire dans `webui\current.txt`.
   Les deux dernières versions sont gardées.

En cas d'échec :

- hors ligne ou erreur réseau : une ligne dans le journal seulement ;
- empreinte, attestation ou archive refusée, ou attestation absente : une ligne
  dans le journal et une notification Windows.

Dans les deux cas, la version installée reste utilisée.

Le journal a une ligne par vérification :

- `found in the release (commit …, built …)` : la version proposée ;
- `SHA-256 OK (…)` ou `SHA-256 KO: webui.zip is …, version.json says …` ;
- `attestation OK for webui.zip: workflow …, commit …, trigger …, run …` (puis
  pour `version.json`), ou `attestation KO for … : <raison>` ;
- à chaque démarrage, `web UI loaded: <version>, commit …, built …; verified at
  install …: SHA-256 OK (…), attestation OK (…)`, lu dans `verified.json` du
  dossier de la version. Une UI installée par un launcher plus ancien n'a pas ce
  fichier : la ligne le dit.

Deux commits différents peuvent apparaître :

- le commit attesté (`attestation OK … commit`) est celui de la branche au
  lancement de l'Action, avant son rebase sur upstream ;
- le commit de l'UI (`web UI loaded … commit`) est le commit rebasé, celui qui
  a été construit. Il vient de `version.json`, lui-même attesté.

## Le service se met à jour à la main

L'UI se met à jour seule à chaque démarrage, le service non. Pour le mettre à
jour : `update-service.ps1` (voir plus bas). La branche `autosync` est rebasée
chaque jour sur upstream et poussée en force : le script ne fait donc pas de
`git pull`. Il récupère la branche et y aligne `app\` (`git fetch` puis
`git reset --hard`), en refusant s'il y a des modifications locales dans `app\`.
Ensuite il réinstalle les dépendances épinglées
(`autosync-service\requirements.lock`, avec leurs empreintes).

## Fichiers

Tout est dans `%LOCALAPPDATA%\StremioAutosync\`, hors du dépôt de
développement :

| Chemin | Contenu |
| --- | --- |
| `app\` | clone partiel de la branche `autosync` (`autosync-service` et `launcher`) |
| `venv\` | Python et les dépendances épinglées |
| `bin\alass-cli.exe` | alass 2.0.0, empreinte SHA-256 vérifiée |
| `webui\<version>\`, `webui\current.txt` | UI vérifiée |
| `data\` | cache, résultats, `service.lock` |
| `logs\service.log` | journal du launcher, du service et de l'UI (rotation à 2 Mo, 3 anciens fichiers) |
| `config.json` | chemins de ffmpeg, ffprobe, gh et de la coquille ; réglages du service |
| `launcher-state.json` | réponses retenues (démarrage auto laissé actif) |

Raccourci : `Stremio Autosync` dans le menu Démarrer (et sur le Bureau avec
`-Desktop`). Il lance `venv\Scripts\pythonw.exe -m autosync.launcher --home
<dossier>`, avec l'icône de Stremio.

## Installation

Prérequis :

- Stremio installé (stremio.com), donc `stremio-shell-ng.exe` dans
  `%LOCALAPPDATA%\Programs\Stremio\` ;
- Python 3.11 ou plus (`winget install Python.Python.3.12`).

S'ils manquent, le script installe git, ffmpeg (`Gyan.FFmpeg`) et GitHub CLI
avec winget, qui demande alors d'accepter leurs conditions.

Depuis un PowerShell normal (pas en administrateur) :

```powershell
powershell -ExecutionPolicy Bypass -File launcher\install.ps1
```

Options : `-Desktop` (raccourci sur le Bureau aussi), `-InstallDir`, `-Repo`,
`-Branch`. Relancer le script répare une installation, en gardant
`config.json` et `data\`.

## Mise à jour du service

Stremio fermé :

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\StremioAutosync\app\launcher\update-service.ps1"
```

## Désinstallation

Stremio fermé :

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\StremioAutosync\app\launcher\uninstall.ps1"
```

Le script demande confirmation. Il supprime les raccourcis et le dossier
d'installation (`-KeepData` garde `data\` et `logs\`). Il ne touche ni à
Stremio, ni à Python, git, ffmpeg ou GitHub CLI, ni au fichier hosts.

## Code

- `autosync-service/autosync/launcher.py` : les étapes ci-dessus.
- `autosync-service/autosync/winsys.py` : Job Object, processus, propriétaire
  d'un port, boîtes de message, notification, entrées de démarrage (ctypes et
  winreg, sans dépendance).
- `autosync-service/autosync/uiupdate.py` : mise à jour de l'UI.
- `autosync-service/autosync/uiserver.py` : serveur de l'UI.
- `launcher/install.ps1`, `launcher/update-service.ps1`, `launcher/uninstall.ps1`.

## Tests

Depuis `autosync-service` :

```powershell
.venv\Scripts\python -m unittest tests.test_launcher tests.test_launcher_e2e
```

- `test_launcher` : environnement de la coquille, contrôle de la résolution, et
  mise à jour de l'UI sur une fausse release (empreinte fausse, attestation
  refusée ou absente, réseau coupé, noms de version piégés, archive avec `..`
  ou chemin absolu, deux versions gardées).
- `test_launcher_e2e` (Windows) : le vrai launcher avec une fausse coquille
  (`tests/fake_shell.py`), sur des ports libres pris au hasard. Il vérifie que
  la coquille reçoit le seul drapeau WebView2, sans NO_CORS, et trouve l'UI et
  le service. Il vérifie aussi :
  - qu'à la fermeture de la coquille, aucun port ne reste ouvert et aucun
    processus ne reste (un petit-enfant de la coquille compris) ;
  - que si le launcher est tué, le Job arrête la coquille et ses enfants ;
  - qu'un port déjà pris arrête tout avant le démarrage.

Vérification à la main, sur les vrais ports, une fois installé : lancer
Stremio Autosync, fermer Stremio (y compris depuis la zone de notification),
puis :

```powershell
Get-NetTCPConnection -State Listen -LocalPort 80,11488 -ErrorAction SilentlyContinue
```

Rien ne doit s'afficher.
