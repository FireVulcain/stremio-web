// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.

import type { AlassMode } from './settings';
import type { VideoTarget } from './resolveVideo';
import type { UiEvent } from './uiLog';

export type CandidateSubtitle =
    { url: string, name?: string } |
    { bodyBase64: string, name?: string };

export type SyncPayload = {
    video: VideoTarget,
    subtitle: CandidateSubtitle,
    mode: AlassMode,
    options?: {
        sampleMinutes?: number,
        windowMinutes?: number,
    },
    // Audio track the player plays (rank among the audio tracks), used when
    // there is no text subtitle track to align on.
    audio?: {
        ordinal: number,
        lang?: string,
        label?: string,
    },
    // Player position: auto mode calibrates the scene being played first.
    position?: PlayerPosition,
};

export type PlayerPosition = {
    ms: number,
    playing: boolean,
};

export type SyncReport = {
    mode: AlassMode,
    stage: string,
    stageLabel: string,
    method: 'subtitles' | 'audio',
    correction: {
        ratio: number,
        ratioLabel: string | null,
        offsetMs: number,
        splits: number,
    },
    warnings: string[],
    cached?: boolean,
    // Set on a result handed over while the job goes on: scene, seek, progress, ahead.
    interim?: string,
    elapsedS: number,
};

export type JobResult = {
    summary: string,
    srtUrl: string,
    report: SyncReport,
};

// Meilleur FR (POST /best): one candidate as the service scored it.
export type BestCandidateReport = {
    index: number,
    origin: string,
    lang: string,
    error?: string,
    score?: number,
    match?: number,
    coverage?: number,
    forced?: boolean,
    simplicity?: number,
    already?: boolean,
    early?: boolean,
    offsetMs?: number,
    ratio?: number,
    splits?: number,
};

export type BestReport = {
    kind: 'best',
    trigger: 'auto' | 'click' | 'switch',
    summary: string,
    // Automatic search not run on this video (no Matroska timings, audio fallback).
    skipped?: string,
    reference?: string,
    tested?: number,
    limit?: number,
    winner?: number,
    // The winner already fell on the reference: select the original track.
    keepOriginal?: boolean,
    candidates?: BestCandidateReport[],
    requests?: number,
    elapsedS?: number,
};

export type BestPayload = {
    video: VideoTarget,
    candidates: { url: string, label?: string, origin?: string, lang?: string }[],
    max: number,
    trigger: 'auto' | 'click' | 'switch',
    audio?: SyncPayload['audio'],
    position?: PlayerPosition,
};

export type BestJob = Omit<Job, 'result' | 'interim'> & {
    result?: { summary: string, srtUrl: string | null, report: BestReport },
};

export type InterimResult = JobResult & {
    // Increases with each new result of the job.
    seq: number,
    reason: string,
};

export type Job = {
    jobId: string,
    status: 'queued' | 'running' | 'done' | 'error',
    step: string,
    // Current analysis: scene, ahead, behind (auto), samples-2, samples-4, window, zones or full.
    stage?: string | null,
    // Estimated seconds left for the current analysis, when the service knows.
    etaS?: number,
    error?: string,
    // Latest result to apply while the job goes on (auto mode).
    interim?: InterimResult,
    result?: JobResult,
};

export class ServiceError extends Error {}

// Contract with the service (routes, payloads, job fields): must match
// API_VERSION in autosync-service/autosync/config.py.
export const SERVICE_API_VERSION = 5;

export type Health = {
    up: boolean,
    // false when the service answers with another API version (or none).
    compatible: boolean,
    apiVersion?: number,
};

const POLL_INTERVAL_MS = 1000;
const REQUEST_TIMEOUT_MS = 10000;
// A full analysis of a remote file can take a long time; the service has its own timeouts.
const JOB_TIMEOUT_MS = 2 * 60 * 60 * 1000;

const request = async <T>(base: string, path: string, init: RequestInit = {}, signal?: AbortSignal): Promise<T> => {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    const abort = () => controller.abort();
    signal?.addEventListener('abort', abort);
    try {
        const response = await fetch(`${base.replace(/\/$/, '')}${path}`, {
            ...init,
            mode: 'cors',
            credentials: 'omit',
            signal: controller.signal,
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new ServiceError(typeof body.error === 'string' ? body.error : `Erreur ${response.status}`);
        }
        return body as T;
    } catch (error) {
        if (error instanceof ServiceError) {
            throw error;
        }
        if (signal?.aborted) {
            throw error;
        }
        throw new ServiceError('Service de synchro injoignable. Est-il lancé ?');
    } finally {
        clearTimeout(timeout);
        signal?.removeEventListener('abort', abort);
    }
};

export const checkHealth = async (base: string): Promise<Health> => {
    try {
        const health = await request<{ ok: boolean, apiVersion?: number }>(base, '/health');
        const apiVersion = typeof health.apiVersion === 'number' ? health.apiVersion : undefined;
        return { up: health.ok === true, compatible: apiVersion === SERVICE_API_VERSION, apiVersion };
    } catch {
        return { up: false, compatible: true };
    }
};

export const startBest = (base: string, payload: BestPayload, signal?: AbortSignal) => {
    return request<BestJob>(base, '/best', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    }, signal);
};

export const startSync = (base: string, payload: SyncPayload, signal?: AbortSignal) => {
    return request<Job>(base, '/sync', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    }, signal);
};

// The player moved (seek, or simply playback): the service reads next where it is.
export const sendPosition = (base: string, jobId: string, position: PlayerPosition, signal?: AbortSignal) => {
    return request<{ ok: boolean }>(base, `/jobs/${encodeURIComponent(jobId)}/position`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(position),
    }, signal);
};

const sleep = (ms: number, signal?: AbortSignal) => new Promise<void>((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener('abort', () => {
        clearTimeout(timer);
        reject(new DOMException('Aborted', 'AbortError'));
    }, { once: true });
});

export const waitForJob = async (base: string, job: Job, onUpdate: (job: Job) => void, signal?: AbortSignal): Promise<Job> => {
    const deadline = Date.now() + JOB_TIMEOUT_MS;
    let current = job;
    while (current.status === 'queued' || current.status === 'running') {
        onUpdate(current);
        if (Date.now() > deadline) {
            throw new ServiceError('La synchro prend trop de temps.');
        }
        await sleep(POLL_INTERVAL_MS, signal);
        current = await request<Job>(base, `/jobs/${encodeURIComponent(current.jobId)}`, {}, signal);
    }
    if (current.status === 'error') {
        throw new ServiceError(current.error ?? 'Échec de la synchro.');
    }
    return current;
};

// Sync events for the service log (see uiLog.ts). Fire and forget: an older
// service without /ui-log, or one that is down, is simply ignored.
export const sendUiEvents = async (base: string, events: UiEvent[]): Promise<void> => {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    try {
        await fetch(`${base.replace(/\/$/, '')}/ui-log`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ events }),
            mode: 'cors',
            credentials: 'omit',
            keepalive: true,
            signal: controller.signal,
        });
    } catch {
        // Nothing to do: the log never breaks the sync.
    } finally {
        clearTimeout(timeout);
    }
};

// The page reads the result itself (with its Origin) and hands the bytes to the
// player. Given a URL instead, the player would first ask the streaming server
// to convert it server-side, a request without Origin that the service refuses.
export const fetchResult = async (srtUrl: string, signal?: AbortSignal): Promise<ArrayBuffer> => {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    const abort = () => controller.abort();
    signal?.addEventListener('abort', abort);
    try {
        const response = await fetch(srtUrl, { mode: 'cors', credentials: 'omit', signal: controller.signal });
        if (!response.ok) {
            throw new ServiceError(`Lecture du résultat impossible (erreur ${response.status}).`);
        }
        return await response.arrayBuffer();
    } catch (error) {
        if (error instanceof ServiceError || signal?.aborted) {
            throw error;
        }
        throw new ServiceError('Service de synchro injoignable. Est-il lancé ?');
    } finally {
        clearTimeout(timeout);
        signal?.removeEventListener('abort', abort);
    }
};

const toBase64 = (buffer: ArrayBuffer) => {
    const bytes = new Uint8Array(buffer);
    let binary = '';
    for (let i = 0; i < bytes.length; i += 0x8000) {
        binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    }
    return btoa(binary);
};

type TrackLike = {
    url?: string | null,
    fallbackUrl?: string | null,
    buffer?: ArrayBuffer,
    label?: string | null,
    filename?: string,
};

export const candidateFromTrack = (track: TrackLike): CandidateSubtitle | null => {
    const name = track.filename ?? track.label ?? undefined;
    if (track.buffer instanceof ArrayBuffer) {
        return { bodyBase64: toBase64(track.buffer), name };
    }
    // fallbackUrl is the original addon URL when the player rewrote url through the streaming server.
    const url = [track.fallbackUrl, track.url].find((value) => typeof value === 'string' && /^https?:\/\//i.test(value));
    return url ? { url, name } : null;
};

// Seek-bar thumbnails (src/custom/thumbs, service thumbs.py).
export type ThumbStatus = 'ok' | 'cancelled' | 'busy' | 'unsupported' | 'disabled' | 'refused' | 'budget' | 'error';

export type ThumbPayload = {
    video: VideoTarget,
    budget: number,
    allowTorrent: boolean,
};

export type ThumbPrepare = {
    status: 'ready' | ThumbStatus,
    kind?: 'mkv' | 'mp4',
    durationMs?: number | null,
    keyframes?: number,
    cached?: boolean,
    requests?: number,
    bytes?: number,
    ms?: number,
    reason?: string,
    retryInS?: number,
};

export type ThumbFrame = {
    status: ThumbStatus,
    image?: string,
    source?: 'cache' | 'extracted',
    positionMs?: number,
    keyframeMs?: number,
    requests?: number,
    bytes?: number,
    ms?: number,
    reason?: string,
    retryInS?: number,
};

const post = <T>(base: string, path: string, body: unknown, signal?: AbortSignal) => request<T>(base, path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
}, signal);

export const prepareThumbs = (base: string, payload: ThumbPayload, signal?: AbortSignal) => (
    post<ThumbPrepare>(base, '/thumbs/prepare', payload, signal)
);

export const fetchThumb = (base: string, payload: ThumbPayload & { positionMs: number, gridMs: number, token: string },
    signal?: AbortSignal) => post<ThumbFrame>(base, '/thumbs/frame', payload, signal);

export const cancelThumbs = (base: string, token?: string) => (
    post<{ ok: boolean }>(base, '/thumbs/cancel', token ? { token } : {}).catch(() => undefined)
);
