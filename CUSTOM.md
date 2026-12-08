# Modifications propres à ce fork

Ce fork de [Stremio/stremio-web](https://github.com/Stremio/stremio-web) ajoute une
synchronisation des sous-titres indépendante ("Synchro auto (alass)"), appuyée sur
un service local. Il ne touche ni à l'Auto Sync de Stremio ni aux contrôles
Supporter.

La branche `autosync` est rebasée chaque jour sur `upstream/development`.

## Fichiers propres au fork

- `CUSTOM.md`
- `autosync-service/` : service Python local (ffmpeg + alass). Voir son README.
- `src/custom/autosync/` : UI et client web (étape 2).

## Points d'accroche dans les fichiers d'upstream

Liste courte, à tenir à jour : ces lignes sont les seules sources possibles de
conflit au rebase.

(aucun pour l'instant, ajoutés à l'étape 2)
