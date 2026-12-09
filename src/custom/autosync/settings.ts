// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.

export type AlassMode = 'auto' | 'samples' | 'window' | 'full';

export const MODES: AlassMode[] = ['auto', 'samples', 'window', 'full'];

export const MODE_LABELS: Record<AlassMode, string> = {
    auto: 'Auto',
    samples: '3 extraits',
    window: 'Début',
    full: 'Complet',
};

export const MODE_TITLES: Record<AlassMode, string> = {
    auto: 'Calage sur la scène en cours, puis la suite du film et le début ; analyse complète seulement si le résultat reste peu fiable',
    samples: 'Analyse rapide : 3 extraits (début, milieu, fin), élargis si besoin',
    window: 'Analyse des premières minutes seulement',
    full: 'Analyse complète : lit tout le fichier, gère les coupures',
};

export const DEFAULT_SERVICE_URL = 'http://127.0.0.1:11488';
// A partial result is applied only if the final one is not ready this long after the click.
export const DEFAULT_INTERIM_DELAY_MS = 3000;
// Meilleur FR: French candidates tested per search (the service caps it at 10).
export const DEFAULT_BEST_MAX = 5;
export const BEST_MAX_LIMIT = 10;

type StoredSettings = {
    serviceUrl?: string,
    mode?: AlassMode,
    sampleMinutes?: number,
    windowMinutes?: number,
    interimDelayMs?: number,
    // Meilleur FR when a video loads (only if the reference has Matroska timings).
    bestAuto?: boolean,
    bestMax?: number,
};

const STORAGE_KEY = 'autosyncAlass';

const read = (): StoredSettings => {
    try {
        const value = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? '{}');
        return value && typeof value === 'object' ? value : {};
    } catch {
        return {};
    }
};

export const loadSettings = () => {
    const stored = read();
    return {
        serviceUrl: (typeof stored.serviceUrl === 'string' && stored.serviceUrl) || DEFAULT_SERVICE_URL,
        mode: stored.mode && MODES.includes(stored.mode) ? stored.mode : 'auto' as AlassMode,
        sampleMinutes: typeof stored.sampleMinutes === 'number' ? stored.sampleMinutes : undefined,
        windowMinutes: typeof stored.windowMinutes === 'number' ? stored.windowMinutes : undefined,
        interimDelayMs: typeof stored.interimDelayMs === 'number' && stored.interimDelayMs >= 0 ? stored.interimDelayMs : DEFAULT_INTERIM_DELAY_MS,
        bestAuto: stored.bestAuto !== false,
        bestMax: typeof stored.bestMax === 'number' && stored.bestMax >= 1 ? Math.min(BEST_MAX_LIMIT, Math.round(stored.bestMax)) : DEFAULT_BEST_MAX,
    };
};

export const saveMode = (mode: AlassMode) => {
    try {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...read(), mode }));
    } catch {
        // Storage can be unavailable; the mode then lasts for this session only.
    }
};

export const saveBestSettings = (changes: { bestAuto?: boolean, bestMax?: number }) => {
    try {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...read(), ...changes }));
    } catch {
        // Storage can be unavailable: the change lasts for this session only.
    }
};
