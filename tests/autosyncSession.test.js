// Fork addition: tests of src/custom/autosync/syncSession.ts. See CUSTOM.md.
//
// The module is TypeScript: it is transpiled here with the project's own
// `typescript`, so jest needs no extra transform.

const fs = require('fs');
const path = require('path');
const ts = require('typescript');

const SOURCE_DIR = path.join(__dirname, '..', 'src', 'custom', 'autosync');

const loadTs = (file, cache = new Map()) => {
    if (cache.has(file)) return cache.get(file).exports;
    const module = { exports: {} };
    cache.set(file, module);
    const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019 },
    });
    const localRequire = (name) => name.startsWith('.') ?
        loadTs(path.join(path.dirname(file), `${name}.ts`), cache)
        :
        require(name);
    new Function('exports', 'require', 'module', outputText)(module.exports, localRequire, module);
    return module.exports;
};

const { SyncedTracks, SyncRun } = loadTs(path.join(SOURCE_DIR, 'syncSession.ts'));

const srt = (...starts) => new TextEncoder().encode(starts.map((start, i) => {
    const time = (ms) => {
        const pad = (value, size) => String(value).padStart(size, '0');
        return `${pad(Math.floor(ms / 3600000), 2)}:${pad(Math.floor(ms / 60000) % 60, 2)}:${pad(Math.floor(ms / 1000) % 60, 2)},${pad(ms % 1000, 3)}`;
    };
    return `${i + 1}\n${time(start)} --> ${time(start + 1500)}\nLine ${i + 1}\n`;
}).join('\n')).buffer;

// Same cues, the far ones drifting without the 24/23.976 ratio.
const PARTIAL = srt(20000, 2700000, 5400000);
const FINAL = srt(20000, 2702700, 5405400);

const ORIGINAL = { id: 'opensubtitles-fr-1', lang: 'fre' };

// The player as useAlassSync sees it: stremio-video lists added tracks (an id
// it already has is ignored) and the hook selects a pending track once listed.
const makePlayer = () => {
    const player = {
        tracks: [{ id: ORIGINAL.id }, { id: 'opensubtitles-fr-2' }, { id: 'opensubtitles-fr-3' }],
        selectedId: ORIGINAL.id,
        pending: null,
        synced: new SyncedTracks(),
        list(id) {
            if (!player.tracks.some((track) => track.id === id)) player.tracks.push({ id });
            if (player.pending === id) {
                player.selectedId = id;
                player.pending = null;
            }
        },
        menu() {
            return player.synced.visible(player.tracks, player.selectedId).map((track) => track.id);
        },
    };
    return player;
};

// Mirrors `apply` in useAlassSync.ts: offer, add, select if the run may.
const deliver = (player, run, key, buffer, final, { listNow = true } = {}) => {
    const id = `ALASS_${key}`;
    const offer = run.offer(id, buffer, final);
    if ('dropped' in offer) return offer;
    player.synced.add(id, ORIGINAL);
    if (offer.select) player.pending = id;
    if (listNow) player.list(id);
    return { id, ...offer };
};

describe('autosync: partial then final', () => {
    test('the final result is selected at the end, and the only synced entry in the menu', () => {
        const player = makePlayer();
        const run = new SyncRun();

        const partial = deliver(player, run, 'interim5', PARTIAL, false);
        expect(partial.step).toBe(1);
        expect(player.selectedId).toBe('ALASS_interim5');

        run.jobDone();
        const final = deliver(player, run, 'final', FINAL, true);
        expect(final.step).toBeUndefined();
        expect(player.selectedId).toBe('ALASS_final');
        expect(player.menu()).toEqual([ORIGINAL.id, 'opensubtitles-fr-2', 'opensubtitles-fr-3', 'ALASS_final']);
    });

    test('our own selection of the partial is not a manual choice', () => {
        const player = makePlayer();
        const run = new SyncRun();
        deliver(player, run, 'interim2', PARTIAL, false);
        // The menu shows the partial selected: the run still follows.
        expect(run.overridden).toBe(false);
        run.jobDone();
        deliver(player, run, 'final', FINAL, true);
        expect(player.selectedId).toBe('ALASS_final');
    });

    test('a partial that arrives after the end of the job is dropped', () => {
        const player = makePlayer();
        const run = new SyncRun();
        run.jobDone();
        deliver(player, run, 'final', FINAL, true);
        expect(deliver(player, run, 'late', PARTIAL, false)).toEqual({ dropped: 'late' });
        expect(player.selectedId).toBe('ALASS_final');
        expect(player.menu()).toContain('ALASS_final');
        expect(player.menu()).not.toContain('ALASS_late');
    });

    test('a final identical to the partial still replaces it', () => {
        const player = makePlayer();
        const run = new SyncRun();
        deliver(player, run, 'interim7', FINAL, false);
        run.jobDone();
        expect(deliver(player, run, 'final', FINAL, true)).not.toHaveProperty('dropped');
        expect(player.selectedId).toBe('ALASS_final');
        expect(player.menu().filter((id) => id.startsWith('ALASS_'))).toEqual(['ALASS_final']);
    });

    test('a partial with the timings of the previous one is not added again', () => {
        const player = makePlayer();
        const run = new SyncRun();
        deliver(player, run, 'interim3', PARTIAL, false);
        expect(deliver(player, run, 'interim4', PARTIAL, false)).toEqual({ dropped: 'same-timings' });
    });

    test('a manual choice keeps the final unselected, but listed', () => {
        const player = makePlayer();
        const run = new SyncRun();
        deliver(player, run, 'interim5', PARTIAL, false);
        player.selectedId = 'opensubtitles-fr-2';
        run.picked('opensubtitles-fr-2');
        run.jobDone();
        const final = deliver(player, run, 'final', FINAL, true);
        expect(final.select).toBe(false);
        expect(player.selectedId).toBe('opensubtitles-fr-2');
        expect(player.menu()).toContain('ALASS_final');
        expect(player.menu()).not.toContain('ALASS_interim5');
    });

    test('picking one of the run\'s own tracks in the menu is not a manual choice', () => {
        const run = new SyncRun();
        run.offer('ALASS_interim1', PARTIAL, false);
        run.picked('ALASS_interim1');
        expect(run.overridden).toBe(false);
        run.picked(null);
        expect(run.overridden).toBe(true);
    });

    test('the previous synced entry stays in the menu until the newer one is listed', () => {
        const player = makePlayer();
        const run = new SyncRun();
        deliver(player, run, 'interim5', PARTIAL, false);
        run.jobDone();
        deliver(player, run, 'final', FINAL, true, { listNow: false });
        expect(player.menu()).toContain('ALASS_interim5');
        player.list('ALASS_final');
        expect(player.selectedId).toBe('ALASS_final');
        expect(player.menu()).not.toContain('ALASS_interim5');
    });
});
