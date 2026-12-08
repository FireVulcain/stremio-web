// Fork addition: D and S step the speed by 0.1, with an indicator. See CUSTOM.md.
//
// Shortcut `persoSpeed` in shortcuts.json: combo 0 is S (slower), combo 1 is D
// (faster). The provider already ignores keys typed in a text field.

import { useCallback, useEffect, useRef, useState } from 'react';
import { useShortcut } from 'stremio/common';
import { stepSpeed } from './speed';

type VideoLike = {
    state: { playbackSpeed: number | null },
    setPlaybackSpeed: (speed: number) => void,
};

export const OSD_DURATION_MS = 2000;

// A speed just asked for stands in for mpv's until mpv reports it, so that
// quick presses add up instead of all starting from the same value.
const PENDING_MS = 400;

const KEY_CODES = ['KeyS', 'KeyD'];

const usePersoSpeedKeys = (video: VideoLike, enabled: boolean) => {
    const [osdSpeed, setOsdSpeed] = useState<number | null>(null);
    const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
    const pending = useRef<{ speed: number, at: number } | null>(null);
    // The key whose press was taken here. A repeat of any other is ignored:
    // holding Shift+D (details) and letting go of Shift first keeps D
    // repeating without Shift, which must not start changing the speed.
    const armed = useRef<string | null>(null);

    const realSpeed = video.state.playbackSpeed;
    const { setPlaybackSpeed } = video;

    useEffect(() => {
        const onKeyUp = (event: KeyboardEvent) => {
            if (event.code === armed.current) armed.current = null;
        };
        const onBlur = () => {
            armed.current = null;
        };
        window.addEventListener('keyup', onKeyUp);
        window.addEventListener('blur', onBlur);
        return () => {
            window.removeEventListener('keyup', onKeyUp);
            window.removeEventListener('blur', onBlur);
        };
    }, []);

    useEffect(() => () => {
        timer.current && clearTimeout(timer.current);
    }, []);

    const onShortcut = useCallback((combo: number, _key: string, repeat: boolean) => {
        const code = KEY_CODES[combo];
        if (repeat && armed.current !== code) return;
        armed.current = code;
        if (realSpeed === null) return;

        const now = Date.now();
        const base = pending.current !== null && now - pending.current.at < PENDING_MS ? pending.current.speed : realSpeed;
        const speed = stepSpeed(base, combo === 0 ? -1 : 1);
        pending.current = { speed, at: now };
        setPlaybackSpeed(speed);

        setOsdSpeed(speed);
        timer.current && clearTimeout(timer.current);
        timer.current = setTimeout(() => setOsdSpeed(null), OSD_DURATION_MS);
    }, [realSpeed, setPlaybackSpeed]);

    useShortcut('persoSpeed', onShortcut, enabled);

    return {
        shown: osdSpeed !== null,
        speed: osdSpeed,
    };
};

export default usePersoSpeedKeys;
