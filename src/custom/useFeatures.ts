// Fork addition: the feature switches in React. See CUSTOM.md ("Fonctionnalités").

import { useEffect, useMemo, useSyncExternalStore } from 'react';
import { featureState, featureSummary, forkShortcuts, isFeatureEnabled, subscribeFeatures } from './features';
import type { FeatureState } from './features';
import { sendUiEvents } from './autosync/client';
import { loadSettings } from './autosync/settings';
import { UiLog } from './autosync/uiLog';

// For upstream files that read a switch outside React (Player.js).
export { isFeatureEnabled };

// The switches, kept up to date when one changes (Settings page).
export const useFeatureState = (): FeatureState => useSyncExternalStore(subscribeFeatures, featureState, featureState);

// The shortcuts of shortcuts.json as the fork changes them (feature "shortcuts").
export const useForkShortcuts = <G extends Parameters<typeof forkShortcuts>[0][number]>(groups: G[]): G[] => {
    const state = useFeatureState();
    return useMemo(() => forkShortcuts(groups, state), [groups, state]);
};

// The switches when the player starts, in the service log ("features") and the
// console, so that the logs tell what was on when a problem happened. Nothing
// goes to the service when the UI log itself is off.
export const useFeatureLog = () => {
    useEffect(() => {
        const summary = featureSummary();
        // eslint-disable-next-line no-console
        console.info('[fork] fonctionnalités', summary);
        if (!isFeatureEnabled('uiLog')) return;
        const log = new UiLog((events) => sendUiEvents(loadSettings().serviceUrl, events));
        log.run().log('features', summary);
        log.flush();
    }, []);
};
