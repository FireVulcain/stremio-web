// Fork addition: tests of the seek-bar thumbnails logic (src/custom/thumbs/thumbLogic.ts)
// and of their settings (src/custom/perso/settings.ts). See CUSTOM.md.

const fs = require('fs');
const path = require('path');
const ts = require('typescript');

const load = (relative) => {
    const file = path.join(__dirname, '..', 'src', 'custom', relative);
    const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019 },
    });
    const mod = {};
    new Function('exports', 'require', 'module', outputText)(mod, require, { exports: mod });
    return mod;
};

const { gridPosition, ThumbMemory, isTorrentTarget, canExtract } = load('thumbs/thumbLogic.ts');
const perso = load('perso/settings.ts');

const memoryStorage = (initial = {}) => {
    const data = { ...initial };
    return { getItem: (key) => data[key] ?? null, setItem: (key, value) => { data[key] = value; } };
};

describe('gridPosition', () => {
    it('rounds to the nearest grid point, never below 0', () => {
        expect(gridPosition(29999, 20000)).toBe(20000);
        expect(gridPosition(30000, 20000)).toBe(40000);
        expect(gridPosition(-500, 20000)).toBe(0);
        expect(gridPosition(1234, 100)).toBe(1000);
    });
});

describe('ThumbMemory', () => {
    it('keeps the most recent ones', () => {
        const memory = new ThumbMemory(2);
        memory.set(0, 'a');
        memory.set(20000, 'b');
        expect(memory.get(0)).toBe('a');
        memory.set(40000, 'c');
        expect(memory.get(20000)).toBe(undefined);
        expect(memory.get(0)).toBe('a');
        expect(memory.size).toBe(2);
    });
});

describe('isTorrentTarget and canExtract', () => {
    it('tells torrents apart', () => {
        expect(isTorrentTarget({ key: 'bt:abc:0' }, null)).toBe(true);
        expect(isTorrentTarget({ key: 'url:https://x/y' }, { infoHash: 'abc' })).toBe(true);
        expect(isTorrentTarget({ key: 'url:https://x/y' }, {})).toBe(false);
    });

    it('asks nothing while buffering, refused, unsupported or over budget', () => {
        expect(canExtract('ready', 0, false, 1000)).toBe(true);
        expect(canExtract('pending', 0, false, 1000)).toBe(true);
        expect(canExtract('ready', 0, true, 1000)).toBe(false);
        expect(canExtract('refused', 5000, false, 1000)).toBe(false);
        expect(canExtract('refused', 5000, false, 6000)).toBe(true);
        expect(canExtract('unsupported', 0, false, 1000)).toBe(false);
        expect(canExtract('budget', 0, false, 1000)).toBe(false);
        expect(canExtract('torrent', 0, false, 1000)).toBe(false);
    });
});

describe('thumbnail settings', () => {
    // Their on/off is the feature "thumbs" (autosyncFeatures.test.js).
    it('defaults: 300 ms, 20 s, 300 requests, no torrents', () => {
        const settings = perso.loadSettings(memoryStorage());
        expect(settings).not.toHaveProperty('thumbsEnabled');
        expect(settings.thumbsDelayMs).toBe(300);
        expect(settings.thumbsGridS).toBe(20);
        expect(settings.thumbsBudget).toBe(300);
        expect(settings.thumbsTorrents).toBe(false);
    });

    it('keeps values within their bounds', () => {
        const storage = memoryStorage({ autosyncPerso: JSON.stringify({ thumbsDelayMs: 5, thumbsGridS: 999, thumbsBudget: 'x' }) });
        const settings = perso.loadSettings(storage);
        expect(settings.thumbsDelayMs).toBe(100);
        expect(settings.thumbsGridS).toBe(120);
        expect(settings.thumbsBudget).toBe(300);
    });
});
