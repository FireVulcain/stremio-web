// Fork addition: tests of src/custom/perso/speed.ts, settings.ts and audioSelect.ts. See CUSTOM.md.
//
// The modules are TypeScript: they are transpiled here with the project's own
// `typescript`, so jest needs no extra transform.

const fs = require('fs');
const path = require('path');
const ts = require('typescript');

const SOURCE_DIR = path.join(__dirname, '..', 'src', 'custom', 'perso');

const loadTs = (file) => {
    const module = { exports: {} };
    const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019, esModuleInterop: true },
    });
    new Function('exports', 'require', 'module', outputText)(module.exports, require, module);
    return module.exports;
};

const speed = loadTs(path.join(SOURCE_DIR, 'speed.ts'));
const settings = loadTs(path.join(SOURCE_DIR, 'settings.ts'));
const audio = loadTs(path.join(SOURCE_DIR, 'audioSelect.ts'));

const memoryStorage = (initial = {}) => {
    const values = { ...initial };
    return {
        values,
        getItem: (key) => (key in values ? values[key] : null),
        setItem: (key, value) => { values[key] = String(value); },
    };
};

describe('speed menu presets', () => {
    it('stay within the slider range', () => {
        expect(speed.PRESETS).toEqual([1, 1.25, 1.5, 2]);
        expect(speed.PRESETS.every((rate) => rate >= speed.MIN_SPEED && rate <= speed.MAX_SPEED)).toBe(true);
    });
});

describe('stepSpeed', () => {
    it('adds or removes 0.1 without float noise', () => {
        expect(speed.stepSpeed(1.4, 1)).toBe(1.5);
        expect(speed.stepSpeed(1.4, -1)).toBe(1.3);
        expect(speed.stepSpeed(0.7, 1)).toBe(0.8);
    });

    it('starts from the speed given, even between steps', () => {
        expect(speed.stepSpeed(1.25, 1)).toBe(1.35);
    });

    it('stays within 0.5 and 3', () => {
        expect(speed.stepSpeed(0.5, -1)).toBe(0.5);
        expect(speed.stepSpeed(3, 1)).toBe(3);
        expect(speed.stepSpeed(4, -1)).toBe(3);
    });
});

describe('formatSpeed', () => {
    it('writes a French decimal comma with at least one decimal', () => {
        expect(speed.formatSpeed(1.5)).toBe('1,5');
        expect(speed.formatSpeed(1)).toBe('1,0');
        expect(speed.formatSpeed(1.25)).toBe('1,25');
        expect(speed.formatSpeed(1.4000000000000001)).toBe('1,4');
    });
});

describe('formatRate', () => {
    it('drops a trailing ,0 for preset labels', () => {
        expect(speed.formatRate(1)).toBe('1');
        expect(speed.formatRate(1.25)).toBe('1,25');
        expect(speed.formatRate(1.4)).toBe('1,4');
    });
});

describe('default speed', () => {
    it('keeps the first speed mpv reports in the session', () => {
        const storage = memoryStorage();
        expect(speed.readDefaultSpeed(storage)).toBeNull();
        speed.captureDefaultSpeed(storage, 1.4);
        speed.captureDefaultSpeed(storage, 1.7);
        expect(speed.readDefaultSpeed(storage)).toBe(1.4);
    });

    it('ignores values that are not a speed', () => {
        const storage = memoryStorage();
        speed.captureDefaultSpeed(storage, 0);
        speed.captureDefaultSpeed(storage, NaN);
        speed.captureDefaultSpeed(storage, '1.4');
        expect(speed.readDefaultSpeed(storage)).toBeNull();
    });

    it('survives a storage that throws', () => {
        const broken = { getItem: () => { throw new Error('denied'); }, setItem: () => { throw new Error('denied'); } };
        expect(() => speed.captureDefaultSpeed(broken, 1.4)).not.toThrow();
        expect(speed.readDefaultSpeed(broken)).toBeNull();
        expect(speed.readDefaultSpeed(null)).toBeNull();
    });
});

describe('sameSpeed', () => {
    it('treats float noise as the same speed', () => {
        expect(speed.sameSpeed(1.5, 1.4 + 0.1)).toBe(true);
        expect(speed.sameSpeed(1.5, 1.6)).toBe(false);
        expect(speed.sameSpeed(null, 1)).toBe(false);
    });
});

describe('perso settings', () => {
    it('defaults the zoom to cover', () => {
        expect(settings.loadSettings(memoryStorage()).videoScale).toBe('cover');
    });

    it('keeps a saved zoom and the other stored keys', () => {
        const storage = memoryStorage({ autosyncPerso: JSON.stringify({ other: 1 }) });
        settings.saveVideoScale('contain', storage);
        expect(settings.loadSettings(storage).videoScale).toBe('contain');
        expect(JSON.parse(storage.values.autosyncPerso).other).toBe(1);
    });

    it('falls back to cover on an unknown or broken value', () => {
        expect(settings.loadSettings(memoryStorage({ autosyncPerso: JSON.stringify({ videoScale: 'zoom' }) })).videoScale).toBe('cover');
        expect(settings.loadSettings(memoryStorage({ autosyncPerso: '{not json' })).videoScale).toBe('cover');
    });
});

describe('perso audio settings', () => {
    it('blacklists rus and ukr by default, with no preference', () => {
        // The pick itself on or off is the feature "audioAuto" (autosyncFeatures.test.js).
        const loaded = settings.loadSettings(memoryStorage());
        expect(loaded).not.toHaveProperty('audioAuto');
        expect(loaded.audioBlacklist).toEqual(['rus', 'ukr']);
        expect(loaded.audioPreferred).toEqual([]);
        expect(loaded.audioMarkers).toContain('MVO');
    });

    it('keeps saved lists and the zoom together', () => {
        const storage = memoryStorage();
        settings.saveVideoScale('fill', storage);
        settings.saveSettings({ audioPreferred: ['fre', 'eng'] }, storage);
        const loaded = settings.loadSettings(storage);
        expect(loaded.videoScale).toBe('fill');
        expect(loaded.audioPreferred).toEqual(['fre', 'eng']);
    });

    it('parses a typed list', () => {
        expect(settings.parseList(' rus, ukr ;jpn,, rus ')).toEqual(['rus', 'ukr', 'jpn']);
        expect(settings.formatList(['rus', 'ukr'])).toBe('rus, ukr');
    });
});

describe('normalizeLanguage', () => {
    it('reads codes, names and tags alike', () => {
        expect(audio.normalizeLanguage('ru')).toBe('rus');
        expect(audio.normalizeLanguage('RUS')).toBe('rus');
        expect(audio.normalizeLanguage('Russian')).toBe('rus');
        expect(audio.normalizeLanguage('ru-RU')).toBe('rus');
        expect(audio.normalizeLanguage('fre')).toBe(audio.normalizeLanguage('fra'));
        expect(audio.normalizeLanguage('fr')).toBe(audio.normalizeLanguage('fre'));
    });

    it('trusts no code that is not a language', () => {
        expect(audio.normalizeLanguage('und')).toBeNull();
        expect(audio.normalizeLanguage('mul')).toBeNull();
        expect(audio.normalizeLanguage('qaa')).toBeNull();
        expect(audio.normalizeLanguage('ac3')).toBeNull();
        expect(audio.normalizeLanguage('')).toBeNull();
        expect(audio.normalizeLanguage(undefined)).toBeNull();
    });
});

const RULES = {
    blacklist: ['rus', 'ukr'],
    preferred: [],
    markers: ['MVO', 'DVO', 'AVO', 'Rus', 'Russian', 'Дубляж', 'Многоголосый'],
    stremioLanguages: [],
};

const track = (id, lang, title, type = 'audio') => ({ id, type, ...(lang !== null ? { lang } : {}), ...(title !== null ? { title } : {}) });

describe('chooseAudioTrack', () => {
    it('skips a Russian track labelled "und" with a Cyrillic title', () => {
        const choice = audio.chooseAudioTrack([track(1, 'und', 'Многоголосый закадровый'), track(2, 'jpn', 'Japanese')], RULES);
        expect(choice.trackId).toBe('EMBEDDED_2');
        expect(choice.reason).toBe('first-allowed');
        expect(choice.tracks[0]).toMatchObject({ language: null, assumed: 'rus', blacklisted: true });
    });

    it('skips a track without language whose title has a dubbing marker', () => {
        const choice = audio.chooseAudioTrack([track(1, null, 'Rus MVO'), track(2, 'eng', 'English')], RULES);
        expect(choice.trackId).toBe('EMBEDDED_2');
        expect(choice.tracks[0].assumed).toBe('rus');
    });

    it('takes Ukrainian letters as Ukrainian', () => {
        const choice = audio.chooseAudioTrack([track(1, 'und', 'Українська, багатоголосий'), track(2, 'eng', null)], RULES);
        expect(choice.tracks[0].assumed).toBe('ukr');
        expect(choice.trackId).toBe('EMBEDDED_2');
    });

    it('matches markers as whole words only, with the configured list', () => {
        expect(audio.hasMarker('MVOX remux', RULES.markers)).toBe(false);
        expect(audio.hasMarker('Brush strokes', RULES.markers)).toBe(false);
        expect(audio.hasMarker('[DVO] Kubik', RULES.markers)).toBe(true);
        const choice = audio.chooseAudioTrack([track(1, 'und', 'LostFilm'), track(2, 'eng', null)], { ...RULES, markers: ['LostFilm'] });
        expect(choice.trackId).toBe('EMBEDDED_2');
    });

    it('trusts a real language even with a Cyrillic title', () => {
        const choice = audio.chooseAudioTrack([track(1, 'eng', 'Английский'), track(2, 'jpn', null)], RULES);
        expect(choice.trackId).toBe('EMBEDDED_1');
        expect(choice.tracks[0].assumed).toBeNull();
    });

    it('takes the first preferred language present, in list order', () => {
        const tracks = [track(1, 'jpn', null), track(2, 'eng', null), track(3, 'fre', null)];
        const choice = audio.chooseAudioTrack(tracks, { ...RULES, preferred: ['fr', 'eng'] });
        expect(choice.trackId).toBe('EMBEDDED_3');
        expect(choice.reason).toBe('preferred');
        expect(choice.language).toBe(audio.normalizeLanguage('fre'));
    });

    it('falls back to Stremio\'s audio languages, after the preferred ones', () => {
        const tracks = [track(1, 'jpn', null), track(2, 'eng', null), track(3, 'ger', null)];
        expect(audio.chooseAudioTrack(tracks, { ...RULES, stremioLanguages: ['eng', null] })).toMatchObject({ trackId: 'EMBEDDED_2', reason: 'stremio-language' });
        expect(audio.chooseAudioTrack(tracks, { ...RULES, preferred: ['deu'], stremioLanguages: ['eng'] })).toMatchObject({ trackId: 'EMBEDDED_3', reason: 'preferred' });
    });

    it('never follows a blacklisted language, even Stremio\'s', () => {
        const tracks = [track(1, 'rus', null), track(2, 'jpn', null)];
        const choice = audio.chooseAudioTrack(tracks, { ...RULES, preferred: ['rus'], stremioLanguages: ['rus'] });
        expect(choice).toMatchObject({ trackId: 'EMBEDDED_2', reason: 'first-allowed' });
    });

    it('Stremio\'s language excluded and no preference: the first track not excluded', () => {
        const tracks = [track(1, 'rus', null), track(2, 'eng', null), track(3, 'jpn', null)];
        expect(audio.chooseAudioTrack(tracks, { ...RULES, stremioLanguages: ['rus', null] })).toMatchObject({ trackId: 'EMBEDDED_2', reason: 'first-allowed' });
        // Stremio's second language, if not excluded, comes first.
        expect(audio.chooseAudioTrack(tracks, { ...RULES, stremioLanguages: ['rus', 'jpn'] })).toMatchObject({ trackId: 'EMBEDDED_3', reason: 'stremio-language' });
    });

    it('leaves the choice to Stremio when every track is blacklisted', () => {
        const choice = audio.chooseAudioTrack([track(1, 'rus', null), track(2, 'und', 'Дубляж')], RULES);
        expect(choice).toMatchObject({ trackId: null, reason: 'all-blacklisted' });
    });

    it('does nothing without audio tracks', () => {
        const choice = audio.chooseAudioTrack([track(1, null, null, 'video'), track(2, 'eng', null, 'sub')], RULES);
        expect(choice).toMatchObject({ trackId: null, reason: 'no-tracks' });
    });

    it('keeps an unknown track without hints as allowed', () => {
        const choice = audio.chooseAudioTrack([track(1, 'und', 'Original'), track(2, 'rus', null)], RULES);
        expect(choice.trackId).toBe('EMBEDDED_1');
    });

    it('sums up the tracks seen for the log', () => {
        const choice = audio.chooseAudioTrack([track(1, 'jpn', 'Japanese'), track(2, 'und', 'Многоголосый закадровый перевод')], RULES);
        expect(audio.summarizeTracks(choice.tracks)).toBe('1:jpn Japanese | 2:rus? Многоголосый закадровый… [x]');
    });
});
