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
    auto: 'Extraits, puis analyse complète si une coupure est détectée ou si le résultat est peu fiable',
    samples: 'Analyse rapide : 3 extraits (début, milieu, fin), élargis si besoin',
    window: 'Analyse des premières minutes seulement',
    full: 'Analyse complète : lit tout le fichier, gère les coupures',
};

export const DEFAULT_SERVICE_URL = 'http://127.0.0.1:11488';

type StoredSettings = {
    serviceUrl?: string,
    mode?: AlassMode,
    sampleMinutes?: number,
    windowMinutes?: number,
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
    };
};

export const saveMode = (mode: AlassMode) => {
    try {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...read(), mode }));
    } catch {
        // Storage can be unavailable; the mode then lasts for this session only.
    }
};
