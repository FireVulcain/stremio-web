# Modifications propres à ce fork

Ce fork de [Stremio/stremio-web](https://github.com/Stremio/stremio-web) ajoute une
synchronisation des sous-titres indépendante ("Synchro auto (alass)"), appuyée sur
un service local. Il ne touche ni à l'Auto Sync de Stremio ni aux contrôles
Supporter.

La branche `autosync` est rebasée chaque jour sur `upstream/development`.

## Fichiers propres au fork

- `CUSTOM.md`
- `autosync-service/` : service Python local (ffmpeg + alass). Voir son README.
- `src/custom/autosync/` : UI et client web.
  - `useAlassSync.ts` : hook qui enveloppe les props du menu sous-titres et ajoute `alassSync`.
  - `AlassSync.tsx`, `AlassSync.less` : bouton "Synchro auto (alass)" et sélecteur de mode.
  - `client.ts` : appels au service (`/health`, `/sync`, `/jobs`), lecture du sous-titre candidat.
  - `resolveVideo.ts` : recalcule l'URL réellement lue par le player (stremio-video ne l'expose pas).
  - `settings.ts` : URL du service et mode, dans `localStorage` (clé `autosyncAlass`).

## Points d'accroche dans les fichiers d'upstream

Liste courte, à tenir à jour : ces lignes sont les seules sources possibles de
conflit au rebase. Chacune porte le commentaire `fork: alass sync, see CUSTOM.md`.

### `src/routes/Player/Player.js` (3 lignes)

1. Import : `const { useAlassSync } = require('stremio/custom/autosync');`
2. Dans la déstructuration du résultat de `useSubtitles(...)` :
   `subtitlesMenuProps: baseSubtitlesMenuProps,` (au lieu de `subtitlesMenuProps,`)
3. Juste après l'appel `useSubtitles(...)` :
   `const subtitlesMenuProps = useAlassSync({ player, video, streamingServer, menuProps: baseSubtitlesMenuProps });`

Les deux `{...subtitlesMenuProps}` existants (panneau et bottom sheet) ne changent pas.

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
