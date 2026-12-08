// Fork addition: perso events in the UI log of the autosync service. See CUSTOM.md.
//
// Same journal as the subtitle sync (autosync/uiLog.ts, POST /ui-log, written
// to service.log). A service that does not know an event drops it; nothing
// breaks.

import { UiLog } from '../autosync/uiLog';
import { sendUiEvents } from '../autosync/client';
import { loadSettings } from '../autosync/settings';

let uiLog: UiLog | null = null;

export const persoLog = () => {
    if (uiLog === null) {
        uiLog = new UiLog((events) => sendUiEvents(loadSettings().serviceUrl, events));
    }
    return uiLog;
};
