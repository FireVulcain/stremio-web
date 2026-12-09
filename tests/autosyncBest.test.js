// Fork addition: tests of src/custom/autosync/bestFr.ts (Meilleur FR). See CUSTOM.md.
//
// The module is TypeScript: it is transpiled here with the project's own
// `typescript`, so jest needs no extra transform.

const fs = require('fs');
const path = require('path');
const ts = require('typescript');

const file = path.join(__dirname, '..', 'src', 'custom', 'autosync', 'bestFr.ts');
const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019 },
});
const best = {};
new Function('exports', 'require', 'module', outputText)(best, require, { exports: best });
const { AutoTrigger, MAX_WAIT_MS, SETTLE_MS, frenchCandidates, isFrench } = best;

const track = (id, lang, origin, url = `https://subs.example/${id}.srt`, extra = {}) => ({ id, lang, origin, url, label: id, ...extra });

describe('isFrench', () => {
    it('knows the French codes and names', () => {
        for (const lang of ['fr', 'fre', 'fra', 'FR', 'fr-CA', 'fr_FR', 'French', 'français']) expect(isFrench(lang)).toBe(true);
        for (const lang of ['en', 'eng', 'fry', 'frm', '', null, undefined, 'spa']) expect(isFrench(lang)).toBe(false);
    });
});

describe('frenchCandidates', () => {
    const tracks = [
        track('a', 'fre', 'Subsource'),
        track('b', 'eng', 'OpenSubtitles v3'),
        track('c', 'fre', 'OpenSubtitles v3'),
        track('ALASS_x', 'fre', 'SYNCHRO AUTO'),
        track('d', 'fra', 'Addic7ed'),
        track('e', 'fre', 'OpenSubtitles v3', 'http://127.0.0.1:11470/subtitles.vtt?from=x', { fallbackUrl: 'https://os.example/e.srt' }),
        track('f', 'fre', 'Local', null, { buffer: new ArrayBuffer(4) }),
        track('g', 'fre', 'Subsource', 'https://subs.example/a.srt'),
        track('h', 'fre', 'Embedded', 'https://subs.example/h.srt', { embedded: true }),
    ];

    it('puts OpenSubtitles first, keeps the addon order, leaves ours, files, duplicates and embedded out', () => {
        const found = frenchCandidates(tracks, 'ALASS_', 10);
        expect(found.map((candidate) => candidate.track.id)).toEqual(['c', 'e', 'a', 'd']);
        // The addon's own URL, not the streaming server's rewrite.
        expect(found[1].url).toBe('https://os.example/e.srt');
    });

    it('stops at max', () => {
        expect(frenchCandidates(tracks, 'ALASS_', 2).map((candidate) => candidate.track.id)).toEqual(['c', 'e']);
        expect(frenchCandidates(tracks, 'ALASS_', 0)).toEqual([]);
    });
});

describe('AutoTrigger', () => {
    it('waits until the list settles', () => {
        const trigger = new AutoTrigger();
        expect(trigger.observe([], 0)).toBe(null);
        expect(trigger.observe(['a'], 1000)).toBe(SETTLE_MS);
        expect(trigger.ready(2000)).toBe(false);
        // A new candidate restarts the wait.
        expect(trigger.observe(['a', 'b'], 3000)).toBe(SETTLE_MS);
        expect(trigger.ready(1000 + SETTLE_MS)).toBe(false);
        expect(trigger.ready(3000 + SETTLE_MS)).toBe(true);
        // Once only.
        expect(trigger.ready(10000)).toBe(false);
        expect(trigger.observe(['a', 'b', 'c'], 11000)).toBe(null);
    });

    it('does not wait more than MAX_WAIT_MS after the first candidate', () => {
        const trigger = new AutoTrigger();
        trigger.observe(['a'], 0);
        let urls = ['a'];
        for (let now = 3000; now < MAX_WAIT_MS; now += 3000) {
            urls = urls.concat(String(now));
            expect(trigger.observe(urls, now)).toBeLessThanOrEqual(MAX_WAIT_MS - now);
            expect(trigger.ready(now)).toBe(false);
        }
        expect(trigger.ready(MAX_WAIT_MS)).toBe(true);
    });

    it('never fires after cancel', () => {
        const trigger = new AutoTrigger();
        trigger.observe(['a'], 0);
        trigger.cancel();
        expect(trigger.ready(SETTLE_MS)).toBe(false);
        expect(trigger.done).toBe(true);
    });
});
