// Fork addition: the registry of the fork's features and their switches. See
// CUSTOM.md ("Fonctionnalités").
//
// Every feature the fork adds to Stremio is listed here, with a switch in
// Settings > Player > Autosync / perso. The fork's code reads its switches from
// here only (isFeatureEnabled, or useFeatureState in React). A feature turned
// off gives back Stremio's own behaviour: no effect in the player, no call to
// the service. "Tout désactiver" turns them all off at once, to tell in one
// click whether a problem comes from the fork or from Stremio.
//
// Rule: every new feature gets an entry here and a switch, and CUSTOM.md's
// "Fonctionnalités" section follows this list.
//
// No import: the tests load this file on its own.

export type FeatureId =
    'alassSync' | 'bestFr' | 'bestAfterSwitch' | 'sources' | 'thumbs' |
    'audioAuto' | 'speed' | 'shortcuts' | 'zoomDefault' | 'uiLog';

export type Feature = {
    id: FeatureId,
    name: string,
    // One line, in French, shown under the switch.
    description: string,
    // Date the feature was added to the fork (YYYY-MM-DD).
    added: string,
    // Features it needs: off while one of them is off.
    requires?: FeatureId[],
    // Parts of it that need another feature: only that part is off without it.
    parts?: { name: string, requires: FeatureId }[],
    // Its settings, shown under its switch (labels of the Settings rows).
    settings: string[],
    // Upstream files it hooks into (see CUSTOM.md, "Points d'accroche").
    hooks: string[],
    // What Stremio does when it is off (CUSTOM.md, "Fonctionnalités").
    whenOff: string,
};

export const FEATURES: Feature[] = [
    {
        id: 'alassSync',
        name: 'Synchro auto (alass)',
        description: 'Bouton du menu des sous-titres : synchronise le sous-titre choisi sur la vidéo avec le service local (ffmpeg + alass), calage progressif depuis la scène en cours.',
        added: '2026-12-08',
        // Its mode is a button next to it, in the subtitles menu.
        settings: [],
        hooks: ['Player.js', 'SubtitlesMenu.js'],
        whenOff: 'Plus de bouton Synchro auto ni de sélecteur de mode ; avec Meilleur FR aussi désactivé, le menu des sous-titres est celui d\'upstream (props intactes) et le service n\'est jamais appelé.',
    },
    {
        id: 'bestFr',
        name: 'Meilleur FR',
        description: 'Bouton du menu des sous-titres, et lancement automatique au chargement : teste les sous-titres FR des addons et sélectionne le meilleur, déjà synchronisé.',
        added: '2026-12-09',
        settings: ['Meilleur FR automatique', 'Meilleur FR : candidats testés'],
        hooks: ['Player.js', 'SubtitlesMenu.js'],
        whenOff: 'Plus de bouton Meilleur FR, aucune recherche automatique au chargement ni après un changement de source.',
    },
    {
        id: 'bestAfterSwitch',
        name: 'Sous-titre après un changement de source',
        description: 'Après un changement dans le tiroir des sources : Meilleur FR relancé si un sous-titre FR était affiché, sinon proposition de resynchroniser le même sous-titre.',
        added: '2026-12-09',
        requires: ['sources'],
        parts: [
            { name: 'Relance de Meilleur FR', requires: 'bestFr' },
            { name: 'Proposition de resynchroniser', requires: 'alassSync' },
        ],
        settings: [],
        hooks: ['Player.js'],
        whenOff: 'Le sous-titre de l\'ancienne source n\'est pas repris : la nouvelle source est un chargement ordinaire (Meilleur FR automatique compris, s\'il est activé).',
    },
    {
        id: 'sources',
        name: 'Tiroir des sources',
        description: 'Bouton Sources de la barre du lecteur : change de source sans quitter la lecture, à la même position, avec la même vitesse, le même zoom et le même sous-titre.',
        added: '2026-12-09',
        settings: [],
        hooks: ['Player.js', 'ControlBar.js'],
        whenOff: 'Plus de bouton Sources, rien n\'est chargé, la position de départ et les erreurs du lecteur sont celles d\'upstream.',
    },
    {
        id: 'thumbs',
        name: 'Miniatures de la barre de lecture',
        description: 'Aperçu de l\'image au survol de la barre, lu à la demande par le service local pour les fichiers indexés (Matroska avec sommaire, MP4).',
        added: '2026-12-09',
        settings: ['Miniatures : arrêt du curseur', 'Miniatures : grille', 'Miniatures : requêtes par vidéo', 'Miniatures : torrents'],
        hooks: ['Player.js', 'ControlBar.js', 'SeekBar.js'],
        whenOff: 'L\'infobulle de la barre montre le temps seul, aucun index préchargé, aucun appel au service.',
    },
    {
        id: 'audioAuto',
        name: 'Piste audio automatique',
        description: 'À chaque vidéo : la première langue préférée présente, sinon la langue audio de Stremio si elle n\'est pas exclue, sinon la première piste hors langues exclues. Jamais une langue exclue (doublage russe ou ukrainien).',
        added: '2026-12-08',
        settings: ['Langues exclues', 'Langues préférées', 'Marqueurs de doublage russe'],
        hooks: ['Player.js'],
        whenOff: 'Aucune écoute des pistes : le choix de Stremio (piste gardée, langue audio des réglages) reste.',
    },
    {
        id: 'speed',
        name: 'Vitesse comme mpv',
        description: 'Menu vitesse au pas de 0,1 (0,5 à 3) ; chaque vidéo démarre à la vitesse de mpv.conf, sans reprendre celle de la vidéo précédente.',
        added: '2026-12-08',
        settings: ['Vitesse au démarrage'],
        hooks: ['Player.js'],
        whenOff: 'Menu vitesse d\'upstream ; la vitesse est gardée dans l\'état du flux et réappliquée au chargement, comme dans Stremio ; l\'UI lit la vitesse de ShellVideo.',
    },
    {
        id: 'shortcuts',
        name: 'Raccourcis du lecteur',
        description: 'S et D (aussi [ et ]) : vitesse -0,1 / +0,1 avec indicateur ; menu des sous-titres sur J, maintien des détails sur Maj+D.',
        added: '2026-12-08',
        settings: [],
        hooks: ['Player.js', 'Shortcuts.tsx'],
        whenOff: 'Raccourcis d\'upstream : S ouvre les sous-titres, D maintient les détails, [ et ] changent la vitesse de 0,25 ; pas d\'indicateur du fork.',
    },
    {
        id: 'zoomDefault',
        name: 'Zoom par défaut',
        description: 'Chaque vidéo sans zoom choisi à la main (touche V) démarre au zoom réglé ici, Recadré par défaut (panscan 1.0 de mpv).',
        added: '2026-12-08',
        settings: ['Zoom par défaut'],
        hooks: ['Player.js'],
        whenOff: 'Aucun zoom envoyé au chargement : celui de Stremio (touche V, état du flux).',
    },
    {
        id: 'uiLog',
        name: 'Journal de l\'UI',
        description: 'Envoie les événements du fork (synchro, Meilleur FR, audio, sources, miniatures, interrupteurs) au service local, qui les écrit dans service.log. Jamais d\'URL.',
        added: '2026-12-08',
        settings: [],
        hooks: [],
        whenOff: 'Rien n\'est envoyé au service, pas même l\'état des interrupteurs (il reste dans la console).',
    },
];

export const FEATURE_IDS = FEATURES.map((feature) => feature.id);

const byId = (id: FeatureId) => FEATURES.find((feature) => feature.id === id);

export type FeatureState = {
    // "Tout désactiver": the player as in the official Stremio.
    allOff: boolean,
    // Features turned off one by one (new features are on by default).
    off: FeatureId[],
};

type SettingsStorage = Pick<Storage, 'getItem' | 'setItem'>;

const STORAGE_KEY = 'autosyncFeatures';
// Before the registry, two features had their own switch in the perso settings.
const LEGACY_PERSO_KEY = 'autosyncPerso';

const localStore = (): SettingsStorage | null => {
    try {
        return window.localStorage;
    } catch {
        return null;
    }
};

const readJson = (storage: SettingsStorage | null, key: string): Record<string, unknown> | null => {
    try {
        const text = storage?.getItem(key);
        if (typeof text !== 'string') return null;
        const value = JSON.parse(text);
        return value && typeof value === 'object' ? value : null;
    } catch {
        return null;
    }
};

const isFeatureId = (value: unknown): value is FeatureId => (
    typeof value === 'string' && (FEATURE_IDS as string[]).includes(value)
);

export const loadFeatureState = (storage: SettingsStorage | null = localStore()): FeatureState => {
    const stored = readJson(storage, STORAGE_KEY);
    if (stored !== null) {
        const off = Array.isArray(stored.off) ? stored.off.filter(isFeatureId) : [];
        return { allOff: stored.allOff === true, off: FEATURE_IDS.filter((id) => off.includes(id)) };
    }
    // First start with the registry: the old switches of the perso settings.
    const legacy = readJson(storage, LEGACY_PERSO_KEY) ?? {};
    const off: FeatureId[] = [];
    if (legacy.thumbsEnabled === false) off.push('thumbs');
    if (legacy.audioAuto === false) off.push('audioAuto');
    return { allOff: false, off: FEATURE_IDS.filter((id) => off.includes(id)) };
};

const saveFeatureState = (state: FeatureState, storage: SettingsStorage | null) => {
    try {
        storage?.setItem(STORAGE_KEY, JSON.stringify(state));
    } catch {
        // Storage can be unavailable: the change lasts for this session only.
    }
};

// One state for the whole page, kept until a switch changes: the same object
// until then (React's useSyncExternalStore relies on it).
let current: FeatureState | null = null;
const listeners = new Set<() => void>();

export const featureState = (): FeatureState => {
    if (current === null) current = loadFeatureState();
    return current;
};

export const subscribeFeatures = (listener: () => void) => {
    listeners.add(listener);
    return () => {
        listeners.delete(listener);
    };
};

const replaceState = (next: FeatureState, storage: SettingsStorage | null) => {
    current = next;
    saveFeatureState(next, storage);
    listeners.forEach((listener) => listener());
};

export const setFeatureEnabled = (id: FeatureId, enabled: boolean, storage: SettingsStorage | null = localStore()) => {
    const state = featureState();
    const off = enabled ? state.off.filter((other) => other !== id) : [...state.off.filter((other) => other !== id), id];
    replaceState({ allOff: state.allOff, off: FEATURE_IDS.filter((other) => off.includes(other)) }, storage);
};

export const setAllDisabled = (allOff: boolean, storage: SettingsStorage | null = localStore()) => {
    replaceState({ ...featureState(), allOff }, storage);
};

// Tests only: forget the state read from the storage.
export const resetFeatureState = (state: FeatureState | null = null) => {
    current = state;
};

// Why a feature is on or off: its own switch, "Tout désactiver", or a feature it needs.
export type FeatureStatus = { enabled: boolean, reason: 'on' | 'off' | 'all-off' | 'requires', missing?: FeatureId };

export const featureStatus = (id: FeatureId, state: FeatureState = featureState()): FeatureStatus => {
    if (state.allOff) return { enabled: false, reason: 'all-off' };
    if (state.off.includes(id)) return { enabled: false, reason: 'off' };
    const missing = (byId(id)?.requires ?? []).find((other) => !featureStatus(other, state).enabled);
    if (missing !== undefined) return { enabled: false, reason: 'requires', missing };
    return { enabled: true, reason: 'on' };
};

export const isFeatureEnabled = (id: FeatureId, state: FeatureState = featureState()) => featureStatus(id, state).enabled;

// The switches in one line each for the log: "all" (Tout désactiver), the
// features on and off (a feature off for want of another one: "id<other").
export const featureSummary = (state: FeatureState = featureState()) => {
    const on: string[] = [];
    const off: string[] = [];
    for (const id of FEATURE_IDS) {
        const status = featureStatus(id, state);
        if (status.enabled) on.push(id);
        else off.push(status.reason === 'requires' ? `${id}<${status.missing}` : id);
    }
    return {
        all: state.allOff ? 'off' : 'on',
        on: on.join(',') || 'aucune',
        off: off.join(',') || 'aucune',
    };
};

// --- Settings page ---------------------------------------------------------

const MONTHS = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre'];

// "2026-12-09" -> "9 décembre 2026" (no Date: no time zone shift).
export const formatAdded = (added: string) => {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(added);
    if (!match) return added;
    return `${Number(match[3])} ${MONTHS[Number(match[2]) - 1]} ${match[1]}`;
};

const featureName = (id: FeatureId) => byId(id)?.name ?? id;

// The small lines under a feature's description: why it does not run, the
// parts of it that do not run, and the date it was added.
export const featureNotes = (id: FeatureId, state: FeatureState = featureState()) => {
    const feature = byId(id);
    const notes: string[] = [];
    if (!feature) return notes;
    const status = featureStatus(id, state);
    if (status.reason === 'all-off') notes.push('inactif : tout est désactivé');
    if (status.reason === 'requires' && status.missing) notes.push(`nécessite : ${featureName(status.missing)}`);
    for (const part of feature.parts ?? []) {
        if (!featureStatus(part.requires, state).enabled) notes.push(`${part.name} inactive, nécessite : ${featureName(part.requires)}`);
    }
    notes.push(`ajouté le ${formatAdded(feature.added)}`);
    return notes;
};

// --- Shortcuts (feature "shortcuts") -----------------------------------------
//
// shortcuts.json stays as upstream ships it. With the feature on, the player's
// shortcuts are changed here: upstream's `speed` ([ and ], 0.25 steps) becomes
// `persoSpeed` (S and [ = -0.1, D and ] = +0.1: even combos slow down), the
// subtitles menu moves from S to J and the details (held) from D to Shift+D.
// Off: the groups are returned as they are, the same object.

type ShortcutLike = { name: string, label: string, combos: string[][] };
type ShortcutGroupLike<S extends ShortcutLike> = { name: string, shortcuts: S[] };

export const PERSO_SPEED_SHORTCUT = 'persoSpeed';

export const forkShortcuts = <S extends ShortcutLike, G extends ShortcutGroupLike<S>>(groups: G[], state: FeatureState = featureState()): G[] => {
    if (!isFeatureEnabled('shortcuts', state)) return groups;
    return groups.map((group) => ({
        ...group,
        shortcuts: group.shortcuts.map((shortcut) => {
            switch (shortcut.name) {
                case 'speed':
                    return { ...shortcut, name: PERSO_SPEED_SHORTCUT, label: 'Vitesse -0,1 / +0,1', combos: [['S'], ['D'], ['['], [']']] };
                case 'subtitlesMenu':
                    return { ...shortcut, combos: [['J']] };
                case 'statisticsMenu':
                    return { ...shortcut, combos: [['Shift', 'D']] };
                default:
                    return shortcut;
            }
        }),
    }));
};
