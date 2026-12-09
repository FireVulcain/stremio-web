// Fork addition: sources drawer of the player. See CUSTOM.md ("Chantier tiroir
// des sources").
//
// What does not need React, kept here so tests can load it alone:
//
// - which stream is which (the current source, the one picked);
// - Real-Debrid cache status from what the addon wrote in the stream name and
//   description (no request to Real-Debrid);
// - a one-line title for the log, without URL;
// - the change of source in progress: what the new player must carry over
//   (position, speed, zoom, subtitle), kept outside React because the player
//   loads again when the route changes.

export type StreamLike = {
    name?: string | null,
    description?: string | null,
    title?: string | null,
    url?: string | null,
    infoHash?: string | null,
    fileIdx?: number | null,
    ytId?: string | null,
    externalUrl?: string | null,
};

// Same file: the URL for debrid and HTTP sources, the torrent and file index for
// P2P ones.
export const streamKey = (stream: StreamLike | null | undefined): string | null => {
    if (!stream) return null;
    if (typeof stream.url === 'string' && stream.url.length > 0) return `url:${stream.url}`;
    if (typeof stream.infoHash === 'string' && stream.infoHash.length > 0) {
        return `bt:${stream.infoHash.toLowerCase()}:${typeof stream.fileIdx === 'number' ? stream.fileIdx : ''}`;
    }
    if (typeof stream.ytId === 'string' && stream.ytId.length > 0) return `yt:${stream.ytId}`;
    if (typeof stream.externalUrl === 'string' && stream.externalUrl.length > 0) return `ext:${stream.externalUrl}`;
    return null;
};

export const sameStream = (a: StreamLike | null | undefined, b: StreamLike | null | undefined) => {
    const key = streamKey(a);
    return key !== null && key === streamKey(b);
};

export type DebridStatus = 'cached' | 'uncached' | 'unknown';

// Markers the debrid addons put in the stream name (Torrentio "[RD+]" and
// "[RD download]", Comet "[RD⚡]" and "[RD⬇️]", MediaFusion "⚡️ RD" and "⏳ RD",
// "RD+" alone). Anything else: unknown, no warning.
const UNCACHED = [
    /\[\s*RD\s*download\s*\]/i,
    /\bRD\s*download\b/i,
    /\[\s*RD\s*⬇/u,
    /⬇️?\s*RD\b/u,
    /⏳\s*RD\b/u,
    /\bRD\s*⏳/u,
];
const CACHED = [
    /\[\s*RD\s*\+\s*\]/i,
    /\bRD\s*\+/i,
    /\[\s*RD\s*⚡/u,
    /⚡️?\s*RD\b/u,
    /\bRD\s*⚡/u,
];

export const debridStatus = (stream: StreamLike): DebridStatus => {
    const text = `${stream.name ?? ''}\n${stream.description ?? stream.title ?? ''}`;
    if (UNCACHED.some((pattern) => pattern.test(text))) return 'uncached';
    if (CACHED.some((pattern) => pattern.test(text))) return 'cached';
    return 'unknown';
};

const URL_PATTERN = /\b[a-z][a-z0-9+.-]*:\/\/\S+/gi;

// Name and first lines of the description, on one line, URLs masked: for the
// log and the confirmation, never the stream address.
export const streamTitle = (stream: StreamLike, max = 160): string => {
    const parts = [stream.name ?? '', ...(stream.description ?? stream.title ?? '').split('\n').slice(0, 2)]
        .map((part) => part.replace(URL_PATTERN, '<url>').replace(/\s+/g, ' ').trim())
        .filter((part) => part.length > 0);
    const text = parts.join(' · ');
    return text.length > max ? `${text.slice(0, max - 1)}…` : text;
};

// Subtitle shown when the source changes, and what to do with it afterwards.
export type SubtitleIntent =
    // None shown. manual: the user chose this (no automatic Meilleur FR then).
    | { kind: 'none', manual: boolean }
    // A French one (addon, synced or Meilleur FR, or embedded): Meilleur FR again.
    | { kind: 'fr', from: 'addon' | 'synced' | 'embedded' }
    // Another language: offer to sync its equivalent on the new source.
    | { kind: 'other', lang: string, embedded: boolean, url?: string | null, origin?: string | null, label?: string | null };

export type SourceSwitch = {
    // Video of the library item (type/id/videoId): the same before and after.
    videoKey: string,
    // The stream picked (streamKey).
    target: string,
    title: string,
    resumeMs: number | null,
    speed: number | null,
    videoScale: string | null,
    subtitle: SubtitleIntent,
    at: number,
};

// A change not finished after this long is dropped (failed or abandoned).
export const SWITCH_TTL_MS = 3 * 60 * 1000;

export class SwitchStore {
    private current: SourceSwitch | null = null;
    private subtitleTaken = false;

    start(change: SourceSwitch) {
        this.current = change;
        this.subtitleTaken = false;
    }

    // The change heading to this stream, if any and recent.
    pendingFor(stream: StreamLike | null | undefined, now: number): SourceSwitch | null {
        const change = this.current;
        if (change === null) return null;
        if (now - change.at > SWITCH_TTL_MS) {
            this.current = null;
            return null;
        }
        return streamKey(stream) === change.target ? change : null;
    }

    // Any change in progress (the old file stops, the new one loads): speed and
    // zoom are carried over on every file load until it is finished.
    active(now: number): SourceSwitch | null {
        if (this.current !== null && now - this.current.at > SWITCH_TTL_MS) this.current = null;
        return this.current;
    }

    // The subtitle intent, once, for the player of the new stream.
    takeSubtitle(stream: StreamLike | null | undefined, now: number): SubtitleIntent | null {
        const change = this.pendingFor(stream, now);
        if (change === null || this.subtitleTaken) return null;
        this.subtitleTaken = true;
        return change.subtitle;
    }

    finish() {
        this.current = null;
        this.subtitleTaken = false;
    }
}

// One per page: the player reloads (route change), the store stays.
export const switchStore = new SwitchStore();

export type SubtitleTrackLike = {
    id: string,
    lang?: string | null,
    label?: string | null,
    origin?: string | null,
    url?: string | null,
    fallbackUrl?: string | null,
    embedded?: boolean,
};

const addonUrl = (track: SubtitleTrackLike) => track.fallbackUrl ?? track.url ?? null;

// The track of the new source that stands for the one of the old: the same
// addon URL, else the same language, addon and label.
export const findEquivalent = <T extends SubtitleTrackLike>(tracks: T[], intent: SubtitleIntent): T | null => {
    if (intent.kind !== 'other' || intent.embedded) return null;
    if (intent.url) {
        const same = tracks.find((track) => addonUrl(track) === intent.url);
        if (same) return same;
    }
    return tracks.find((track) => track.lang === intent.lang && (track.origin ?? null) === (intent.origin ?? null) &&
        (track.label ?? null) === (intent.label ?? null)) ?? null;
};
