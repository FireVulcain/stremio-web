// Fork addition: D/S and [/] step the speed by 0.1, with an indicator. See CUSTOM.md.
//
// Shortcut `persoSpeed`, added by forkShortcuts (src/custom/features.ts) in
// place of upstream's `speed` ([ and ], 0.25 steps): even combos slow down
// (S, [), odd ones speed up (D, ]). The provider already ignores keys typed in
// a text field. Feature "shortcuts" off: the shortcut does not exist, nothing
// is listened to and the indicator never shows.

import { useCallback, useEffect, useRef, useState } from 'react';
import { useShortcut } from 'stremio/common';
import { stepSpeed } from './speed';
import { isFeatureEnabled, PERSO_SPEED_SHORTCUT } from '../features';
import { useFeatureState } from '../useFeatures';

type VideoLike = {
    state: { playbackSpeed: number | null },
    setPlaybackSpeed: (speed: number) => void,
};

export const OSD_DURATION_MS = 2000;

// A speed just asked for stands in for mpv's until mpv reports it, so that
// quick presses add up instead of all starting from the same value.
const PENDING_MS = 400;

const usePersoSpeedKeys = (video: VideoLike, enabled: boolean) => {
    const featureOn = isFeatureEnabled('shortcuts', useFeatureState());
    const [osdSpeed, setOsdSpeed] = useState<number | null>(null);
    const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
    const pending = useRef<{ speed: number, at: number } | null>(null);
    // The combo whose press was taken here, until any key is released. A
    // repeat of anything else is ignored: holding Shift+D (details) and
    // letting go of Shift first keeps D repeating without Shift, which must
    // not start changing the speed.
    const armed = useRef<number | null>(null);

    const realSpeed = video.state.playbackSpeed;
    const { setPlaybackSpeed } = video;

    useEffect(() => {
        if (!featureOn) return undefined;
        const disarm = () => {
            armed.current = null;
        };
        window.addEventListener('keyup', disarm);
        window.addEventListener('blur', disarm);
        return () => {
            window.removeEventListener('keyup', disarm);
            window.removeEventListener('blur', disarm);
        };
    }, [featureOn]);

    useEffect(() => () => {
        timer.current && clearTimeout(timer.current);
    }, []);

    const onShortcut = useCallback((combo: number, _key: string, repeat: boolean) => {
        if (repeat && armed.current !== combo) return;
        armed.current = combo;
        if (realSpeed === null) return;

        const now = Date.now();
        const base = pending.current !== null && now - pending.current.at < PENDING_MS ? pending.current.speed : realSpeed;
        const speed = stepSpeed(base, combo % 2 === 0 ? -1 : 1);
        pending.current = { speed, at: now };
        setPlaybackSpeed(speed);

        setOsdSpeed(speed);
        timer.current && clearTimeout(timer.current);
        timer.current = setTimeout(() => setOsdSpeed(null), OSD_DURATION_MS);
    }, [realSpeed, setPlaybackSpeed]);

    useShortcut(PERSO_SPEED_SHORTCUT, onShortcut, enabled && featureOn);

    return {
        shown: featureOn && osdSpeed !== null,
        speed: featureOn ? osdSpeed : null,
    };
};

export default usePersoSpeedKeys;
