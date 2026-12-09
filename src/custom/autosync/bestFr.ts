// Fork addition: "Meilleur FR" (best French subtitle). See CUSTOM.md.
//
// Without React, so it can be tested on its own: which tracks the addons offer
// are French candidates and in which order, and when the automatic search may
// start (the addons answer one after the other, a few seconds apart).

type TrackLike = {
    id: string,
    lang?: string | null,
    label?: string | null,
    origin?: string | null,
    url?: string | null,
    fallbackUrl?: string | null,
    buffer?: ArrayBuffer,
    embedded?: boolean,
};

export type BestCandidate<T extends TrackLike> = {
    track: T,
    url: string,
    lang: string,
    label: string,
    origin: string,
};

const FRENCH = new Set(['fr', 'fre', 'fra', 'french', 'francais', 'français']);

export const isFrench = (lang: string | null | undefined): boolean => {
    if (typeof lang !== 'string') return false;
    const value = lang.trim().toLowerCase();
    return FRENCH.has(value) || /^fr[-_]/.test(value);
};

const isOpenSubtitles = (origin: string | null | undefined) => typeof origin === 'string' && /opensubtitles/i.test(origin);

// French subtitles offered by the addons, OpenSubtitles first, then the other
// addons in the order the player lists them; never our own synced tracks, a
// dropped file or an embedded track. At most `max`.
export const frenchCandidates = <T extends TrackLike>(tracks: T[], ownPrefix: string, max: number): BestCandidate<T>[] => {
    const seen = new Set<string>();
    const found: BestCandidate<T>[] = [];
    for (const track of tracks) {
        if (track.embedded || track.id.startsWith(ownPrefix) || track.buffer instanceof ArrayBuffer || !isFrench(track.lang)) continue;
        // fallbackUrl is the addon's own URL when the player rewrote url through the streaming server.
        const url = [track.fallbackUrl, track.url].find((value) => typeof value === 'string' && /^https?:\/\//i.test(value));
        if (!url || seen.has(url)) continue;
        seen.add(url);
        found.push({ track, url, lang: track.lang ?? '', label: track.label ?? '', origin: track.origin ?? '' });
    }
    const ordered = [
        ...found.filter((candidate) => isOpenSubtitles(candidate.origin)),
        ...found.filter((candidate) => !isOpenSubtitles(candidate.origin)),
    ];
    return ordered.slice(0, Math.max(0, max));
};

// When the automatic search may start: the list of French candidates has not
// changed for SETTLE_MS, or MAX_WAIT_MS went by since the first one appeared.
export const SETTLE_MS = 4000;
export const MAX_WAIT_MS = 20000;

export class AutoTrigger {
    private firstSeen: number | null = null;
    private lastChange = 0;
    private signature = '';
    private fired = false;

    // Called with the candidate URLs each time the list may have changed;
    // returns the delay before `ready` should be asked again (null: never).
    observe(urls: string[], now: number): number | null {
        if (this.fired) return null;
        if (urls.length === 0) {
            this.firstSeen = null;
            this.signature = '';
            return null;
        }
        const signature = urls.join('\n');
        if (this.firstSeen === null) this.firstSeen = now;
        if (signature !== this.signature) {
            this.signature = signature;
            this.lastChange = now;
        }
        return Math.max(0, Math.min(this.lastChange + SETTLE_MS, this.firstSeen + MAX_WAIT_MS) - now);
    }

    // True once, when the search should start now.
    ready(now: number): boolean {
        if (this.fired || this.firstSeen === null) return false;
        if (now >= this.lastChange + SETTLE_MS || now >= this.firstSeen + MAX_WAIT_MS) {
            this.fired = true;
            return true;
        }
        return false;
    }

    // No automatic search for this video any more (manual choice, click, done).
    cancel() {
        this.fired = true;
    }

    get done(): boolean {
        return this.fired;
    }
}
