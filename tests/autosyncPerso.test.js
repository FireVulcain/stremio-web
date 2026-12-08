// Fork addition: tests of src/custom/perso/speed.ts and settings.ts. See CUSTOM.md.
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
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019 },
    });
    new Function('exports', 'require', 'module', outputText)(module.exports, require, module);
    return module.exports;
};

const speed = loadTs(path.join(SOURCE_DIR, 'speed.ts'));
const settings = loadTs(path.join(SOURCE_DIR, 'settings.ts'));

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
