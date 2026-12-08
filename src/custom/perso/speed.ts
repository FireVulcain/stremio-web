// Fork addition: playback speed helpers, without React. See CUSTOM.md.

export const MIN_SPEED = 0.5;
export const MAX_SPEED = 3;
export const SPEED_STEP = 0.1;

// Two decimals: enough for any speed set here or in mpv.conf, and it removes
// the float noise of repeated 0.1 steps (1.4 + 0.1 = 1.5000000000000002).
export const roundSpeed = (speed: number) => Math.round(speed * 100) / 100;

// The speed menu's presets, next to its "Défaut" button.
export const PRESETS: number[] = [1, 1.25, 1.5, 2];

export const isValidSpeed = (value: unknown): value is number =>
    typeof value === 'number' && Number.isFinite(value) && value > 0;

export const sameSpeed = (a: number | null, b: number | null) =>
    a !== null && b !== null && Math.abs(a - b) < 0.001;

// One step up or down from the given speed, kept within the menu's range.
export const stepSpeed = (speed: number, direction: 1 | -1) =>
    Math.min(MAX_SPEED, Math.max(MIN_SPEED, roundSpeed(speed + direction * SPEED_STEP)));

// "1,5" / "1,0" / "1,25": French decimal comma, at least one decimal.
export const formatSpeed = (speed: number) =>
    roundSpeed(speed).toLocaleString('fr-FR', { minimumFractionDigits: 1, maximumFractionDigits: 2 });

// "1" / "1,25": the same without a trailing ",0", for preset labels.
export const formatRate = (speed: number) =>
    roundSpeed(speed).toLocaleString('fr-FR', { minimumFractionDigits: 0, maximumFractionDigits: 2 });

// The speed every video starts at: mpv's own speed when this shell session
// began, that is the `speed=` line of mpv.conf (or 1 without one). It is the
// first speed mpv reports to the page, kept in sessionStorage so that a reload
// of the page, after the speed was changed by hand, still knows it. A restart
// of the shell starts a new session, and so reads mpv.conf again.
const DEFAULT_SPEED_KEY = 'autosyncPersoMpvSpeed';

type SpeedStorage = Pick<Storage, 'getItem' | 'setItem'>;

export const readDefaultSpeed = (storage: SpeedStorage | null): number | null => {
    try {
        const value = Number(storage?.getItem(DEFAULT_SPEED_KEY));
        return isValidSpeed(value) ? value : null;
    } catch {
        return null;
    }
};

// Keeps the first speed reported in the session, ignores the later ones.
export const captureDefaultSpeed = (storage: SpeedStorage | null, speed: number) => {
    if (!isValidSpeed(speed) || readDefaultSpeed(storage) !== null) return;
    try {
        storage?.setItem(DEFAULT_SPEED_KEY, String(speed));
    } catch {
        // Storage can be unavailable; the start speed is then left to mpv.
    }
};

export const sessionStore = (): SpeedStorage | null => {
    try {
        return window.sessionStorage;
    } catch {
        return null;
    }
};
