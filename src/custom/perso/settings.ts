// Fork addition: the "Autosync / perso" settings, kept in localStorage. See CUSTOM.md.

export type VideoScale = 'contain' | 'cover' | 'fill';

export const VIDEO_SCALES: VideoScale[] = ['contain', 'cover', 'fill'];

// Labels already translated by Stremio, the same as the player's zoom button.
export const VIDEO_SCALE_LABELS: Record<VideoScale, string> = {
    contain: 'PLAYER_SCALE_FIT',
    cover: 'PLAYER_SCALE_CROP',
    fill: 'PLAYER_SCALE_STRETCH',
};

// "cover" is mpv's `panscan=1.0`: the picture fills the screen, edges cropped.
export const DEFAULT_VIDEO_SCALE: VideoScale = 'cover';

type StoredSettings = {
    videoScale?: VideoScale,
};

const STORAGE_KEY = 'autosyncPerso';

type SettingsStorage = Pick<Storage, 'getItem' | 'setItem'>;

const localStore = (): SettingsStorage | null => {
    try {
        return window.localStorage;
    } catch {
        return null;
    }
};

const read = (storage: SettingsStorage | null): StoredSettings => {
    try {
        const value = JSON.parse(storage?.getItem(STORAGE_KEY) ?? '{}');
        return value && typeof value === 'object' ? value : {};
    } catch {
        return {};
    }
};

export const loadSettings = (storage: SettingsStorage | null = localStore()) => {
    const stored = read(storage);
    return {
        videoScale: stored.videoScale && VIDEO_SCALES.includes(stored.videoScale) ? stored.videoScale : DEFAULT_VIDEO_SCALE,
    };
};

export const saveVideoScale = (videoScale: VideoScale, storage: SettingsStorage | null = localStore()) => {
    try {
        storage?.setItem(STORAGE_KEY, JSON.stringify({ ...read(storage), videoScale }));
    } catch {
        // Storage can be unavailable; streams then keep the default zoom.
    }
};

// The zoom of a stream that has none of its own (the player's V button stores
// one per stream).
export const defaultVideoScale = (): VideoScale => loadSettings().videoScale;
