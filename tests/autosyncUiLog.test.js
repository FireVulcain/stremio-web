// Fork addition: tests of src/custom/autosync/uiLog.ts. See CUSTOM.md.
//
// The module is TypeScript: it is transpiled here with the project's own
// `typescript`, so jest needs no extra transform.

const fs = require('fs');
const path = require('path');
const ts = require('typescript');

const file = path.join(__dirname, '..', 'src', 'custom', 'autosync', 'uiLog.ts');
const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019 },
});
const uiLog = { exports: {} };
new Function('exports', 'require', 'module', outputText)(uiLog.exports, require, uiLog);
const { cleanDetails, UiLog } = uiLog.exports;

describe('autosync: UI log', () => {
    beforeEach(() => jest.useFakeTimers());
    afterEach(() => jest.useRealTimers());

    test('details keep plain values only, without URLs nor line breaks', () => {
        const clean = cleanDetails({
            message: 'Échec sur https://debrid.example/dl/abc?token=secret\npuis magnet:?xt=urn:btih:abc',
            offsetMs: 1234.56789,
            bad: Number.NaN,
            selected: true,
            pick: null,
            missing: undefined,
            long: 'x'.repeat(500),
        });
        expect(clean.message).toBe('Échec sur <url> puis <url>');
        expect(clean.offsetMs).toBe(1234.568);
        expect(clean.bad).toBeNull();
        expect(clean.selected).toBe(true);
        expect(clean.pick).toBeNull();
        expect(clean).not.toHaveProperty('missing');
        expect(clean.long).toHaveLength(200);
    });

    test('events are sent in one batch after a short delay, tagged with the job id', () => {
        const sent = [];
        const log = new UiLog((events) => {
            sent.push(events);
        }, () => 1000);
        const run = log.run();
        run.log('click', { mode: 'auto' });
        run.setJob('d7857676d7857676d7857676d7857676');
        run.log('job-started', { status: 'running' });
        expect(sent).toHaveLength(0);
        jest.advanceTimersByTime(500);
        expect(sent).toHaveLength(1);
        expect(sent[0].map((event) => event.event)).toEqual(['click', 'job-started']);
        // The click happened before the job id was known: it is tagged too.
        expect(sent[0].every((event) => event.jobId === 'd7857676d7857676d7857676d7857676')).toBe(true);
        expect(sent[0][0]).toMatchObject({ at: 1000, details: { run: 1, mode: 'auto' } });
    });

    test('runs are numbered, and a full batch goes at once', () => {
        const sent = [];
        const log = new UiLog((events) => {
            sent.push(events);
        });
        log.run().log('click');
        const second = log.run();
        for (let i = 0; i < 19; i += 1) second.log('seek', { toMs: i });
        expect(sent).toHaveLength(1);
        expect(sent[0]).toHaveLength(20);
        expect(sent[0][0].details.run).toBe(1);
        expect(sent[0][1].details.run).toBe(2);
    });

    test('a failing send never throws', () => {
        const log = new UiLog(() => {
            throw new Error('down');
        });
        const rejected = new UiLog(() => Promise.reject(new Error('down')));
        expect(() => {
            log.run().log('error', { message: 'x' });
            rejected.run().log('error', { message: 'x' });
            log.flush();
            rejected.flush();
        }).not.toThrow();
    });
});
