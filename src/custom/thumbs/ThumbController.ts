// Fork addition: seek-bar thumbnails of one video, talking to the service.
// See CUSTOM.md ("Chantier miniatures").
//
// One controller per video (stream and link). It asks the service for the
// index when the video loads (so the first hover is immediate), then for one
// thumbnail at a time: a new request aborts the previous one, and the service
// drops a request that is no longer the latest before any read. Nothing while
// the player is loading (buffering). After a refusal, nothing until the delay
// the service gives. Events go to the UI log, never a URL.

import { cancelThumbs, checkHealth, fetchThumb, prepareThumbs, ThumbPayload } from '../autosync/client';
import type { VideoTarget } from '../autosync/resolveVideo';
import type { UiRunLog } from '../autosync/uiLog';
import { Availability, canExtract, gridPosition, ThumbMemory } from './thumbLogic';

export type ThumbSettings = {
    delayMs: number,
    gridS: number,
    budget: number,
    torrents: boolean,
};

type Listener = () => void;

let counter = 0;

export class ThumbController {
    readonly gridMs: number;
    readonly delayMs: number;
    availability: Availability = 'pending';
    private pausedUntil = 0;
    private buffering = false;
    private memory = new ThumbMemory();
    private inFlight: { token: string, abort: AbortController, position: number } | null = null;
    private listeners = new Set<Listener>();
    private disposed = false;
    private payload: ThumbPayload;

    constructor(
        target: VideoTarget,
        settings: ThumbSettings,
        private readonly serviceUrl: string,
        private readonly log: () => UiRunLog,
        torrent: boolean,
    ) {
        this.gridMs = settings.gridS * 1000;
        this.delayMs = settings.delayMs;
        this.payload = { video: target, budget: settings.budget, allowTorrent: settings.torrents };
        if (torrent && !settings.torrents) {
            this.availability = 'torrent';
        }
    }

    subscribe(listener: Listener) {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
    }

    private setAvailability(availability: Availability) {
        if (this.availability !== availability) {
            this.availability = availability;
            this.listeners.forEach((listener) => listener());
        }
    }

    // Shown at all? (a video without index shows the time only)
    get shown() {
        return this.availability === 'ready' || this.availability === 'pending' ||
            this.availability === 'budget' || this.availability === 'refused';
    }

    cached(ms: number) {
        return this.memory.get(gridPosition(ms, this.gridMs));
    }

    canExtract(now = Date.now()) {
        return canExtract(this.availability, this.pausedUntil, this.buffering, now);
    }

    async prepare() {
        if (this.availability === 'torrent') {
            this.log().log('thumb-unavailable', { reason: 'torrent' });
            return;
        }
        const health = await checkHealth(this.serviceUrl);
        if (this.disposed) return;
        if (!health.up || !health.compatible) {
            this.setAvailability(health.up ? 'incompatible' : 'offline');
            this.log().log('thumb-unavailable', { reason: health.up ? 'service incompatible' : 'service injoignable' });
            return;
        }
        try {
            const result = await prepareThumbs(this.serviceUrl, this.payload);
            if (this.disposed) return;
            if (result.status === 'ready') {
                this.setAvailability('ready');
                this.log().log('thumbs-index', {
                    kind: result.kind, keyframes: result.keyframes, cached: result.cached,
                    requests: result.requests, bytes: result.bytes, ms: result.ms,
                });
            } else {
                this.noteStatus(result.status, result.reason, result.retryInS);
            }
        } catch (error) {
            this.log().log('thumb-unavailable', { reason: (error as Error).message });
        }
    }

    private noteStatus(status: string, reason?: string, retryInS?: number) {
        if (status === 'refused') {
            this.pausedUntil = Date.now() + Math.max(1, retryInS ?? 30) * 1000;
            this.setAvailability('refused');
            this.log().log('thumb-refused', { reason, retryInS });
        } else if (status === 'budget') {
            this.setAvailability('budget');
            this.log().log('thumb-budget', { reason });
        } else if (status === 'unsupported' || status === 'disabled') {
            this.setAvailability(status === 'disabled' ? 'torrent' : 'unsupported');
            this.log().log('thumb-unavailable', { reason: reason ?? status });
        }
    }

    // The thumbnail of a hovered time, asked after the cursor stopped. null when
    // there is none to show (cancelled, busy, paused, refused...).
    async load(ms: number): Promise<string | null> {
        const position = gridPosition(ms, this.gridMs);
        const known = this.memory.get(position);
        if (known !== undefined) return known;
        if (!this.canExtract()) return null;
        if (this.inFlight?.position === position) return null;
        this.cancel('moved');
        counter += 1;
        const token = `${Date.now().toString(36)}${counter}`;
        const abort = new AbortController();
        this.inFlight = { token, abort, position };
        this.log().log('thumb-requested', { positionMs: position });
        try {
            const result = await fetchThumb(this.serviceUrl, { ...this.payload, positionMs: position, gridMs: this.gridMs, token },
                abort.signal);
            if (this.inFlight?.token === token) this.inFlight = null;
            if (result.status === 'ok' && result.image) {
                this.memory.set(position, result.image);
                if (this.availability === 'pending' || this.availability === 'refused') this.setAvailability('ready');
                if (result.source === 'cache') {
                    this.log().log('thumb-cache', { positionMs: position, where: 'disque' });
                } else {
                    this.log().log('thumb-extracted', {
                        positionMs: position, keyframeMs: result.keyframeMs, requests: result.requests,
                        bytes: result.bytes, ms: result.ms,
                    });
                }
                return result.image;
            }
            if (result.status === 'cancelled') {
                this.log().log('thumb-cancelled', { positionMs: position, by: 'service' });
            } else {
                this.noteStatus(result.status, result.reason, result.retryInS);
            }
            return null;
        } catch {
            if (this.inFlight?.token === token) this.inFlight = null;
            return null;
        }
    }

    logCacheHit(ms: number) {
        this.log().log('thumb-cache', { positionMs: gridPosition(ms, this.gridMs), where: 'page' });
    }

    // The cursor left or moved on: abort the request in flight.
    cancel(reason: 'moved' | 'left' | 'buffering' | 'closed') {
        const current = this.inFlight;
        if (current === null) return;
        this.inFlight = null;
        current.abort.abort();
        cancelThumbs(this.serviceUrl, current.token);
        this.log().log('thumb-cancelled', { positionMs: current.position, by: reason });
    }

    setBuffering(buffering: boolean) {
        if (buffering === this.buffering) return;
        this.buffering = buffering;
        if (buffering && this.shown) {
            this.cancel('buffering');
            this.log().log('thumb-paused', { reason: 'buffering' });
        }
    }

    dispose() {
        this.disposed = true;
        this.cancel('closed');
        this.listeners.clear();
    }
}
