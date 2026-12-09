// Fork addition: tests of the feature registry (src/custom/features.ts) and of
// each feature's switch: turned off, the behaviour is Stremio's own. See
// CUSTOM.md ("Fonctionnalités").

const fs = require('fs');
const path = require('path');
const { createLoader, createReact } = require('./forkTsLoader');

const ROOT = path.join(__dirname, '..');
const SHORTCUTS_JSON = JSON.parse(fs.readFileSync(path.join(ROOT, 'src', 'common', 'Shortcuts', 'shortcuts.json'), 'utf8'));

const memoryStorage = (initial = {}) => {
    const values = { ...initial };
    return {
        values,
        getItem: (key) => (key in values ? values[key] : null),
        setItem: (key, value) => { values[key] = String(value); },
    };
};

// One page: a fresh module cache (features state, switch store), fake React,
// a fake shell and a fetch that records every call to the service.
const setup = (off = [], allOff = false) => {
    const react = createReact();
    const shellListeners = [];
    const platform = {
        shell: {
            active: true,
            on: jest.fn((name, listener) => shellListeners.push({ name, listener })),
            off: jest.fn(),
        },
    };
    const toast = { show: jest.fn() };
    const shortcuts = [];
    const core = {
        transport: { getState: jest.fn(() => Promise.resolve(null)), dispatch: jest.fn() },
        on: jest.fn(),
        off: jest.fn(),
    };
    const UpstreamSpeedMenu = function UpstreamSpeedMenu() { return null; };
    const passthrough = (name) => Object.assign(function Stub() { return name; }, { stub: name });
    const loader = createLoader({
        react: react.React,
        'stremio/common': {
            usePlatform: () => platform,
            useToast: () => toast,
            useShortcut: (name, listener, enabled) => shortcuts.push({ name, enabled }),
            languages: { find: () => null },
        },
        'stremio/common/Toast/useToast': { __esModule: true, default: () => toast },
        'stremio/core': { useCore: () => core },
        'react-router': { useNavigate: () => jest.fn() },
        '../../router/toPath': { __esModule: true, default: () => '/' },
        'stremio/routes/Details/Streams/useStreamsByAddon': { __esModule: true, default: () => ({ groups: [], loadingCount: 0, total: 0 }) },
        'stremio/routes/Player/SpeedMenu': { __esModule: true, default: UpstreamSpeedMenu },
        'stremio/components': { Button: passthrough('Button'), Transition: passthrough('Transition'), MultiselectMenu: passthrough('MultiselectMenu'), TextInput: passthrough('TextInput'), Toggle: passthrough('Toggle') },
        'stremio/components/Slider': { __esModule: true, default: passthrough('Slider') },
        'stremio/routes/Settings/components': { Group: passthrough('Group'), Row: passthrough('Row') },
        'react-i18next': { useTranslation: () => ({ t: (key) => key }) },
        '@stremio/stremio-icons/react': { __esModule: true, default: passthrough('Icon') },
        classnames: (...names) => names.filter((name) => typeof name === 'string').join(' '),
    });
    const features = loader.load('src/custom/features.ts');
    features.resetFeatureState({ allOff, off });
    return { react, loader, features, platform, shellListeners, toast, shortcuts, core, UpstreamSpeedMenu };
};

let fetchCalls;
beforeEach(() => {
    // Timers of the hooks (log batches, automatic searches) never outlive a test.
    jest.useFakeTimers({ doNotFake: ['setImmediate', 'nextTick', 'queueMicrotask'] });
    fetchCalls = [];
    jest.spyOn(console, 'info').mockImplementation(() => undefined);
    global.fetch = jest.fn((url) => {
        fetchCalls.push(String(url));
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, apiVersion: 5 }), text: () => Promise.resolve('') });
    });
});
afterEach(() => {
    delete global.fetch;
    jest.clearAllTimers();
    jest.useRealTimers();
    jest.restoreAllMocks();
});

const ALL_IDS = ['alassSync', 'bestFr', 'bestAfterSwitch', 'sources', 'thumbs', 'audioAuto', 'speed', 'shortcuts', 'zoomDefault', 'uiLog'];

const menuProps = () => ({
    extraSubtitlesTracks: [],
    selectedExtraSubtitlesTrackId: null,
    onExtraSubtitlesTrackSelected: jest.fn(),
    onExtraSubtitlesDelayChanged: jest.fn(),
    onSubtitlesTrackSelected: jest.fn(),
});

const STREAM = { url: 'https://debrid.example/dl/film.mkv' };
const playerArgs = () => ({
    player: { selected: { stream: STREAM }, streamState: null },
    video: { state: { stream: STREAM, time: 0, paused: false, loaded: true, buffering: false, playbackSpeed: 1, manifest: { name: 'ShellVideo', props: [] }, audioTracks: [], selectedAudioTrackId: null } },
    streamingServer: { selected: null },
});

const flush = () => new Promise((resolve) => setImmediate(resolve));

describe('registry', () => {
    const { features } = setup();

    test('every feature has an id, a name, a one-line French description, a date and known requirements', () => {
        expect(features.FEATURE_IDS).toEqual(ALL_IDS);
        expect(new Set(features.FEATURE_IDS).size).toBe(features.FEATURES.length);
        for (const feature of features.FEATURES) {
            expect(feature.name.length).toBeGreaterThan(3);
            expect(feature.description).not.toMatch(/\n/);
            expect(feature.description.length).toBeLessThan(260);
            expect(feature.added).toMatch(/^\d{4}-\d{2}-\d{2}$/);
            expect(Array.isArray(feature.settings)).toBe(true);
            expect(Array.isArray(feature.hooks)).toBe(true);
            expect(feature.whenOff.length).toBeGreaterThan(10);
            for (const id of feature.requires ?? []) expect(features.FEATURE_IDS).toContain(id);
        }
    });

    test('CUSTOM.md lists every feature of the registry, with its name and date', () => {
        const custom = fs.readFileSync(path.join(ROOT, 'CUSTOM.md'), 'utf8');
        const section = custom.slice(custom.indexOf('## Fonctionnalités'));
        expect(section.startsWith('## Fonctionnalités')).toBe(true);
        for (const feature of features.FEATURES) {
            expect(section).toContain(`\`${feature.id}\``);
            expect(section).toContain(feature.name);
            expect(section).toContain(feature.added);
            expect(section).toContain(feature.whenOff);
        }
    });

    test('everything is on by default, and new features too', () => {
        const state = features.loadFeatureState(memoryStorage());
        expect(state).toEqual({ allOff: false, off: [] });
        expect(ALL_IDS.every((id) => features.isFeatureEnabled(id, state))).toBe(true);
        const stored = features.loadFeatureState(memoryStorage({ autosyncFeatures: JSON.stringify({ off: ['thumbs', 'gone'] }) }));
        expect(stored).toEqual({ allOff: false, off: ['thumbs'] });
    });

    test('the old switches of the perso settings carry over once', () => {
        const storage = memoryStorage({ autosyncPerso: JSON.stringify({ thumbsEnabled: false, audioAuto: false }) });
        expect(features.loadFeatureState(storage).off).toEqual(['thumbs', 'audioAuto']);
    });

    test('a switch is stored and tells its subscribers', () => {
        const storage = memoryStorage();
        const listener = jest.fn();
        features.resetFeatureState({ allOff: false, off: [] });
        const unsubscribe = features.subscribeFeatures(listener);
        features.setFeatureEnabled('speed', false, storage);
        features.setAllDisabled(true, storage);
        unsubscribe();
        expect(listener).toHaveBeenCalledTimes(2);
        expect(JSON.parse(storage.values.autosyncFeatures)).toEqual({ allOff: true, off: ['speed'] });
        features.setAllDisabled(false, storage);
        expect(features.isFeatureEnabled('speed')).toBe(false);
        expect(features.isFeatureEnabled('thumbs')).toBe(true);
    });

    test('a feature is off while one it needs is off', () => {
        const state = { allOff: false, off: ['sources'] };
        expect(features.featureStatus('bestAfterSwitch', state)).toEqual({ enabled: false, reason: 'requires', missing: 'sources' });
        expect(features.featureSummary(state).off).toBe('bestAfterSwitch<sources,sources');
    });
});

describe('alassSync and bestFr off: Stremio\'s subtitles menu', () => {
    const run = (off) => {
        const page = setup(off);
        const useAlassSync = page.loader.load('src/custom/autosync/useAlassSync.ts').default;
        const props = menuProps();
        const result = page.react.render(() => useAlassSync({ ...playerArgs(), menuProps: props }));
        return { page, props, result };
    };

    test('both off: the menu props as they are, and no call to the service', async () => {
        const { props, result } = run(['alassSync', 'bestFr']);
        expect(result).toBe(props);
        await flush();
        expect(fetchCalls).toEqual([]);
    });

    test('sync off: Meilleur FR alone in the menu', () => {
        const { result } = run(['alassSync']);
        expect(result.alassSync.syncEnabled).toBe(false);
        expect(result.alassSync.best).not.toBeNull();
    });

    test('Meilleur FR off: no button, no automatic search', async () => {
        const page = setup(['bestFr']);
        const useAlassSync = page.loader.load('src/custom/autosync/useAlassSync.ts').default;
        const props = { ...menuProps(), extraSubtitlesTracks: [{ id: 'os-1', lang: 'fre', url: 'https://subs.example/1.srt', origin: 'OpenSubtitles' }] };
        const result = page.react.render(() => useAlassSync({ ...playerArgs(), menuProps: props }));
        expect(result.alassSync.best).toBeNull();
        expect(result.alassSync.syncEnabled).toBe(true);
        jest.advanceTimersByTime(60000);
        await flush();
        expect(fetchCalls.filter((url) => url.endsWith('/best'))).toEqual([]);
    });
});

describe('bestAfterSwitch off: the new source is a plain load', () => {
    test('the subtitle of the old source is not taken, no prompt, no Meilleur FR', async () => {
        const page = setup(['bestAfterSwitch']);
        const { switchStore, streamKey } = page.loader.load('src/custom/sources/sourceSwitch.ts');
        switchStore.start({ videoKey: 'movie/tt1/tt1', target: streamKey(STREAM), title: 'x', resumeMs: 0, speed: null, videoScale: null, subtitle: { kind: 'fr', from: 'addon' }, at: Date.now() });
        const take = jest.spyOn(switchStore, 'takeSubtitle');
        const useAlassSync = page.loader.load('src/custom/autosync/useAlassSync.ts').default;
        const result = page.react.render(() => useAlassSync({ ...playerArgs(), menuProps: menuProps() }));
        jest.advanceTimersByTime(60000);
        await flush();
        expect(take).not.toHaveBeenCalled();
        expect(result.alassSync.prompt).toBeNull();
        expect(fetchCalls.filter((url) => url.endsWith('/best'))).toEqual([]);
    });
});

describe('sources off: no drawer', () => {
    test('no button, nothing loaded, load time and errors left to the player', () => {
        const page = setup(['sources']);
        const useSources = page.loader.load('src/custom/sources/useSources.ts').default;
        const args = { ...playerArgs(), open: true, close: jest.fn(), urlParams: { type: 'movie', id: 'tt1', videoId: 'tt1' }, streamStateChanged: jest.fn() };
        const sources = page.react.render(() => useSources(args));
        page.react.render(() => useSources(args));
        expect(sources.available).toBe(false);
        expect(sources.layer.open).toBe(false);
        expect(sources.resumeTime(1234)).toBe(1234);
        sources.noteError({ critical: true, message: 'x' });
        expect(page.toast.show).not.toHaveBeenCalled();
        expect(page.core.transport.getState).not.toHaveBeenCalled();
        expect(page.core.transport.dispatch).not.toHaveBeenCalled();
    });
});

describe('thumbs off: no thumbnail', () => {
    test('no controller and no index preloaded', async () => {
        const page = setup(['thumbs']);
        const useSeekThumbnails = page.loader.load('src/custom/thumbs/useSeekThumbnails.ts').default;
        const controller = page.react.render(() => useSeekThumbnails(playerArgs()));
        expect(controller).toBeNull();
        await flush();
        expect(fetchCalls).toEqual([]);
    });
});

describe('audioAuto off: Stremio\'s audio track', () => {
    test('nothing listened to', () => {
        const page = setup(['audioAuto']);
        const usePersoAudio = page.loader.load('src/custom/perso/usePersoAudio.ts').default;
        page.react.render(() => usePersoAudio({ setAudioTrack: jest.fn() }, {}));
        expect(page.platform.shell.on).not.toHaveBeenCalled();
    });
});

describe('speed, zoomDefault: Stremio\'s speed and zoom', () => {
    const video = () => ({
        state: { manifest: { name: 'ShellVideo', props: ['playbackSpeed'] }, playbackSpeed: 1 },
        setPlaybackSpeed: jest.fn(),
        setVideoScale: jest.fn(),
    });
    const loadFile = (page) => page.shellListeners.filter(({ name }) => name === 'mpv-event-video-ready').forEach(({ listener }) => listener({ ready: false }));

    test('speed, zoom and sources off: the video object as it is, no listener', () => {
        const page = setup(['speed', 'zoomDefault', 'sources']);
        const usePersoVideo = page.loader.load('src/custom/perso/usePersoVideo.ts').default;
        const original = video();
        expect(page.react.render(() => usePersoVideo(original, null))).toBe(original);
        expect(page.platform.shell.on).not.toHaveBeenCalled();
    });

    test('speed off: no mpv.conf speed at load, the menu is upstream\'s', () => {
        const page = setup(['speed']);
        const usePersoVideo = page.loader.load('src/custom/perso/usePersoVideo.ts').default;
        const original = video();
        page.react.render(() => usePersoVideo(original, null));
        // mpv reports another speed than ShellVideo: the UI keeps ShellVideo's.
        page.shellListeners.filter(({ name }) => name === 'mpv-prop-change').forEach(({ listener }) => listener({ name: 'speed', data: 1.4 }));
        expect(page.react.render(() => usePersoVideo(original, null))).toBe(original);
        loadFile(page);
        expect(original.setPlaybackSpeed).not.toHaveBeenCalled();
        expect(original.setVideoScale).toHaveBeenCalledWith('cover');
        const SpeedMenu = page.loader.load('src/custom/perso/SpeedMenu.tsx').default;
        expect(SpeedMenu({ playbackSpeed: 1 }, null).type).toBe(page.UpstreamSpeedMenu);
    });

    test('zoom off: no zoom sent at load', () => {
        const page = setup(['zoomDefault']);
        const usePersoVideo = page.loader.load('src/custom/perso/usePersoVideo.ts').default;
        const original = video();
        page.react.render(() => usePersoVideo(original, null));
        loadFile(page);
        expect(original.setVideoScale).not.toHaveBeenCalled();
    });
});

describe('shortcuts off: Stremio\'s shortcuts', () => {
    test('shortcuts.json is upstream\'s, and stays as it is', () => {
        const page = setup(['shortcuts']);
        const player = SHORTCUTS_JSON.find((group) => group.name === 'player').shortcuts;
        const combos = (name) => player.find((shortcut) => shortcut.name === name)?.combos;
        expect(combos('speed')).toEqual([['['], [']']]);
        expect(combos('subtitlesMenu')).toEqual([['S']]);
        expect(combos('statisticsMenu')).toEqual([['D']]);
        expect(combos('persoSpeed')).toBeUndefined();
        expect(page.features.forkShortcuts(SHORTCUTS_JSON)).toBe(SHORTCUTS_JSON);
    });

    test('on: S/D speed, J subtitles, Shift+D details', () => {
        const page = setup();
        const player = page.features.forkShortcuts(SHORTCUTS_JSON).find((group) => group.name === 'player').shortcuts;
        const combos = (name) => player.find((shortcut) => shortcut.name === name)?.combos;
        expect(combos('persoSpeed')).toEqual([['S'], ['D'], ['['], [']']]);
        expect(combos('speed')).toBeUndefined();
        expect(combos('subtitlesMenu')).toEqual([['J']]);
        expect(combos('statisticsMenu')).toEqual([['Shift', 'D']]);
    });

    test('off: no speed key listened to, no indicator', () => {
        const page = setup(['shortcuts']);
        const usePersoSpeedKeys = page.loader.load('src/custom/perso/usePersoSpeedKeys.ts').default;
        const osd = page.react.render(() => usePersoSpeedKeys({ state: { playbackSpeed: 1 }, setPlaybackSpeed: jest.fn() }, true));
        expect(page.shortcuts).toEqual([{ name: 'persoSpeed', enabled: false }]);
        expect(osd).toEqual({ shown: false, speed: null });
    });
});

describe('uiLog off: nothing sent', () => {
    test('events are dropped', () => {
        const page = setup(['uiLog']);
        const { UiLog } = page.loader.load('src/custom/autosync/uiLog.ts');
        const send = jest.fn();
        const log = new UiLog(send);
        log.run().log('click', { mode: 'auto' });
        log.flush();
        expect(send).not.toHaveBeenCalled();
    });

    test('the switches are logged when the player starts, unless the log is off', async () => {
        const on = setup();
        on.react.render(() => on.loader.load('src/custom/useFeatures.ts').useFeatureLog());
        await flush();
        expect(fetchCalls.filter((url) => url.endsWith('/ui-log'))).toHaveLength(1);
        fetchCalls = [];
        const off = setup(['uiLog']);
        off.react.render(() => off.loader.load('src/custom/useFeatures.ts').useFeatureLog());
        await flush();
        expect(fetchCalls).toEqual([]);
    });
});

describe('Tout désactiver: the official player', () => {
    test('every feature off, each hook back to Stremio\'s behaviour, nothing sent', async () => {
        const page = setup([], true);
        const { features, react, loader } = page;
        expect(ALL_IDS.filter((id) => features.isFeatureEnabled(id))).toEqual([]);
        expect(features.featureSummary()).toEqual({ all: 'off', on: 'aucune', off: ALL_IDS.join(',') });

        const props = menuProps();
        expect(react.render(() => loader.load('src/custom/autosync/useAlassSync.ts').default({ ...playerArgs(), menuProps: props }))).toBe(props);
        react.unmount();
        const sources = react.render(() => loader.load('src/custom/sources/useSources.ts').default({ ...playerArgs(), open: true, close: jest.fn(), urlParams: {}, streamStateChanged: jest.fn() }));
        expect(sources.available).toBe(false);
        react.unmount();
        expect(react.render(() => loader.load('src/custom/thumbs/useSeekThumbnails.ts').default(playerArgs()))).toBeNull();
        react.unmount();
        const video = { state: { manifest: { name: 'ShellVideo', props: [] }, playbackSpeed: 1 }, setPlaybackSpeed: jest.fn(), setVideoScale: jest.fn() };
        expect(react.render(() => loader.load('src/custom/perso/usePersoVideo.ts').default(video, null))).toBe(video);
        react.unmount();
        react.render(() => loader.load('src/custom/perso/usePersoAudio.ts').default({ setAudioTrack: jest.fn() }, {}));
        react.unmount();
        expect(page.platform.shell.on).not.toHaveBeenCalled();
        const osd = react.render(() => loader.load('src/custom/perso/usePersoSpeedKeys.ts').default({ state: { playbackSpeed: 1 }, setPlaybackSpeed: jest.fn() }, true));
        expect(osd.shown).toBe(false);
        react.unmount();
        expect(features.forkShortcuts(SHORTCUTS_JSON)).toBe(SHORTCUTS_JSON);
        expect(loader.load('src/custom/perso/SpeedMenu.tsx').default({ playbackSpeed: 1 }, null).type).toBe(page.UpstreamSpeedMenu);
        react.render(() => loader.load('src/custom/useFeatures.ts').useFeatureLog());
        await flush();
        expect(fetchCalls).toEqual([]);
    });
});

// The settings page as a tree: the fork's own components are called, the
// stubs (Row, Toggle...) stay elements.
const expand = (node) => {
    if (Array.isArray(node)) return node.map(expand);
    if (!node || typeof node !== 'object' || !node.props) return node;
    if (typeof node.type === 'function' && !node.type.stub) return expand(node.type(node.props));
    return { ...node, props: { ...node.props, children: expand(node.props.children) } };
};
const findAll = (node, test, found = []) => {
    if (Array.isArray(node)) node.forEach((child) => findAll(child, test, found));
    else if (node && typeof node === 'object' && node.props) {
        if (test(node)) found.push(node);
        findAll(node.props.children, test, found);
    }
    return found;
};
const textOf = (node) => Array.isArray(node) ? node.map(textOf).join('') :
    node && typeof node === 'object' ? textOf(node.props?.children) : node === null || node === undefined || node === false ? '' : String(node);

describe('settings page', () => {
    const renderPage = (page) => {
        const PersoSettings = page.loader.load('src/custom/perso/PersoSettings.tsx').default;
        return page.react.render(() => expand(PersoSettings()));
    };
    const rowOf = (tree, rowId) => findAll(tree, (node) => node.props.rowId === rowId)[0];
    const notesOf = (tree, id) => {
        const feature = findAll(tree, (node) => findAll(node.props.children, (child) => child.props.rowId === `fork-${id}`).length > 0 && typeof node.props.className === 'string' && node.props.className.includes('feature'));
        return findAll(feature[feature.length - 1], (node) => node.props.className === 'note').map(textOf);
    };

    test('each feature shows the date it was added', () => {
        const page = setup();
        expect(page.features.formatAdded('2026-12-09')).toBe('9 décembre 2026');
        const tree = renderPage(page);
        for (const feature of page.features.FEATURES) {
            expect(notesOf(tree, feature.id)).toContain(`ajouté le ${page.features.formatAdded(feature.added)}`);
        }
    });

    test('a feature needing one that is off: its switch greyed, "nécessite" shown', () => {
        const page = setup(['sources']);
        const tree = renderPage(page);
        const toggle = findAll(rowOf(tree, 'fork-bestAfterSwitch'), (node) => node.type.stub === 'Toggle')[0];
        expect(toggle.props.disabled).toBe(true);
        expect(notesOf(tree, 'bestAfterSwitch')).toContain('nécessite : Tiroir des sources');
        const sources = findAll(rowOf(tree, 'fork-sources'), (node) => node.type.stub === 'Toggle')[0];
        expect(sources.props.disabled).toBe(false);
    });

    test('its parts needing Meilleur FR or the sync are named when those are off', () => {
        const page = setup(['bestFr', 'alassSync']);
        const notes = notesOf(renderPage(page), 'bestAfterSwitch');
        expect(notes).toContain('Relance de Meilleur FR inactive, nécessite : Meilleur FR');
        expect(notes).toContain('Proposition de resynchroniser inactive, nécessite : Synchro auto (alass)');
        expect(notesOf(renderPage(setup()), 'bestAfterSwitch')).toEqual(['ajouté le 9 décembre 2026']);
    });

    test('the zoom menu speaks French', () => {
        const page = setup();
        const menu = findAll(rowOf(renderPage(page), 'persoVideoScale'), (node) => node.type.stub === 'MultiselectMenu')[0];
        expect(menu.props.options.map((option) => option.label)).toEqual(['Ajusté', 'Recadré', 'Étiré']);
        expect(menu.props.title()).toBe('Recadré');
    });

    test('the start speed shows the value mpv reported at the first video', () => {
        const session = memoryStorage();
        global.window = { sessionStorage: session };
        try {
            const page = setup();
            expect(textOf(rowOf(renderPage(page), 'persoStartSpeed').props.children)).toBe('Lue à la première vidéo');
            page.react.unmount();
            const usePersoVideo = page.loader.load('src/custom/perso/usePersoVideo.ts').default;
            const video = { state: { manifest: { name: 'ShellVideo', props: [] }, playbackSpeed: 1 }, setPlaybackSpeed: jest.fn(), setVideoScale: jest.fn() };
            page.react.render(() => usePersoVideo(video, null));
            page.shellListeners.filter(({ name }) => name === 'mpv-prop-change').forEach(({ listener }) => {
                listener({ name: 'speed', data: 1.4 });
                listener({ name: 'speed', data: 2 });
            });
            page.react.unmount();
            // The settings page opened afterwards (a new mount).
            expect(textOf(rowOf(renderPage(page), 'persoStartSpeed').props.children)).toBe('1,4x');
        } finally {
            delete global.window;
        }
    });
});
