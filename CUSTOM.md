# Modifications propres à ce fork

Ce fork de [Stremio/stremio-web](https://github.com/Stremio/stremio-web) ajoute une
synchronisation des sous-titres indépendante ("Synchro auto (alass)"), appuyée sur
un service local. Il ne touche ni à l'Auto Sync de Stremio ni aux contrôles
Supporter.

La branche `autosync` est rebasée chaque jour sur `upstream/development`.

## Fichiers propres au fork

- `CUSTOM.md`
- `.github/workflows/autosync-release.yml` : rebase quotidien, build et release `latest`.
- `tests/autosyncSession.test.js` : partiel puis final (voir `syncSession.ts`).
- `tests/autosyncUiLog.test.js` : journal des événements de l'UI (voir `uiLog.ts`).
- `autosync-service/` : service Python local (ffmpeg + alass). Voir son README.
  Il contient aussi le launcher Windows (`autosync/launcher.py`, `winsys.py`,
  `uiupdate.py`, `uiserver.py`) : un seul processus Python sert le service et
  l'UI, puis ouvre la coquille officielle sur `http://local.strem.io/`.
- `launcher/` : installation (`install.ps1`, dans `%LOCALAPPDATA%\StremioAutosync`),
  mise à jour du service (`update-service.ps1`), désinstallation
  (`uninstall.ps1`). Voir `launcher/README.md`.
- `src/custom/autosync/` : UI et client web.
  - `useAlassSync.ts` : hook qui enveloppe les props du menu sous-titres et ajoute `alassSync`. Il envoie la position de lecture au service (au départ, à chaque saut, toutes les 15 s) et applique les résultats intermédiaires du calage progressif (« partiel N ») si le final n'est pas prêt après `interimDelayMs` (3 s), et masque dans le menu les entrées « synchro auto » remplacées par une plus récente (une par sous-titre d'origine). Il enveloppe aussi `onExtraSubtitlesTrackSelected` et `onSubtitlesTrackSelected` pour repérer les choix faits à la main dans le menu : seuls ceux-là empêchent la sélection du résultat.
  - `syncSession.ts` : la logique, sans React, de ce qui est ajouté, sélectionné et listé (le final remplace toujours le partiel, un partiel arrivé après la fin du job est ignoré). Testée par `tests/autosyncSession.test.js` (le test transpile le TypeScript avec le `typescript` du projet, sans config jest).
  - `AlassSync.tsx`, `AlassSync.less` : bouton "Synchro auto (alass)" et sélecteur de mode.
  - `client.ts` : appels au service (`/health` avec contrôle de `apiVersion`, `/sync`, `/jobs`, `/jobs/<id>/position`, `/ui-log`), lecture du sous-titre candidat.
  - `uiLog.ts` : journal des événements de synchro de l'UI (clic, partiel reçu/appliqué/ignoré, final reçu/appliqué/non sélectionné, piste sélectionnée, choix manuel, saut pendant le calcul, erreur, annulation), avec l'id du job et l'heure. Envoyé par lots (500 ms ou 20 événements) à `POST /ui-log`, que le service écrit dans `service.log`. Jamais d'URL ni de texte de sous-titre : des types, des nombres et nos propres messages, URL masquées. Un échec d'envoi est ignoré.
  - `srtTiming.ts` : compare les horodatages de chaque nouveau résultat à ceux du dernier appliqué (pas de rechargement s'ils sont identiques à 50 ms près).
  - `resolveVideo.ts` : recalcule l'URL réellement lue par le player (stremio-video ne l'expose pas).
  - `settings.ts` : URL du service, mode et `interimDelayMs`, dans `localStorage` (clé `autosyncAlass`).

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
