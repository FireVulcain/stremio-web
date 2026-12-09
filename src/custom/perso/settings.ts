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

// Audio track picked when a video loads (see audioSelect.ts).
export const DEFAULT_AUDIO_BLACKLIST = ['rus', 'ukr'];
export const DEFAULT_AUDIO_PREFERRED: string[] = [];
// Titles that mark a Russian dub, for tracks without a trusted language.
// Matched as whole words, any case. Cyrillic in a title already counts.
export const DEFAULT_AUDIO_MARKERS = ['MVO', 'DVO', 'AVO', 'Rus', 'Russian', 'Дубляж', 'Многоголосый', 'Двухголосый', 'Одноголосый', 'Закадровый'];

// Seek-bar thumbnails (src/custom/thumbs): on/off, cursor stop before an
// extraction, grid of the positions, request budget per video, torrents.
export const DEFAULT_THUMBS_DELAY_MS = 300;
export const THUMBS_DELAY_RANGE: [number, number] = [100, 2000];
export const DEFAULT_THUMBS_GRID_S = 20;
export const THUMBS_GRID_RANGE: [number, number] = [5, 120];
export const DEFAULT_THUMBS_BUDGET = 300;
export const THUMBS_BUDGET_RANGE: [number, number] = [20, 2000];

type StoredSettings = {
    thumbsEnabled?: boolean,
    thumbsDelayMs?: number,
    thumbsGridS?: number,
    thumbsBudget?: number,
    thumbsTorrents?: boolean,
    videoScale?: VideoScale,
    audioAuto?: boolean,
    audioBlacklist?: string[],
    audioPreferred?: string[],
    audioMarkers?: string[],
};

export type PersoSettings = {
    thumbsEnabled: boolean,
    thumbsDelayMs: number,
    thumbsGridS: number,
    thumbsBudget: number,
    thumbsTorrents: boolean,
    videoScale: VideoScale,
    audioAuto: boolean,
    audioBlacklist: string[],
    audioPreferred: string[],
    audioMarkers: string[],
};

export const clampInt = (value: unknown, [min, max]: [number, number], fallback: number) => (
    typeof value === 'number' && Number.isFinite(value) ? Math.min(max, Math.max(min, Math.round(value))) : fallback
);

const stringList = (value: unknown, fallback: string[]) => (
    Array.isArray(value) && value.every((item) => typeof item === 'string') ? value : fallback
);

// "rus, ukr ; jpn" -> ["rus", "ukr", "jpn"]: what the settings fields accept.
export const parseList = (text: string) => {
    const list: string[] = [];
    for (const item of text.split(/[,;\n]/)) {
        const value = item.trim();
        if (value.length > 0 && !list.includes(value)) list.push(value);
    }
    return list;
};

export const formatList = (list: string[]) => list.join(', ');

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

export const loadSettings = (storage: SettingsStorage | null = localStore()): PersoSettings => {
    const stored = read(storage);
    return {
        thumbsEnabled: typeof stored.thumbsEnabled === 'boolean' ? stored.thumbsEnabled : true,
        thumbsDelayMs: clampInt(stored.thumbsDelayMs, THUMBS_DELAY_RANGE, DEFAULT_THUMBS_DELAY_MS),
        thumbsGridS: clampInt(stored.thumbsGridS, THUMBS_GRID_RANGE, DEFAULT_THUMBS_GRID_S),
        thumbsBudget: clampInt(stored.thumbsBudget, THUMBS_BUDGET_RANGE, DEFAULT_THUMBS_BUDGET),
        thumbsTorrents: stored.thumbsTorrents === true,
        videoScale: stored.videoScale && VIDEO_SCALES.includes(stored.videoScale) ? stored.videoScale : DEFAULT_VIDEO_SCALE,
        audioAuto: typeof stored.audioAuto === 'boolean' ? stored.audioAuto : true,
        audioBlacklist: stringList(stored.audioBlacklist, DEFAULT_AUDIO_BLACKLIST),
        audioPreferred: stringList(stored.audioPreferred, DEFAULT_AUDIO_PREFERRED),
        audioMarkers: stringList(stored.audioMarkers, DEFAULT_AUDIO_MARKERS),
    };
};

export const saveSettings = (changes: Partial<PersoSettings>, storage: SettingsStorage | null = localStore()) => {
    try {
        storage?.setItem(STORAGE_KEY, JSON.stringify({ ...read(storage), ...changes }));
    } catch {
        // Storage can be unavailable; the defaults then apply.
    }
};

export const saveVideoScale = (videoScale: VideoScale, storage: SettingsStorage | null = localStore()) => {
    saveSettings({ videoScale }, storage);
};

// The zoom of a stream that has none of its own (the player's V button stores
// one per stream).
export const defaultVideoScale = (): VideoScale => loadSettings().videoScale;
