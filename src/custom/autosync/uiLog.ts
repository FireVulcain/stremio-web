// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.
//
// Sync events of the UI (click, partial and final results received, applied
// or dropped, manual choices, seeks, errors), sent in small batches to the
// service, which writes them to its log (POST /ui-log, autosync/uilog.py). A
// future problem can then be diagnosed from the logs alone. Never a stream URL,
// a track id or subtitle text: kinds, counts, positions and our own messages.
//
// Feature "uiLog" (src/custom/features.ts): off, nothing is queued or sent.

import { isFeatureEnabled } from '../features';

export type UiEventName =
    'click' | 'job-started' |
    'partial-received' | 'partial-applied' | 'partial-ignored' |
    'final-received' | 'final-applied' | 'final-not-selected' | 'track-selected' |
    'manual-pick' | 'seek' | 'error' | 'aborted' |
    // Perso (src/custom/perso/): audio track picked when a video loads.
    'audio-selected' |
    // Meilleur FR: search started or skipped, each candidate scored, the choice.
    'best-start' | 'best-skipped' | 'best-candidate' | 'best-chosen' | 'best-error' |
    // Sources drawer (src/custom/sources): opened, source chosen (no URL), loaded or
    // failed, and what is done for the subtitle after the change.
    'sources-open' | 'source-chosen' | 'source-loaded' | 'source-failed' | 'source-subtitles' |
    // Seek-bar thumbnails (src/custom/thumbs): index ready or not, thumbnail asked,
    // served from the cache, extracted (requests, bytes, time), cancelled, paused
    // (buffering), refused by the server, budget reached, unavailable.
    'thumbs-index' | 'thumb-requested' | 'thumb-cache' | 'thumb-extracted' | 'thumb-cancelled' |
    'thumb-paused' | 'thumb-refused' | 'thumb-budget' | 'thumb-unavailable' |
    // Feature switches when the player starts (src/custom/features.ts).
    'features';

export type UiDetails = Record<string, string | number | boolean | null | undefined>;

export type UiEvent = {
    event: UiEventName,
    at: number,
    jobId?: string,
    details: Record<string, string | number | boolean | null>,
};

const FLUSH_DELAY_MS = 500;
// The service takes at most 50 events per request.
const MAX_BATCH = 20;
// Events kept while the service does not answer; older ones go first.
const MAX_QUEUE = 200;
const MAX_STRING = 200;
const URL = /\b(?:[a-z][a-z0-9+.-]*:\/\/|data:|blob:|magnet:)\S*/gi;

// Plain values only; URLs masked, strings shortened, undefined left out.
export const cleanDetails = (details: UiDetails = {}): UiEvent['details'] => {
    const clean: UiEvent['details'] = {};
    for (const [key, value] of Object.entries(details)) {
        if (value === undefined) continue;
        if (typeof value === 'string') {
            clean[key] = value.replace(URL, '<url>').replace(/[\r\n]+/g, ' ').slice(0, MAX_STRING);
        } else if (typeof value === 'number') {
            clean[key] = Number.isFinite(value) ? Math.round(value * 1000) / 1000 : null;
        } else {
            clean[key] = value;
        }
    }
    return clean;
};

// Events of one click: tagged with the job id once the service gives it
// (the click itself is logged before), and numbered to tell runs apart.
export type UiRunLog = {
    log: (event: UiEventName, details?: UiDetails) => void,
    setJob: (jobId: string) => void,
};

export class UiLog {
    private queue: UiEvent[] = [];
    private timer: ReturnType<typeof setTimeout> | null = null;
    private runs = 0;

    constructor(private readonly send: (events: UiEvent[]) => Promise<unknown> | void,
        private readonly now: () => number = Date.now) {}

    run(): UiRunLog {
        const run = ++this.runs;
        const mine: UiEvent[] = [];
        let jobId: string | undefined;
        return {
            log: (event, details) => {
                const entry: UiEvent = { event, at: this.now(), jobId, details: cleanDetails({ run, ...details }) };
                mine.push(entry);
                if (mine.length > MAX_QUEUE) mine.shift();
                this.push(entry);
            },
            setJob: (id) => {
                jobId = id;
                // Events of this run not sent yet get the id too.
                for (const entry of mine) if (entry.jobId === undefined) entry.jobId = id;
            },
        };
    }

    flush() {
        if (this.timer !== null) clearTimeout(this.timer);
        this.timer = null;
        while (this.queue.length > 0) {
            const batch = this.queue.splice(0, MAX_BATCH);
            try {
                Promise.resolve(this.send(batch)).catch(() => undefined);
            } catch {
                // The log never breaks the sync.
            }
        }
    }

    private push(entry: UiEvent) {
        if (!isFeatureEnabled('uiLog')) return;
        this.queue.push(entry);
        if (this.queue.length > MAX_QUEUE) this.queue.splice(0, this.queue.length - MAX_QUEUE);
        if (this.queue.length >= MAX_BATCH) {
            this.flush();
        } else if (this.timer === null) {
            this.timer = setTimeout(() => this.flush(), FLUSH_DELAY_MS);
        }
    }
}
