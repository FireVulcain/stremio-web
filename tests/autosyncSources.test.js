// Fork addition: tests of src/custom/sources/sourceSwitch.ts (sources drawer).
// See CUSTOM.md. Transpiled with the project's own `typescript`.

const fs = require('fs');
const path = require('path');
const ts = require('typescript');

const file = path.join(__dirname, '..', 'src', 'custom', 'sources', 'sourceSwitch.ts');
const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019 },
});
const mod = {};
new Function('exports', 'require', 'module', outputText)(mod, require, { exports: mod });
const { SwitchStore, SWITCH_TTL_MS, debridStatus, findEquivalent, sameStream, streamKey, streamTitle } = mod;

describe('streamKey and sameStream', () => {
    it('tells sources apart by URL, then torrent and file', () => {
        expect(streamKey({ url: 'https://a/1' })).toBe('url:https://a/1');
        expect(streamKey({ infoHash: 'ABC', fileIdx: 2 })).toBe('bt:abc:2');
        expect(streamKey({ infoHash: 'abc' })).toBe('bt:abc:');
        expect(streamKey({})).toBe(null);
        expect(sameStream({ url: 'https://a/1', name: 'x' }, { url: 'https://a/1', name: 'y' })).toBe(true);
        expect(sameStream({ infoHash: 'abc', fileIdx: 1 }, { infoHash: 'abc', fileIdx: 2 })).toBe(false);
        expect(sameStream({}, {})).toBe(false);
    });
});

describe('debridStatus', () => {
    it('reads the markers of the debrid addons, nothing else', () => {
        expect(debridStatus({ name: '[RD+] Torrentio\n1080p' })).toBe('cached');
        expect(debridStatus({ name: '[RD download] Torrentio\n1080p' })).toBe('uncached');
        expect(debridStatus({ name: '[RD⚡] Comet 4K' })).toBe('cached');
        expect(debridStatus({ name: '[RD⬇️] Comet 4K' })).toBe('uncached');
        expect(debridStatus({ name: 'MediaFusion ⚡️ RD 1080p' })).toBe('cached');
        expect(debridStatus({ name: 'MediaFusion ⏳ RD 1080p' })).toBe('uncached');
        expect(debridStatus({ name: 'Torrentio\n1080p', description: 'Film.2024.1080p 👤 12' })).toBe('unknown');
        expect(debridStatus({ name: 'ThirdWord' })).toBe('unknown');
    });
});

describe('streamTitle', () => {
    it('is one line, without URL', () => {
        const title = streamTitle({ name: '[RD+] Torrentio\n4k', description: 'Film.2024.2160p\n💾 20 GB ⚙️ x\nmore', url: 'https://secret/x' });
        expect(title).toBe('[RD+] Torrentio 4k · Film.2024.2160p · 💾 20 GB ⚙️ x');
        expect(streamTitle({ name: 'A', description: 'see https://host/path?token=1 now' })).toBe('A · see <url> now');
        expect(streamTitle({ name: 'x'.repeat(300) }).length).toBe(160);
    });
});

describe('SwitchStore', () => {
    const change = (at) => ({
        videoKey: 'movie/tt1/tt1', target: 'url:https://b', title: 'B', resumeMs: 600000,
        speed: 1.4, videoScale: 'cover', subtitle: { kind: 'fr', from: 'synced' }, at,
    });

    it('serves the new stream only, the subtitle once, until finished', () => {
        const store = new SwitchStore();
        store.start(change(0));
        expect(store.pendingFor({ url: 'https://a' }, 10)).toBe(null);
        expect(store.pendingFor({ url: 'https://b' }, 10).resumeMs).toBe(600000);
        expect(store.active(10).speed).toBe(1.4);
        expect(store.takeSubtitle({ url: 'https://a' }, 10)).toBe(null);
        expect(store.takeSubtitle({ url: 'https://b' }, 10)).toEqual({ kind: 'fr', from: 'synced' });
        expect(store.takeSubtitle({ url: 'https://b' }, 20)).toBe(null);
        store.finish();
        expect(store.pendingFor({ url: 'https://b' }, 30)).toBe(null);
        expect(store.active(30)).toBe(null);
    });

    it('drops a change that never finished', () => {
        const store = new SwitchStore();
        store.start(change(0));
        expect(store.active(SWITCH_TTL_MS + 1)).toBe(null);
        expect(store.pendingFor({ url: 'https://b' }, SWITCH_TTL_MS + 2)).toBe(null);
    });
});

describe('findEquivalent', () => {
    const tracks = [
        { id: '1', lang: 'eng', origin: 'OpenSubtitles v3', label: 'a', url: 'http://127.0.0.1:11470/sub.vtt?x', fallbackUrl: 'https://os/1.srt' },
        { id: '2', lang: 'eng', origin: 'Subsource', label: 'b', url: 'https://ss/2.srt' },
        { id: '3', lang: 'spa', origin: 'Subsource', label: 'b', url: 'https://ss/3.srt' },
    ];

    it('finds the same addon file, else the same language, addon and label', () => {
        expect(findEquivalent(tracks, { kind: 'other', lang: 'eng', embedded: false, url: 'https://os/1.srt' }).id).toBe('1');
        expect(findEquivalent(tracks, { kind: 'other', lang: 'eng', embedded: false, url: 'https://gone', origin: 'Subsource', label: 'b' }).id).toBe('2');
        expect(findEquivalent(tracks, { kind: 'other', lang: 'ger', embedded: false, url: null })).toBe(null);
        expect(findEquivalent(tracks, { kind: 'other', lang: 'eng', embedded: true })).toBe(null);
        expect(findEquivalent(tracks, { kind: 'fr', from: 'addon' })).toBe(null);
    });
});
