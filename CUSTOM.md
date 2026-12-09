# Modifications propres à ce fork

Ce fork de [Stremio/stremio-web](https://github.com/Stremio/stremio-web) ajoute une
synchronisation des sous-titres indépendante ("Synchro auto (alass)"), appuyée sur
un service local. Il ne touche ni à l'Auto Sync de Stremio ni aux contrôles
Supporter.

Il ajoute aussi des réglages perso du lecteur de la coquille (mpv) : vitesse
qui suit mpv et démarre à celle de `mpv.conf`, menu vitesse au pas de 0,1,
raccourcis D/S et [/] à ±0,1, zoom « Recadré » par défaut, et le choix
automatique de la piste audio (jamais de doublage russe ou ukrainien). Voir
« Chantier perso » et « Chantier perso 2 » plus bas.

La branche `autosync` est rebasée chaque jour sur `upstream/development`.

## Fichiers propres au fork

- `CUSTOM.md`
- `.github/workflows/autosync-release.yml` : rebase quotidien, build et release `latest`.
- `tests/autosyncSession.test.js` : partiel puis final (voir `syncSession.ts`).
- `tests/autosyncBest.test.js` : Meilleur FR, choix et ordre des candidats FR, déclenchement automatique (voir `bestFr.ts`).
- `tests/autosyncSources.test.js` : tiroir des sources, repérage des sources, marqueurs Real-Debrid, titre sans URL, changement de source en cours, sous-titre équivalent (voir `sourceSwitch.ts`).
- `tests/autosyncThumbs.test.js` : miniatures de la barre de lecture, grille, mémoire de la page, torrents, quand demander une miniature, réglages (voir `thumbLogic.ts`).
- `tests/autosyncUiLog.test.js` : journal des événements de l'UI (voir `uiLog.ts`).
- `tests/autosyncPerso.test.js` : vitesse (pas, bornes, arrondi, format, raccourcis du menu, vitesse de départ), réglages perso et choix de la piste audio, dont une piste russe étiquetée « und » au titre en cyrillique (voir `src/custom/perso/`).
- `autosync-service/` : service Python local (ffmpeg + alass). Voir son README.
  Il contient aussi le launcher Windows (`autosync/launcher.py`, `winsys.py`,
  `uiupdate.py`, `uiserver.py`) : un seul processus Python sert le service et
  l'UI, puis ouvre la coquille officielle sur `http://local.strem.io/`.
- `launcher/` : installation (`install.ps1`, dans `%LOCALAPPDATA%\StremioAutosync`),
  mise à jour du service (`update-service.ps1`), désinstallation
  (`uninstall.ps1`). Voir `launcher/README.md`.
- `src/custom/autosync/` : UI et client web.
  - `useAlassSync.ts` : hook qui enveloppe les props du menu sous-titres et ajoute `alassSync`. Il envoie la position de lecture au service (au départ, à chaque saut, toutes les 15 s) et applique les résultats intermédiaires du calage progressif (« partiel N ») si le final n'est pas prêt après `interimDelayMs` (3 s), et masque dans le menu les entrées « synchro auto » remplacées par une plus récente (une par sous-titre d'origine). Il enveloppe aussi `onExtraSubtitlesTrackSelected` et `onSubtitlesTrackSelected` pour repérer les choix faits à la main dans le menu : seuls ceux-là empêchent la sélection du résultat.
  - `bestFr.ts` : Meilleur FR sans React : quelles pistes des addons sont des candidats FR et dans quel ordre (OpenSubtitles d'abord, puis l'ordre du menu ; jamais nos pistes, un fichier glissé ou une piste intégrée), et quand la recherche automatique peut partir (liste stable depuis 4 s, 20 s au plus). Voir « Chantier Meilleur FR ».
  - `syncSession.ts` : la logique, sans React, de ce qui est ajouté, sélectionné et listé (le final remplace toujours le partiel, un partiel arrivé après la fin du job est ignoré). Testée par `tests/autosyncSession.test.js` (le test transpile le TypeScript avec le `typescript` du projet, sans config jest).
  - `AlassSync.tsx`, `AlassSync.less` : bouton « Meilleur FR » (plein, sur sa ligne), puis bouton "Synchro auto (alass)" et sélecteur de mode.
  - `client.ts` : appels au service (`/health` avec contrôle de `apiVersion`, `/sync`, `/jobs`, `/jobs/<id>/position`, `/best`, `/ui-log`), lecture du sous-titre candidat.
  - `uiLog.ts` : journal des événements de synchro de l'UI (clic, partiel reçu/appliqué/ignoré, final reçu/appliqué/non sélectionné, piste sélectionnée, choix manuel, saut pendant le calcul, erreur, annulation), avec l'id du job et l'heure, plus l'événement perso `audio-selected` (piste audio choisie), ceux de Meilleur FR (`best-start`, `best-skipped`, `best-candidate`, `best-chosen`, `best-error`) ceux du tiroir des sources (`sources-open`, `source-chosen`, `source-loaded`, `source-failed`, `source-subtitles`) et ceux des miniatures (`thumbs-index`, `thumb-requested`, `thumb-cache`, `thumb-extracted`, `thumb-cancelled`, `thumb-paused`, `thumb-refused`, `thumb-budget`, `thumb-unavailable`). Envoyé par lots (500 ms ou 20 événements) à `POST /ui-log`, que le service écrit dans `service.log`. Jamais d'URL ni de texte de sous-titre : des types, des nombres et nos propres messages, URL masquées. Un échec d'envoi est ignoré.
  - `srtTiming.ts` : compare les horodatages de chaque nouveau résultat à ceux du dernier appliqué (pas de rechargement s'ils sont identiques à 50 ms près).
  - `resolveVideo.ts` : recalcule l'URL réellement lue par le player (stremio-video ne l'expose pas).
  - `settings.ts` : URL du service, mode, `interimDelayMs`, `bestAuto` (Meilleur FR au chargement, oui) et `bestMax` (candidats testés, 5, 10 au plus), dans `localStorage` (clé `autosyncAlass`).
- `src/custom/thumbs/` : miniatures de la barre de lecture (voir « Chantier miniatures »).
  - `thumbLogic.ts` : sans React : position sur la grille, mémoire des miniatures de la page, torrents, quand une nouvelle miniature peut être demandée.
  - `ThumbController.ts` : les miniatures d'une vidéo face au service : index demandé au chargement, une demande à la fois (la nouvelle annule l'ancienne), rien pendant le chargement du lecteur ni pendant la pause après un refus, journal.
  - `useSeekThumbnails.ts` : le contrôleur de la vidéo en cours (`null` si les miniatures sont désactivées).
  - `SeekThumbnail.tsx`, `SeekThumbnail.less` : l'aperçu dans l'infobulle de temps de la barre, demandé après `delayMs` d'arrêt du curseur, emplacement d'attente pendant l'extraction.
- `src/custom/sources/` : tiroir des sources du lecteur (voir « Chantier tiroir des sources »).
  - `sourceSwitch.ts` : sans React : quelle source est laquelle (URL, sinon torrent et fichier), cache Real-Debrid d'après les marqueurs des addons (`[RD+]`, `[RD download]`, `⚡`, `⏳`...), titre d'une ligne sans URL pour le journal, et le changement de source en cours (`switchStore` : position, vitesse, zoom, sous-titre), gardé hors de React parce que le lecteur se recharge au changement de route.
  - `useSources.ts` : liste des sources (modèle MetaDetails du core, comme la page de l'épisode, relu tel quel s'il est déjà chargé pour cette vidéo, jamais déchargé ici), sélection, position de reprise, fin du changement, échec.
  - `SourcesLayer.tsx`, `SourcesLayer.less` : le tiroir (style du tiroir des épisodes), la confirmation des sources pas en cache, et l'invite affichée après un changement (bouton « Meilleur FR » ou « Resynchroniser »).
- `src/custom/perso/` : réglages perso du lecteur (voir « Chantier perso »).
  - `usePersoVideo.ts` : enveloppe le résultat de `useVideo()`. `state.playbackSpeed` devient la dernière vitesse annoncée par mpv (événements `mpv-prop-change` de la coquille). À chaque chargement d'un fichier par mpv (`mpv-event-video-ready` avec `ready: false`, ou nouveau `path`), envoie la vitesse de départ et le zoom du flux (ou le zoom par défaut).
  - `speed.ts` : bornes (0,5 à 3) et pas (0,1), arrondi, formats « 1,5 » et « 1,25 »/« 1 », raccourcis du menu (1, 1,25, 1,5, 2), vitesse de départ (première vitesse annoncée par mpv dans la session de la coquille, gardée en `sessionStorage`, clé `autosyncPersoMpvSpeed`).
  - `usePersoSpeedKeys.ts` : raccourci `persoSpeed` (S et [ = -0,1, D et ] = +0,1) et état de l'indicateur (2 s).
  - `SpeedOsd.tsx`, `SpeedOsd.less` : indicateur « Vitesse 1,5x ».
  - `SpeedMenu.tsx`, `SpeedMenu.less` : menu vitesse, mêmes props que celui d'upstream. De haut en bas : la vitesse entre deux boutons − et + (±0,1, dans le style du `Stepper` du menu sous-titres), le curseur (0,5 à 3, pas de 0,1), une ligne 1x, 1,25x, 1,5x, 2x et « Défaut 1,4x » (vitesse de départ relevée, mise en avant quand elle est active, absente tant qu'elle n'est pas connue).
  - `settings.ts` : zoom par défaut (`contain`, `cover`, `fill` ; `cover` par défaut), miniatures (activées, 300 ms, grille de 20 s, 300 requêtes par vidéo, torrents non) et règles audio (choix automatique, langues exclues, langues préférées, marqueurs de doublage russe) dans `localStorage` (clé `autosyncPerso`).
  - `PersoSettings.tsx`, `PersoSettings.less` : groupe « Autosync / perso » de Paramètres > Lecteur (zoom par défaut, vitesse de départ relevée, Meilleur FR automatique et nombre de candidats, piste audio automatique et ses trois listes, miniatures et leurs quatre réglages).
  - `audioSelect.ts` : choix de la piste audio, sans React (voir « Chantier perso 2 »).
  - `usePersoAudio.ts` : applique ce choix à chaque chargement, une fois, après celui de Stremio.
  - `persoLog.ts` : le journal de l'UI (`uiLog.ts`) pour les événements perso.

## Points d'accroche dans les fichiers d'upstream

Liste courte, à tenir à jour : ces lignes sont les seules sources possibles de
conflit au rebase. Chacune porte le commentaire `fork: alass sync, see CUSTOM.md`
ou `fork: perso, see CUSTOM.md` (sauf `shortcuts.json`, où le JSON n'en permet pas).

### `src/routes/Player/Player.js` : synchro alass (3 lignes)

1. Import : `const { useAlassSync } = require('stremio/custom/autosync');`
2. Dans la déstructuration du résultat de `useSubtitles(...)` :
   `subtitlesMenuProps: baseSubtitlesMenuProps,` (au lieu de `subtitlesMenuProps,`)
3. Juste après l'appel `useSubtitles(...)` :
   `const subtitlesMenuProps = useAlassSync({ player, video, streamingServer, menuProps: baseSubtitlesMenuProps });`

Les deux `{...subtitlesMenuProps}` existants (panneau et bottom sheet) ne changent pas.

### `src/routes/Player/Player.js` : perso (9 lignes)

1. À la place de `const SpeedMenu = require('./SpeedMenu');` :
   `const { SpeedMenu } = require('stremio/custom/perso');`
2. Import, après celui de l'alass :
   `const { usePersoVideo, usePersoAudio, usePersoSpeedKeys, SpeedOsd } = require('stremio/custom/perso');`
3. `const video = usePersoVideo(useVideo(), player.streamState?.videoScale);`
   (au lieu de `const video = useVideo();`)
3b. Juste après : `usePersoAudio(video, settings);` (`settings` = `useSettings()`,
   déclaré plus haut).
4. Dans `onPlaybackSpeedChanged`, la ligne `streamStateChanged({ playbackSpeed: speed });`
   est remplacée par un commentaire : la vitesse n'est plus gardée dans l'état du flux.
5. L'effet qui appliquait `player.streamState?.playbackSpeed` au chargement
   (8 lignes, juste après celui de `setMediaTitle`) est remplacé par un commentaire.
6. Juste après `useShortcut('speed', ...)` :
   `const persoSpeedOsd = usePersoSpeedKeys(video, !menusOpen);`
7. `<Indicator ... disabled={subtitlesMenuOpen || speedMenuOpen || persoSpeedOsd.shown} />`
   (l'indicateur d'upstream se tait pendant le nôtre).
8. Juste après `<Indicator ... />` :
   `<SpeedOsd className={classnames(styles['layer'], styles['indicator-layer'])} {...persoSpeedOsd} />`

L'effet d'upstream qui applique `videoScale` reste : il part trop tôt dans la
coquille (voir plus bas), `usePersoVideo` repasse derrière.

### `src/routes/Player/Player.js` : tiroir des sources (9 lignes)

Commentaire `fork: sources drawer, see CUSTOM.md`.

1. Import, après celui de l'alass :
   `const { useSources, SourcesLayer } = require('stremio/custom/sources');`
2. Après `useBinaryState` du tiroir des épisodes :
   `const [sourcesOpen, , closeSources, toggleSources] = useBinaryState(false);`
3. `menusOpen` : `|| sourcesOpen` dans l'expression et `sourcesOpen` dans les dépendances.
4. `closeMenus` : `closeSources();`.
5. Juste après `useAlassSync(...)` :
   `const sources = useSources({ open: sourcesOpen, close: closeSources, player, video, urlParams, alass: subtitlesMenuProps.alassSync, streamStateChanged });`
6. `onError` : `sources.noteError(error);` en première ligne après le `console.error`
   (et `sources.noteError` dans ses dépendances).
7. `onContainerMouseDown` : `if (!event.nativeEvent.sourcesClosePrevented) { closeSources(); }`.
8. `video.load(...)` : `time: sources.resumeTime(<l'expression d'upstream>)` (la
   position de l'ancienne source pendant un changement, sinon celle d'upstream).
9. `<ControlBar ... onToggleSources={isEpg ? undefined : toggleSources} />`, et juste
   avant la `Transition` du menu sous-titres :
   `<SourcesLayer {...sources.layer} drawerClassName={...side-drawer-layer} promptClassName={...menu-layer} />`

### `src/routes/Player/ControlBar/ControlBar.js` : tiroir des sources (4 changements)

1. Prop `onToggleSources` dans la déstructuration.
2. `onSourcesButtonMouseDown` (pose `sourcesClosePrevented`).
3. Bouton « Sources » (icône `channels-outline`) juste avant le bouton du zoom,
   seulement si `onToggleSources` est donné.
4. `propTypes` : `onToggleSources: PropTypes.func,`

### Miniatures de la barre de lecture (8 lignes)

Commentaire `fork: seek-bar thumbnails, see CUSTOM.md`.

`src/routes/Player/Player.js` :

1. Import, après celui du tiroir des sources :
   `const { useSeekThumbnails } = require('stremio/custom/thumbs');`
2. Juste avant `useSources(...)` :
   `const seekThumbnails = useSeekThumbnails({ player, video, streamingServer });`
3. `<ControlBar ... seekThumbnails={isEpg ? null : seekThumbnails} />`

`src/routes/Player/ControlBar/ControlBar.js` :

4. Prop `seekThumbnails` dans la déstructuration, passée à `<SeekBar seekThumbnails={seekThumbnails} />`,
   et `seekThumbnails: PropTypes.object` dans les `propTypes` (3 lignes).

`src/routes/Player/ControlBar/SeekBar/SeekBar.js` :

5. Import : `const { SeekThumbnail } = require('stremio/custom/thumbs');`
6. Prop `seekThumbnails` dans la déstructuration.
7. Première ligne de l'infobulle de temps (`seek-tooltip`) :
   `{!live ? <SeekThumbnail controller={seekThumbnails} time={hover.time} /> : null}`
8. `propTypes` : `seekThumbnails: PropTypes.object,`

### `src/routes/Settings/Player/Player.tsx` (2 lignes)

1. Import : `import { PersoSettings } from 'stremio/custom/perso';`
2. Dernier enfant du `React.Fragment`, après le groupe « Avancé » : `<PersoSettings />`

### `src/common/Shortcuts/shortcuts.json` (4 changements)

1. `subtitlesMenu` : `[["J"]]` (au lieu de `[["S"]]`).
2. `statisticsMenu` (maintien « détails ») : `[["Shift", "D"]]` (au lieu de `[["D"]]`).
   Le relâchement dans `onKeyUp` de Player.js teste toujours `KeyD`/`D` : rien à changer.
3. Entrée `speed` d'upstream (`[` et `]`, ±0,25) supprimée : son
   `useShortcut('speed', ...)` reste dans Player.js mais ne se déclenche plus.
4. À sa place, `persoSpeed`, libellé `Vitesse -0,1 / +0,1`,
   `[["S"], ["D"], ["["], ["]"]]` (l'ordre compte : combo pair = plus lent).

`infoMenu` reste sur I.

### `src/routes/Player/SubtitlesMenu/SubtitlesMenu.js` (4 lignes)

1. Import : `const { AlassSync } = require('stremio/custom/autosync');`
2. Mise en page compacte, juste après la `div` `sync-row` :
   `{props.alassSync ? <AlassSync {...props.alassSync} compact /> : null}`
3. Mise en page desktop, dans `settings-list`, juste avant `{delayStepper}` :
   `{props.alassSync ? <AlassSync {...props.alassSync} /> : null}`
4. `propTypes` : `alassSync: PropTypes.object,`

## En cas de conflit au rebase

Réappliquer les lignes ci-dessus à la main. Si upstream renomme `useSubtitles`,
`subtitlesMenuProps`, `onExtraSubtitlesTrackSelected`,
`onExtraSubtitlesDelayChanged` ou `extraSubtitlesTracks`, adapter
`src/custom/autosync/useAlassSync.ts`.

Pour le perso : si upstream change les props de `SpeedMenu`, l'`Indicator`, le
nom d'un raccourci (`speed`, `subtitlesMenu`, `statisticsMenu`) ou les
événements de la coquille (`mpv-prop-change`, `mpv-event-video-ready`),
adapter `src/custom/perso/`. Si upstream supprime de lui-même l'effet qui
applique `playbackSpeed`, le point 5 disparaît. Si upstream change `useAudio.ts`
(ordre de ses effets, `selectTrack`, `streamState.audioTrack`) ou les réglages
`audioLanguage`/`secondaryAudioLanguage`, relire « Interaction avec Stremio »
du chantier perso 2.

## Action quotidienne (`autosync-release.yml`)

Chaque jour à 04:17 UTC, ou à la main (Actions, "Autosync release", Run workflow,
option "Publier même si rien n'a changé") :

1. **build** (lecture seule) : rebase de `autosync` sur `upstream/development`.
   En cas de conflit, le run échoue et rien n'est poussé ni publié. Si l'arbre
   obtenu est celui de la release en place, le run s'arrête là. Sinon :
   `pnpm install`, `pnpm build`, `pnpm test`, `pnpm lint`, tests unitaires du
   service, puis `webui.zip` (contenu de `build/`) et `version.json`
   (`version`, `commit`, `tree`, `upstream`, `sha256` du zip,
   `serviceApiVersion` : l'API du service dont cette UI a besoin, `builtAt`, `run`).
2. **publish** (écriture, sans exécuter de code de dépendance) : push forcé de la
   branche rebasée (`--force-with-lease` sur l'ancienne tête), attestation de
   provenance (`actions/attest-build-provenance`) de `webui.zip` et
   `version.json`, puis remplacement de la release `latest` avec ces deux fichiers
   et le bundle d'attestation `attestation.sigstore.json`.

Vérification d'un téléchargement :

```powershell
gh attestation verify webui.zip --repo FireVulcain/stremio-web
```

À faire une fois sur le fork (réglages GitHub) :

- Actions activées sur le fork (onglet Actions, accepter l'activation des workflows).
- `autosync` comme branche par défaut : les workflows planifiés ne partent que de
  la branche par défaut.
- Désactiver "GitHub Pages Cleanup" (planifié chaque semaine, il échoue sans
  branche `gh-pages`). "Build" et "Publish GitHub Pages" ne partent que sur
  `development` et ne gênent pas ; "Release" n'est pas déclenché par les releases
  créées par l'Action.
- Si le push de la branche rebasée est refusé (GITHUB_TOKEN ne peut pas pousser
  des commits qui modifient `.github/workflows`), créer un token fine-grained
  limité à ce dépôt, permissions Contents et Workflows en écriture, et l'ajouter
  en secret `AUTOSYNC_PUSH_TOKEN`.

Après un rebase par l'Action, la branche locale `autosync` a divergé : la
remettre à niveau avec `git fetch origin` puis `git rebase origin/autosync` (ou
`git reset --hard origin/autosync` s'il n'y a rien de local).

## Chantier perso : vitesse, raccourcis, zoom (décembre 2026)

Résumé pour reprendre sans contexte. Code dans `src/custom/perso/`, points
d'accroche listés plus haut, tests dans `tests/autosyncPerso.test.js`.

### Demandé

1. L'UI (menu vitesse, `playbackSpeed`) montre toujours la vitesse réelle de mpv,
   y compris celle de `mpv.conf` (`speed=1.40`), jamais 1x par erreur.
2. Menu vitesse au pas de 0,1 de 0,5 à 3. Première version (grille de 26
   boutons) jugée peu lisible au test ; refaite : valeur entre − et +,
   curseur, une ligne 1x, 1,25x, 1,5x, 2x, « Défaut 1,4x ». `[` et `]` alignés
   sur ±0,1.
3. D = +0,1, S = -0,1 à partir de la vitesse réelle, indicateur « Vitesse 1,5x »
   pendant 2 s, rien dans un champ texte. Sous-titres sur J, I reste le panneau
   d'infos, le maintien « détails » passe sur Maj+D.
4. Comme mpv : chaque vidéo démarre à la vitesse de `mpv.conf` ; une vitesse
   changée à la main n'est pas reprise à la vidéo ou l'épisode suivant.
   Pas de vitesse par défaut à coder.
5. Zoom « Recadré » (`cover`, panscan 1.0) par défaut, réglable dans un groupe
   « Autosync / perso » stocké en local.

### Ce qu'il faut savoir de ShellVideo (stremio-video 0.3.0)

- `unload` (au début de chaque chargement) remet sa copie de la vitesse à 1
  sans l'annoncer, envoie `panscan 0.0` et annonce `videoScale: contain`.
- `load` envoie, juste après `loadfile`, `speed` = sa copie : la vitesse que mpv
  a annoncée à la création de l'instance (1,4 au premier film), puis 1 pour les
  suivants (instance réutilisée).
- Le `stream` que voient les effets du Player vient de `withStreamingServer`,
  annoncé dès le début du chargement, avant la conversion du flux et avant que
  ShellVideo charge le fichier. Ce que le Player règle à ce moment-là
  (`videoScale`, `playbackSpeed`) est ignoré (ShellVideo n'a pas encore de flux)
  ou écrasé ensuite par l'`unload`/`load` de ShellVideo. C'est pour ça que
  `panscan=1.0` de `mpv.conf` et le zoom de l'état du flux ne tenaient pas.
- La coquille (shell-ng 5.0.29) envoie `mpv-event-video-ready` `{loadId, ready:
  false}` à chaque `stop`/`loadfile` reçu, et `mpv-prop-change` pour `path`.
  Ils arrivent après le lot envoyé par ShellVideo : c'est là que
  `usePersoVideo` envoie vitesse et zoom, qui passent donc en dernier.
- La coquille ne laisse passer que certaines propriétés : `sub-ass-force-margins`
  et `audio-spdif` envoyés par Stremio sont refusés ; pas de `show-text`.

### Vitesse de départ

Première vitesse annoncée par mpv à la page dans la session de la coquille
(réponse à l'observation de `speed` à la création de ShellVideo, avant toute
commande), gardée en `sessionStorage` : elle survit à un rechargement de la
page, elle est relue à chaque redémarrage de Stremio. Après une modification
de `mpv.conf`, redémarrer Stremio. Elle est affichée dans Paramètres > Lecteur >
« Autosync / perso ».

### `mpv.conf` de l'utilisateur face à Stremio (relevé du 2026-12-08)

La coquille crée mpv avec ses réglages (hwdec, vo, gpu-context, scale...), puis
charge le fichier choisi dans Paramètres > Appareil > mpv config, puis force
`keep-open=no` et `loop-file=no`. Ensuite, ShellVideo envoie ses propriétés à
chaque chargement.

- S'applique : `video-sync=display-resample`, `interpolation`,
  `tscale=oversample`, `sub-border-size`, `sub-shadow-*`, `sub-border-style`,
  `sub-use-margins`, `sub-ass-use-margins`, `sub-ass-force-margins` (Stremio ne
  peut pas le changer), `demuxer-mkv-subtitle-preroll`, `sub-fix-timing`,
  `volume-max=200` (mais le curseur de Stremio s'arrête à 100), `sub-font-size`
  (multiplié par la taille de sous-titres de Stremio, `sub-scale`).
- Remplacé par Stremio à chaque chargement : `hwdec` (réglage Décodage
  matériel), `sub-ass-override` (`no` ou `strip` selon « Style ASS »),
  `sub-color`, `sub-back-color`, `sub-border-color`, `sub-pos` (réglages de
  sous-titres de Stremio), `slang` (Stremio envoie `sid no` et choisit
  lui-même la piste).
- Remplacé avant ce chantier, réglé par le fork maintenant : `speed` (1,4 au
  premier film seulement), `panscan` (remis à 0 à chaque chargement).
- Sans effet : `geometry`, `autofit-*` (mpv est incrusté dans la fenêtre),
  `sub-auto`, `sub-file-paths`, `use-filedir-conf` (flux HTTP, pas de fichier
  local), OSD de mpv (`osd-*` : Stremio a ses propres indicateurs),
  probablement `cursor-autohide`. `input.conf`, `scripts`, `script-opts` du
  dossier mpv ne sont pas chargés : la coquille ne charge que le fichier choisi.
- À surveiller : `save-position-on-quit` (et `watch_later`). mpv pourrait
  reprendre un flux là où il l'a quitté alors que Stremio gère lui-même la
  reprise. À retirer si un épisode démarre ailleurs que prévu.

### Limites connues

- À chaque chargement, l'indicateur d'upstream peut afficher le zoom
  (« Ajuster » de l'`unload`, puis celui appliqué).
- Hors coquille (navigateur), rien ne change : ni vitesse de départ ni zoom
  par défaut appliqués par le fork.

### Tester en local

Le launcher installé (`%LOCALAPPDATA%\StremioAutosync`) remplace toute UI locale
par la release `latest` au démarrage : un build local se teste avec le service
du dépôt, qui sert aussi l'UI. Fermer d'abord Stremio Autosync (ports 80 et
11488 libres, ne jamais tuer le launcher installé sans demander), puis :

```powershell
pnpm build
$env:AUTOSYNC_UI_ROOT = "$PWD\build"
autosync-service\scripts\run.ps1
```

Dans un autre terminal, la coquille officielle sur cette UI (variable pour ce
processus seulement) :

```powershell
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = '--unsafely-treat-insecure-origin-as-secure=http://local.strem.io'
& "$env:LOCALAPPDATA\Programs\Stremio\stremio-shell-ng.exe" --webui-url=http://local.strem.io/
```

### État

Commits sur `autosync` (un par point). Premier test dans la coquille réussi le
2026-12-08 : vitesse suivie, D/S, J, I, Maj+D, zoom recadré, vitesse de départ
sur la vidéo suivante. Menu vitesse refait ensuite, second test réussi, poussé ;
Action lancée à la main : release `6.2.0-autosync.20261208.3`, installée par le
launcher.

## Chantier perso 2 : piste audio automatique (décembre 2026)

Résumé pour reprendre sans contexte. Code dans `src/custom/perso/`
(`audioSelect.ts`, `usePersoAudio.ts`, `persoLog.ts`, réglages dans
`settings.ts` et `PersoSettings.tsx`), un point d'accroche (Player.js, point
3b), tests dans `tests/autosyncPerso.test.js`.

### Demandé

À chaque chargement d'une vidéo, choisir la piste audio :

1. Liste noire réglable (par défaut `rus`, `ukr`) : jamais une piste de ces langues.
2. Liste de préférences réglable (vide par défaut) : la première langue de la
   liste présente l'emporte.
3. Sinon la première piste hors liste noire.
4. Toutes en liste noire : le choix de Stremio reste, un message le signale.
5. Une piste sans langue (« und ») ou à la langue douteuse compte comme russe si
   son titre contient du cyrillique ou un marqueur de doublage russe (MVO, DVO,
   AVO, Дубляж, Многоголосый...). Liste de marqueurs réglable.
6. Un changement de piste à la main est respecté pour la vidéo en cours, et
   n'est pas repris à la suivante.
7. Au même moment que la vitesse et le zoom.
8. Réglages dans Paramètres > Lecteur > « Autosync / perso », stockés en local ;
   chaque choix écrit dans le journal de l'UI.

### Ordre de choix (`chooseAudioTrack`)

1. Aucune piste audio : rien (`no-tracks`).
2. Toutes exclues : rien, message « Piste audio » (`all-blacklisted`).
3. Première langue préférée présente, dans l'ordre de la liste (`preferred`).
4. Ajout au cahier des charges : la langue audio de Stremio (Paramètres >
   Lecteur > Audio, puis la seconde), pour que ce réglage garde un sens
   (`stremio-language`). À retirer de `chooseAudioTrack` si on n'en veut pas.
5. Première piste hors liste noire, dans l'ordre de mpv (`first-allowed`).

Une langue exclue ne passe jamais, même préférée ou choisie dans Stremio.
Langues normalisées avec `langs` (comme `src/common/languages.ts`) : `ru`,
`RUS`, `Russian`, `ru-RU` donnent `rus` ; `fre`/`fra`/`fr` la même. Un code qui
n'est pas une langue (`und`, `mul`, `zxx`, `qaa`-`qtz`, un nom de codec...) est
« douteux » : la langue vient alors du titre. Lettres propres à l'ukrainien
(і, ї, є, ґ) : `ukr` ; autre cyrillique ou marqueur (mot entier, casse
ignorée) : `rus` ; sinon piste autorisée. Une vraie langue n'est jamais remise
en cause par le titre (`eng` « Английский » reste anglais).

### Pistes lues brutes

ShellVideo construit ses pistes depuis la `track-list` de mpv mais met
`lang: 'TrackN'` et un libellé vide quand la langue manque : le titre est
perdu. `usePersoAudio` lit donc la `track-list` brute dans les événements
`mpv-prop-change` de la coquille. L'id Stremio d'une piste est `EMBEDDED_` +
l'id mpv ; `setAudioTrack` envoie `aid`.

### Moment du choix

Même déclencheur que la vitesse et le zoom : `mpv-event-video-ready`
(`ready: false`) arme le choix (ou un nouveau `path` pour une coquille sans cet
événement). Le choix se fait sur la première `track-list` contenant de l'audio
qui suit, une seule fois par chargement.

### Interaction avec Stremio (`useAudio.ts`)

- Stremio choisit aussi, sur les mêmes pistes : la piste gardée dans l'état du
  flux (`streamState.audioTrack`, que le core reporte à l'épisode suivant),
  sinon `audioLanguage`, sinon `secondaryAudioLanguage`. Il retient la piste
  appliquée et ne la renvoie pas tant qu'elle ne change pas.
- ShellVideo annonce ses pistes en synchrone dans le même événement
  `track-list`. L'effet de Stremio et celui du fork tombent donc dans le même
  rendu ; le fork envoie son choix dans un `setTimeout(0)`, après celui de
  Stremio, et gagne. Quand mpv annonce le nouvel `aid`, Stremio retrouve la
  même piste qu'avant et ne renvoie rien.
- Choix à la main (menu audio) : `selectTrack` de Stremio verrouille son choix
  automatique jusqu'au flux suivant et écrit `streamState.audioTrack`. Le fork
  ne choisit qu'une fois par chargement : le choix à la main tient. À la vidéo
  suivante, Stremio réapplique la piste gardée puis le fork repasse derrière :
  rien n'est repris. Le fork n'écrit jamais l'état du flux.
- Interrupteur « Piste audio automatique » coupé : seul Stremio choisit, comme
  avant le fork.

### Journal

Événement `audio-selected` dans le journal de l'UI (`POST /ui-log`, écrit dans
`service.log`) : `reason`, `why` (en français), `chosen` (`2:jpn`), `language`,
`tracks` (`1:jpn Japanese | 2:rus? Многоголосый… [x]` : `?` = langue déduite du
titre, `[x]` = exclue), `count`, `blacklist`, `preferred`, `stremio`.
Ajouté à `EVENTS` dans `autosync-service/autosync/uilog.py` : le service
installé ne l'accepte qu'après `launcher\update-service.ps1` (sinon
l'événement est ignoré, rien ne casse ; le service du dépôt l'a tout de suite).

### Limites connues

- Hors coquille (navigateur), rien ne change.
- Au chargement, mpv peut changer deux fois de piste (Stremio puis le fork) :
  petit accroc audio possible à la première seconde.
- Une piste mal étiquetée avec une vraie langue (`eng` alors qu'elle est en
  russe) n'est pas détectée : le titre ne compte que pour une langue absente
  ou douteuse.
- Pistes audio ajoutées après le premier `track-list` (fichier externe) : pas
  de nouveau choix.

### État

Commits sur `autosync` (un par point). Test dans la coquille réussi le
2026-12-08 (dev local), poussé, Action lancée à la main. Pour le journal, le
service installé attend `launcher\update-service.ps1`.

## Chantier Meilleur FR (décembre 2026)

### Demandé

Un bouton « Meilleur FR » qui choisit ET synchronise le meilleur sous-titre FR
des addons en un clic, ou tout seul au chargement quand la référence est
indexée avec ses durées. Tous les candidats sur la même référence lue une
fois, classés sur la qualité après correction (correspondance, simplicité de
la correction, couverture, puis déjà calé et ordre de l'addon), arrêt anticipé
sur un candidat déjà calé. Le gagnant arrive sélectionné et déjà synchronisé ;
un choix manuel n'est jamais écrasé ; « Synchro auto » reste pour un FR choisi
à la main. Téléchargements limités et en cache, candidats et choix au journal.

### Comment

- Service : `POST /best` et `autosync/best.py` (détails, règles de score et
  mesures dans `autosync-service/README.md`, section « Meilleur FR »). API 3.
- UI : `bestFr.ts` (candidats, déclenchement), `useAlassSync.ts` (`runBest`,
  effet du déclenchement automatique, livraison), `AlassSync.tsx` (bouton),
  `PersoSettings.tsx` (réglages). Aucun nouveau point d'accroche dans les
  fichiers d'upstream : le bouton passe par `props.alassSync`, déjà rendu par
  `SubtitlesMenu.js`.
- Choix manuel : tout choix dans le menu (ou un clic sur « Synchro auto »)
  annule l'automatique pour la vidéo en cours ; pendant une recherche, il
  empêche la sélection du gagnant (ajouté quand même, toast qui le dit). La
  sélection faite par Stremio au chargement (langue préférée) ne passe pas par
  le menu : elle n'est pas un choix manuel et peut être remplacée.
- Gagnant déjà calé : la piste d'origine de l'addon est sélectionnée telle
  quelle. Sinon : piste « FR · meilleur FR (synchro auto) », rattachée à
  l'originale (resynchroniser repart de l'originale, une seule entrée par
  originale dans le menu).

### Limites connues

- L'automatique attend que la liste des FR soit stable 4 s : un addon très
  lent (plus de 20 s) n'est pas attendu.
- Repli audio : correspondance mesurée sur les débuts de son, moins nette
  qu'avec une piste texte ; au clic seulement.
- Le service installé ne connaît `/best` qu'après `launcher\update-service.ps1`
  (API 3 : l'UI le signale par un toast).

### État

2026-12-09 : tests (jest, service), build et service de dev ; test dans la
coquille à faire.

## Chantier tiroir des sources (décembre 2026)

### Demandé

Un bouton de la barre du lecteur ouvre un tiroir avec les sources du film ou
de l'épisode, comme sur la page de l'épisode (même ordre, mêmes libellés), la
source en cours mise en évidence, les sources pas en cache sur Real-Debrid
signalées et confirmées avant d'être choisies. Changement manuel uniquement, à
la même position, vitesse et zoom gardés, sélection audio automatique
appliquée, même élément de bibliothèque. Échec : toast, pas de bascule
automatique. Sous-titres : Meilleur FR relancé si un FR était affiché (sauf en
repli audio : invite avec un bouton), invite « Resynchroniser » pour une autre
langue. Journal UI.

### Comment

- **Liste.** Modèle `meta_details` du core avec les arguments de la page de
  l'épisode (`useDetails`), groupé par `useStreamsByAddon` (même ordre, mêmes
  noms d'addons). Si la page de l'épisode sous le lecteur l'a déjà chargé pour
  cette vidéo, il est relu tel quel : aucune requête. Sinon il est chargé une
  fois, à la première ouverture du tiroir (les addons sont interrogés comme sur
  la page de l'épisode). Aucune requête vers Real-Debrid : l'état du cache vient
  des marqueurs écrits par l'addon. Le modèle n'est jamais déchargé par le
  tiroir (la page de l'épisode peut encore s'en servir).
- **Pas en cache.** `[RD download]`, `[RD⬇️]`, `⏳ RD` : badge « Pas en cache
  RD », et un premier clic affiche l'avertissement (ajout du torrent au compte
  Real-Debrid, téléchargement chez eux) avec « Ajouter et lire » / « Annuler ».
  Une source sans marqueur connu n'est pas signalée.
- **Changement.** Par le lien lecteur de la source (le même que sur la page de
  l'épisode), en remplaçant l'entrée de l'historique : même type, id et vidéo,
  donc même élément de bibliothèque et même « Continuer à regarder ».
  `switchStore` garde la position (passée à `video.load`), la vitesse et le zoom
  (appliqués par `usePersoVideo` à chaque chargement de mpv pendant le
  changement ; le zoom est ensuite écrit dans l'état de la nouvelle source pour
  que V continue de marcher) et le sous-titre affiché. La piste audio
  automatique (`usePersoAudio`) s'applique au nouveau chargement comme à
  n'importe quel autre.
- **Échec.** Erreur critique de la nouvelle source : toast « Source en échec »
  avec le titre de la source et le message, le bouton Sources reste dans la
  barre. Rien n'est choisi à la place.
- **Sous-titres.** stremio-video vide ses pistes ajoutées au déchargement, et
  `useAlassSync` repart de zéro à chaque flux : aucune piste synchro auto de
  l'ancienne source ne reste proposée. Ensuite, selon le sous-titre affiché
  avant :
  - FR (addon, synchro auto, Meilleur FR ou piste intégrée) : Meilleur FR
    relancé tout seul (déclencheur `switch` du service, API 4), comme un clic,
    donc aussi sans index ; le service répond « non lancé » en repli audio, et
    l'invite propose alors le bouton « Meilleur FR » ;
  - autre langue (addon) : invite « Resynchroniser », qui sélectionne
    l'équivalent dans la nouvelle source (même fichier de l'addon, sinon même
    langue, addon et libellé) et lance Synchro auto dessus ; piste intégrée :
    rien (elle vient avec le nouveau fichier) ;
  - aucun : comme un nouveau chargement, sauf si ce choix était manuel (pas de
    Meilleur FR automatique par-dessus).
- **Journal.** `sources-open` (nombre de sources et d'addons, rang de la source
  en cours), `source-chosen` (rang, addon, titre sans URL, cache RD, position,
  vitesse, zoom, sous-titre), `source-loaded` (position demandée et atteinte,
  délai), `source-failed` (code), `source-subtitles` (Meilleur FR relancé,
  invite, resynchro), plus les `best-*` habituels avec `trigger=switch`.

### Limites connues

- L'état du cache ne se lit que dans les libellés des addons connus (Torrentio,
  Comet, MediaFusion et ceux qui écrivent `RD+`) : un autre addon n'a ni badge
  ni confirmation.
- Le service doit être en API 4 (`update-service.ps1`) : sinon l'UI affiche
  « service incompatible » et ni Synchro auto ni Meilleur FR ne partent.

### État

2026-12-09 : tests (jest, service), build et service de dev ; test dans la
coquille à faire.

## Chantier miniatures (décembre 2026)

### Demandé

Aperçu de l'image au survol de la barre de lecture, extrait par le service
local avec ffmpeg depuis l'URL du flux calculée par le fork, sans thumbfast
(la coquille ne charge pas les scripts mpv), sans API ni jeton Real-Debrid.
Étape 1 : preuve de concept et mesures sur 3 cas réels (validée). Étape 2 :
lecture ciblée uniquement (MKV avec sommaire, MP4 H.264/HEVC), pas de
miniature sans index ni de repli ffmpeg, index partagé avec la synchro et
préchargé au chargement de la vidéo, lecture de l'image clé bornée par la
suivante, 300 ms d'arrêt du curseur, grille de 20 s, cache disque plafonné,
une extraction à la fois avec annulation, pause pendant le chargement du
lecteur, arrêt sur refus avec backoff, budget par vidéo, torrents désactivés par
défaut, HDR vers SDR, réglage on/off, journal sans URL.

### Comment

- **Service** (`autosync-service/autosync/thumbs.py`, `mp4index.py`, voir son
  README, « Miniatures de la barre de lecture ») : index lu une fois (sommaire
  Matroska partagé avec la synchro, `moov` du MP4), puis une requête par
  miniature, l'image clé seule, décodée en local et réduite à 240 px.
  `/thumbs/prepare`, `/thumbs/frame`, `/thumbs/cancel`. API 5.
- **Lecture bornée.** MKV : le plus petit de 1,5 fois la plus grosse image clé
  déjà vue et de la distance jusqu'à l'image clé suivante du sommaire. La borne
  seule lirait toute la vidéo entre deux images clés (environ 8 Mo sur le remux
  4K d'après son débit moyen, 0,9 s entre deux images clés à 9 Mo/s, pour des
  images clés de 0,4 à 1 Mo) : elle sert de plafond, pas de taille.
- **UI.** `useSeekThumbnails` crée un contrôleur par vidéo si les miniatures
  sont activées, demande l'index quand la vidéo est chargée et suspend tout
  pendant le chargement du lecteur (`buffering` : la demande en cours est
  annulée, `thumb-paused`). `SeekThumbnail`, dans l'infobulle de temps de la
  barre : une miniature déjà vue s'affiche tout de suite ; sinon, elle n'est
  demandée qu'après `thumbsDelayMs` sans que la position de la grille change, et
  un emplacement d'attente (l'ancienne image floutée, un reflet animé) la
  remplace en attendant. Quand le curseur quitte la barre, la demande en cours
  est annulée côté UI et côté service.
- **Sans miniature** (fichier sans index, torrent sans autorisation, service
  absent ou incompatible) : l'infobulle montre le temps seul, comme avant.
  Budget atteint ou pause après un refus : seules les miniatures déjà vues
  s'affichent.
- **Réglages** (Paramètres > Lecteur > Autosync / perso) : miniatures oui/non,
  arrêt du curseur (300 ms), grille (20 s), requêtes par vidéo (300), torrents
  (non). Pris en compte à la vidéo suivante.
- **Journal.** `thumbs-index` (format, images clés, cache ou requêtes, octets,
  durée), `thumb-requested`, `thumb-cache` (page ou disque),
  `thumb-extracted` (requêtes, octets, durée), `thumb-cancelled` (curseur
  parti, déplacé, chargement du lecteur, ou abandon par le service),
  `thumb-paused`, `thumb-refused` (raison, délai), `thumb-budget`,
  `thumb-unavailable` (raison). Jamais d'URL.

### Limites connues

- Pas de miniature pour un MKV sans sommaire, un AVI, un MPEG-TS, ni un MP4 dans
  un autre codec que H.264 ou HEVC.
- La miniature est celle de l'image clé la plus proche de la position de la
  grille (à moins d'une seconde sur les MKV mesurés, quelques secondes sur un
  MP4 aux images clés espacées).
- Pendant un job de synchro ou de Meilleur FR, seules les miniatures déjà en
  cache sur le disque sont servies.
- Le service doit être en API 5 (`update-service.ps1`).

### État

2026-12-09 : étape 1 validée ; étape 2 validée dans Stremio Autosync,
publiée en 6.2.0-autosync.20261209.7. `update-service.ps1` met désormais aussi
l'UI à jour, pour qu'un changement d'API s'applique dès le lancement suivant.
