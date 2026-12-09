// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.
//
// Wraps the subtitles menu props: adds `alassSync` (rendered by AlassSync),
// lists one synced entry per original track, and notes the tracks the user
// picks in the menu (a manual choice is the only thing that stops a sync from
// selecting its result). Every other upstream prop is left untouched.
//
// Features (src/custom/features.ts): "alassSync" (the sync button), "bestFr"
// (Meilleur FR, button and automatic search) and "bestAfterSwitch" (subtitle
// after a change of source). With the first two off, the menu props are
// returned as they are, the same object, and the service is never called.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { languages, useToast } from 'stremio/common';
import { candidateFromTrack, checkHealth, fetchResult, sendPosition, sendUiEvents, SERVICE_API_VERSION, ServiceError, startBest, startSync, waitForJob } from './client';
import type { BestJob, Health, InterimResult, Job, JobResult, PlayerPosition } from './client';
import { AutoTrigger, frenchCandidates, isFrench, MAX_WAIT_MS } from './bestFr';
import { findEquivalent, switchStore } from '../sources/sourceSwitch';
import type { SubtitleIntent } from '../sources/sourceSwitch';
import { isDrop, SyncedTracks, SyncRun } from './syncSession';
import { UiLog } from './uiLog';
import type { UiRunLog } from './uiLog';
import { resolveVideo } from './resolveVideo';
import type { StreamLike, StatisticsSelection } from './resolveVideo';
import { loadSettings, MODE_LABELS, MODE_TITLES, MODES, saveMode } from './settings';
import type { AlassMode } from './settings';
import { isFeatureEnabled } from '../features';
import { useFeatureState } from '../useFeatures';

export const TRACK_PREFIX = 'ALASS_';
const ORIGIN = 'SYNCHRO AUTO';

type Track = {
    id: string,
    lang: string,
    label?: string | null,
    origin?: string,
    url?: string | null,
    fallbackUrl?: string | null,
    buffer?: ArrayBuffer,
    filename?: string,
    embedded?: boolean,
};

type AudioTrack = {
    id: string,
    lang?: string | null,
    label?: string | null,
};

// Embedded tracks of the subtitles menu (useSubtitles), read for a change of source.
type EmbeddedProps = {
    subtitlesTracks?: { id: string, lang?: string | null }[],
    selectedSubtitlesTrackId?: string | null,
};

type MenuProps = {
    extraSubtitlesTracks: Track[],
    selectedExtraSubtitlesTrackId: string | null,
    onExtraSubtitlesTrackSelected: (track: Track | null) => void,
    onExtraSubtitlesDelayChanged: (delay: number) => void,
    // Embedded tracks: picking one is a manual choice too.
    onSubtitlesTrackSelected?: (track: unknown) => void,
};

type Args<P extends MenuProps> = {
    player: { selected: { stream: StreamLike } | null },
    video: {
        state: {
            stream: unknown | null,
            audioTracks?: AudioTrack[] | null,
            selectedAudioTrackId?: string | null,
            time?: number | null,
            paused?: boolean | null,
        },
        addExtraSubtitlesTracks: (tracks: Track[]) => void,
    },
    streamingServer: {
        selected: { transportUrl: string, statistics: StatisticsSelection } | null,
    },
    menuProps: P,
};

export type AlassSyncState = 'offline' | 'idle' | 'syncing' | 'done' | 'error';

// "Meilleur FR": picks and syncs the best French subtitle of the addons.
export type BestFrProps = {
    state: AlassSyncState,
    label: string,
    title: string,
    onClick: () => void,
};

// After a change of source (sources drawer): a prompt with one action
// (Meilleur FR in the audio fallback, Resynchroniser for another language).
export type SwitchPrompt = {
    message: string,
    actionLabel: string | null,
    onAction: () => void,
    onDismiss: () => void,
};

export type AlassSyncProps = {
    // null: feature "bestFr" off.
    best: BestFrProps | null,
    // false: feature "alassSync" off (Meilleur FR alone).
    syncEnabled: boolean,
    // Subtitle shown now, for a change of source (src/custom/sources).
    selectionIntent: () => SubtitleIntent,
    prompt: SwitchPrompt | null,
    state: AlassSyncState,
    label: string,
    title: string,
    mode: AlassMode,
    modeLabel: string,
    modeTitle: string,
    onClick: () => void,
    onModeChange: () => void,
};

// useToast declares show only; the provider also returns an id and removes by id.
// A synced track to select once stremio-video lists it.
type PendingSelection = {
    id: string,
    final: boolean,
    step?: number,
    at: number,
    log: UiRunLog,
};

// Kind of subtitle picked in the menu, for the service log (never an id or a URL).
type PickKind = 'off' | 'embedded' | 'synced-own' | 'synced-other' | 'source' | 'original';

type Toasts = {
    show: (options: { type: string, title: string, message?: string, timeout: number }) => unknown,
    remove?: (id: unknown) => void,
};

const TITLE = 'Synchro auto (alass)';
const BEST_TITLE = 'Meilleur FR';
// The progress toast is replaced when its text changes, at most this often.
const PROGRESS_REFRESH_MS = 10000;
// The position goes to the service on a seek (a jump of more than SEEK_MS from
// where playback should be) and at least every POSITION_REFRESH_MS.
const SEEK_MS = 5000;
const POSITION_REFRESH_MS = 15000;
const INTERIM_TITLES: Record<string, string> = {
    scene: 'Calé sur la scène en cours',
    seek: 'Calé sur la nouvelle position',
    ahead: 'Partie à venir calée',
};

const resultKey = (result: JobResult, fallback: string) =>
    /\/result\/([0-9a-f]+)\.srt$/.exec(result.srtUrl)?.[1] ?? fallback;

const remaining = (seconds: number) => {
    if (seconds < 60) return 'moins d\'1 min';
    return `environ ${Math.round(seconds / 60)} min`;
};

const errorName = (error: unknown) =>
    error instanceof ServiceError ? 'service' : error instanceof Error ? error.name : typeof error;

const shortLanguage = (lang: string) => {
    const language = languages.find(lang);
    return (language?.alpha2 ?? lang).toUpperCase();
};

// Audio track the player plays, for the audio fallback of the service. Embedded
// tracks are listed in container order, so the rank is ffmpeg's 0:a:N.
const selectedAudio = (tracks: AudioTrack[] | null | undefined, selectedId: string | null | undefined) => {
    if (!Array.isArray(tracks) || tracks.length === 0) return undefined;
    const ordinal = tracks.findIndex((track) => track.id === selectedId);
    if (ordinal < 0) return undefined;
    const track = tracks[ordinal];
    return {
        ordinal,
        lang: typeof track.lang === 'string' && track.lang ? track.lang : undefined,
        label: typeof track.label === 'string' && track.label ? track.label : undefined,
    };
};

const useAlassSync = <P extends MenuProps>({ player, video, streamingServer, menuProps }: Args<P>): P & { alassSync?: AlassSyncProps } => {
    const toast = useToast();
    const features = useFeatureState();
    const syncOn = isFeatureEnabled('alassSync', features);
    const bestOn = isFeatureEnabled('bestFr', features);
    const afterSwitchOn = isFeatureEnabled('bestAfterSwitch', features);
    const active = syncOn || bestOn;
    const [settings] = useState(loadSettings);
    const [mode, setMode] = useState<AlassMode>(settings.mode);
    const [state, setState] = useState<AlassSyncState>('idle');
    const [step, setStep] = useState<string | null>(null);
    const [serviceUp, setServiceUp] = useState<boolean | null>(null);
    // API version of an incompatible service (null: none given); undefined when compatible.
    const [incompatible, setIncompatible] = useState<number | null | undefined>(undefined);
    const warnedIncompatible = useRef(false);
    const abortRef = useRef<AbortController | null>(null);
    // Synced tracks of this video: the original each one was made from (to
    // re-sync from the original) and which ones the menu lists.
    const synced = useRef(new SyncedTracks<Track>());
    const [syncedVersion, setSyncedVersion] = useState(0);
    // The latest run, told about the tracks the user picks in the menu.
    const activeRun = useRef<SyncRun | null>(null);
    const pendingSelection = useRef<PendingSelection | null>(null);
    // Sync events for the service log (uiLog.ts), and the log of the latest run.
    const [uiLog] = useState(() => new UiLog((events) => sendUiEvents(settings.serviceUrl, events)));
    const activeLog = useRef<UiRunLog | null>(null);
    const lastPick = useRef<PickKind | null>(null);
    // Meilleur FR: its own run, state and abort; the automatic search once per
    // video, never after a manual choice (menu pick or a sync click).
    const [bestState, setBestState] = useState<AlassSyncState>('idle');
    const [bestStep, setBestStep] = useState<string | null>(null);
    const bestAbort = useRef<AbortController | null>(null);
    const bestRun = useRef<SyncRun | null>(null);
    const autoTrigger = useRef(new AutoTrigger());
    const manualThisVideo = useRef(false);
    // Change of source: what to do with the subtitle shown before it.
    const switchIntent = useRef<SubtitleIntent | null>(null);
    const switchTrigger = useRef(new AutoTrigger());
    const [prompt, setPrompt] = useState<SwitchPrompt | null>(null);
    const menuPropsRef = useRef(menuProps);
    menuPropsRef.current = menuProps;
    const videoStateRef = useRef(video.state);
    videoStateRef.current = video.state;

    const stream = player.selected?.stream ?? null;
    const videoStream = video.state.stream;

    // Service and UI must speak the same API: otherwise a clear toast, once.
    const onHealth = useCallback((health: Health) => {
        setServiceUp(health.up);
        if (health.up && !health.compatible) {
            setIncompatible(health.apiVersion ?? null);
            if (!warnedIncompatible.current) {
                warnedIncompatible.current = true;
                toast.show({
                    type: 'error',
                    title: TITLE,
                    message: `Service de synchro incompatible avec cette interface (API ${health.apiVersion ?? 'inconnue'}, ` +
                        `attendue ${SERVICE_API_VERSION}). Mets à jour le service (update-service.ps1) puis relance Stremio.`,
                    timeout: 15000,
                });
            }
        } else if (health.up) {
            setIncompatible(undefined);
        }
        return health.up && health.compatible;
    }, [toast]);

    useEffect(() => {
        if (!active) return undefined;
        let cancelled = false;
        checkHealth(settings.serviceUrl).then((health) => {
            if (!cancelled) onHealth(health);
        });
        return () => {
            cancelled = true;
        };
    }, [active, settings.serviceUrl, videoStream, onHealth]);

    useEffect(() => {
        abortRef.current?.abort();
        abortRef.current = null;
        synced.current.clear();
        setSyncedVersion((version) => version + 1);
        activeRun.current = null;
        activeLog.current = null;
        lastPick.current = null;
        pendingSelection.current = null;
        setState('idle');
        setStep(null);
        bestAbort.current?.abort();
        bestAbort.current = null;
        bestRun.current = null;
        autoTrigger.current = new AutoTrigger();
        manualThisVideo.current = false;
        setBestState('idle');
        setBestStep(null);
        setPrompt(null);
        switchTrigger.current = new AutoTrigger();
        // A change of source made in the drawer: the subtitle of the old one.
        const intent = videoStream && afterSwitchOn ? switchStore.takeSubtitle(stream, Date.now()) : null;
        switchIntent.current = intent;
        if (intent !== null) {
            // The choice made on the old source stands: no automatic Meilleur FR
            // over another language or "none" picked by hand; French gets its own
            // run below (like a click).
            manualThisVideo.current = intent.kind === 'other' || intent.kind === 'fr' || intent.manual;
            autoTrigger.current.cancel();
        }
        // stream: read with videoStream, which changes with it.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [videoStream]);

    useEffect(() => () => {
        abortRef.current?.abort();
        bestAbort.current?.abort();
        uiLog.flush();
    }, [uiLog]);

    // Select the synced track once stremio-video lists it.
    useEffect(() => {
        const pending = pendingSelection.current;
        if (pending === null) return;
        const props = menuPropsRef.current;
        const track = props.extraSubtitlesTracks.find((candidate) => candidate.id === pending.id);
        if (track) {
            pendingSelection.current = null;
            props.onExtraSubtitlesTrackSelected(track);
            // The offset is in the file now: drop any manual delay.
            props.onExtraSubtitlesDelayChanged(0);
            pending.log.log('track-selected', { final: pending.final, step: pending.step, waitedMs: Date.now() - pending.at });
        }
    }, [menuProps.extraSubtitlesTracks]);

    const run = useCallback(async (override?: Track) => {
        const props = menuPropsRef.current;
        const log = uiLog.run();
        const playerPosition = (): PlayerPosition | undefined => {
            const { time, paused } = videoStateRef.current;
            return typeof time === 'number' && Number.isFinite(time) ? { ms: Math.max(0, Math.round(time)), playing: paused === false } : undefined;
        };
        const selected = override ?? props.extraSubtitlesTracks.find((track) => track.id === props.selectedExtraSubtitlesTrackId);
        const source = selected ? synced.current.sourceOf(selected.id) ?? selected : null;
        if (!source) {
            log.log('click', { mode, started: false, why: 'no-source', embedded: props.selectedExtraSubtitlesTrackId === null });
            toast.show({
                type: 'info',
                title: TITLE,
                message: 'Sélectionne d\'abord un sous-titre externe (addon, OpenSubtitles, fichier ou URL).',
                timeout: 5000,
            });
            return;
        }
        const target = resolveVideo(stream, streamingServer.selected?.transportUrl, streamingServer.selected?.statistics);
        const candidate = candidateFromTrack(source);
        const audio = selectedAudio(video.state.audioTracks, video.state.selectedAudioTrackId);
        const position = playerPosition();
        log.log('click', {
            mode,
            started: Boolean(target && candidate),
            why: !target ? 'unsupported-stream' : !candidate ? 'unreadable-subtitle' : undefined,
            positionMs: position?.ms,
            playing: position?.playing,
            lang: source.lang,
            origin: source.origin,
            subKind: candidate ? 'url' in candidate ? 'url' : 'file' : undefined,
            audioOrdinal: audio?.ordinal,
            resync: selected !== source,
            replaces: abortRef.current !== null,
        });
        if (!target || !candidate) {
            toast.show({
                type: 'error',
                title: TITLE,
                message: !target ? 'Flux non pris en charge.' : 'Impossible de lire ce sous-titre.',
                timeout: 5000,
            });
            return;
        }

        abortRef.current?.abort();
        const controller = new AbortController();
        abortRef.current = controller;
        // The user picked this subtitle to sync: no automatic Meilleur FR over it.
        manualThisVideo.current = true;
        autoTrigger.current.cancel();
        const session = new SyncRun(source.id);
        activeRun.current = session;
        activeLog.current = log;
        lastPick.current = null;
        setState('syncing');
        setStep('Envoi au service');
        // Where the run was, for the log of an error or an abort.
        let phase = 'start';
        try {
            const options = mode === 'samples' ?
                { sampleMinutes: settings.sampleMinutes }
                :
                mode === 'window' ? { windowMinutes: settings.windowMinutes } : undefined;
            const clickedAt = Date.now();
            const started = await startSync(settings.serviceUrl, { video: target, subtitle: candidate, mode, options, audio, position }, controller.signal);
            setServiceUp(true);
            log.setJob(started.jobId);
            log.log('job-started', { status: started.status, afterMs: Date.now() - clickedAt });
            phase = 'job';
            const toasts = toast as unknown as Toasts;

            const addTrack = (key: string, buffer: ArrayBuffer, step?: number) => {
                const id = `${TRACK_PREFIX}${key}`;
                const track: Track = {
                    id,
                    url: null,
                    buffer,
                    filename: `${key}.srt`,
                    lang: source.lang,
                    label: `${shortLanguage(source.lang)} · synchro auto${step ? ` (partiel ${step})` : ''}`,
                    origin: ORIGIN,
                };
                synced.current.add(id, source);
                video.addExtraSubtitlesTracks([track]);
                setSyncedVersion((version) => version + 1);
                return id;
            };

            // One progress toast at a time, replaced when the step or the time
            // left changes (at most every PROGRESS_REFRESH_MS, or on a new stage).
            let progressToast: unknown = null;
            let lastStage: string | null = null;
            let lastText = '';
            let lastShown = 0;
            const showProgress = (text: string, force: boolean) => {
                const now = Date.now();
                if (text === lastText || (!force && now - lastShown < PROGRESS_REFRESH_MS)) return;
                if (progressToast !== null) toasts.remove?.(progressToast);
                progressToast = toasts.show({ type: 'info', title: TITLE, message: text, timeout: PROGRESS_REFRESH_MS + 5000 });
                lastText = text;
                lastShown = now;
            };
            const clearProgress = () => {
                if (progressToast !== null) toasts.remove?.(progressToast);
                progressToast = null;
            };

            // What the run adds and selects is decided by `session` (syncSession.ts):
            // a partial result that arrives after the end of the job is dropped, the
            // final one always replaces a partial, and only a track the user picked
            // in the menu stops the selection.
            let interimSeq = 0;
            let interimLoading = false;
            // Partial results seen in the job status, for the log: each one ends
            // up applied or ignored (superseded by a newer one, late, ...).
            let seenSeq = 0;
            let waiting: number[] = [];
            let failedSeq = 0;
            const ignoreWaiting = (below: number, why: string) => {
                for (const seq of waiting.filter((other) => other < below)) log.log('partial-ignored', { seq, why });
                waiting = waiting.filter((other) => other >= below);
            };
            const apply = (key: string, buffer: ArrayBuffer, final: boolean) => {
                const offer = session.offer(`${TRACK_PREFIX}${key}`, buffer, final);
                if (isDrop(offer)) return offer;
                const id = addTrack(key, buffer, offer.step);
                if (offer.select) pendingSelection.current = { id, final, step: offer.step, at: Date.now(), log };
                return offer;
            };
            const applyInterim = async (result: InterimResult) => {
                interimLoading = true;
                ignoreWaiting(result.seq, 'superseded');
                waiting = waiting.filter((other) => other !== result.seq);
                try {
                    const buffer = await fetchResult(result.srtUrl, controller.signal);
                    if (controller.signal.aborted || session.finished) {
                        log.log('partial-ignored', { seq: result.seq, why: controller.signal.aborted ? 'aborted' : 'late' });
                        return;
                    }
                    interimSeq = result.seq;
                    const title = INTERIM_TITLES[result.reason];
                    const offer = apply(resultKey(result, `${started.jobId}i${result.seq}`), buffer, false);
                    if (isDrop(offer)) {
                        log.log('partial-ignored', { seq: result.seq, why: offer.dropped });
                    } else {
                        log.log('partial-applied', { seq: result.seq, step: offer.step, selected: offer.select, reason: result.reason });
                    }
                    if (title) {
                        clearProgress();
                        toasts.show({ type: 'info', title, message: result.summary, timeout: 6000 });
                    }
                } catch (error) {
                    // The next result or the final one will come: not fatal.
                    if (controller.signal.aborted) {
                        log.log('partial-ignored', { seq: result.seq, why: 'aborted' });
                    } else {
                        console.warn('alass: interim result not loaded', error);
                        // Retried on the next poll: logged once.
                        if (failedSeq !== result.seq) {
                            failedSeq = result.seq;
                            log.log('partial-ignored', { seq: result.seq, why: 'load-failed', error: errorName(error),
                                message: error instanceof Error ? error.message : undefined });
                        }
                    }
                } finally {
                    interimLoading = false;
                }
            };

            // Player position for the service: on a seek, and every POSITION_REFRESH_MS.
            let sent = position ? { ...position, at: Date.now() } : null;
            const followPlayer = (jobId: string) => {
                const now = playerPosition();
                if (!now) return;
                const expected = sent ? sent.ms + (sent.playing ? Date.now() - sent.at : 0) : null;
                const jumped = expected !== null && Math.abs(now.ms - expected) > SEEK_MS;
                if (!jumped && sent && now.playing === sent.playing && Date.now() - sent.at < POSITION_REFRESH_MS) return;
                if (jumped && expected !== null) log.log('seek', { fromMs: Math.round(expected), toMs: now.ms, playing: now.playing });
                sent = { ...now, at: Date.now() };
                sendPosition(settings.serviceUrl, jobId, now, controller.signal).catch(() => undefined);
            };

            const onUpdate = (current: Job) => {
                const stepName = current.step.split(' : ')[0];
                const eta = typeof current.etaS === 'number' ? ` · reste ${remaining(current.etaS)}` : '';
                setStep(`${current.step}${eta}`);
                const newStage = Boolean(current.stage) && current.stage !== lastStage;
                if (newStage) lastStage = current.stage ?? null;
                if (current.status === 'running' && current.stage !== 'scene' && (newStage || eta)) {
                    showProgress(`${session.showsPartial ? 'Calage en cours' : 'Étape'} : ${stepName}${eta}`, newStage);
                }
                if (current.status === 'running') followPlayer(current.jobId);
                if (current.interim && current.interim.seq > seenSeq) {
                    const { correction } = current.interim.report;
                    seenSeq = current.interim.seq;
                    waiting.push(seenSeq);
                    log.log('partial-received', {
                        seq: seenSeq,
                        reason: current.interim.reason,
                        stage: current.stage,
                        afterMs: Date.now() - clickedAt,
                        offsetMs: correction.offsetMs,
                        ratio: correction.ratio,
                        splits: correction.splits,
                    });
                }
                // A fast final result makes partial ones useless: wait interimDelayMs first.
                if (current.interim && current.interim.seq > interimSeq && !interimLoading &&
                    Date.now() - clickedAt >= settings.interimDelayMs) {
                    applyInterim(current.interim);
                }
            };
            const job: Job = await waitForJob(settings.serviceUrl, started, onUpdate, controller.signal);
            // From here on, a partial result still downloading is dropped.
            session.jobDone();
            ignoreWaiting(Infinity, 'late');
            clearProgress();
            if (controller.signal.aborted) {
                log.log('aborted', { phase });
                return;
            }
            if (!job.result) throw new ServiceError('Le service n\'a pas renvoyé de résultat.');
            const { report } = job.result;
            log.log('final-received', {
                stage: report.stage,
                method: report.method,
                cached: report.cached === true,
                warnings: report.warnings.length,
                offsetMs: report.correction.offsetMs,
                ratio: report.correction.ratio,
                splits: report.correction.splits,
                elapsedS: report.elapsedS,
                afterMs: Date.now() - clickedAt,
            });
            phase = 'final';

            const buffer = await fetchResult(job.result.srtUrl, controller.signal);
            if (controller.signal.aborted) {
                log.log('aborted', { phase });
                return;
            }
            const { warnings, cached } = report;
            const replacesPartial = session.showsPartial;
            const offer = apply(resultKey(job.result, job.jobId), buffer, true);
            if (isDrop(offer)) {
                log.log('final-applied', { added: false, why: offer.dropped });
            } else {
                log.log('final-applied', { added: true, selected: offer.select, replacesPartial });
                if (!offer.select) log.log('final-not-selected', { pick: lastPick.current, replacesPartial });
            }
            phase = 'done';
            const notSelected = session.overridden ?
                ['Ajouté sans être sélectionné : tu as choisi un autre sous-titre entre-temps.'] : [];
            toasts.show({
                type: warnings.length > 0 || notSelected.length > 0 ? 'info' : 'success',
                title: replacesPartial ? 'Sous-titres synchronisés (définitif)' :
                    cached ? 'Sous-titres synchronisés (cache)' : 'Sous-titres synchronisés',
                message: [job.result.summary, ...notSelected, ...warnings].join('\n'),
                timeout: warnings.length > 0 || notSelected.length > 0 ? 10000 : 6000,
            });
            setState('done');
            setStep(null);
        } catch (error) {
            if (controller.signal.aborted) {
                log.log('aborted', { phase });
                return;
            }
            const message = error instanceof ServiceError ? error.message : 'Erreur inattendue.';
            log.log('error', { message, phase, error: errorName(error),
                detail: !(error instanceof ServiceError) && error instanceof Error ? error.message : undefined });
            if (message.includes('injoignable')) setServiceUp(false);
            setState('error');
            setStep(null);
            toast.show({ type: 'error', title: TITLE, message, timeout: 8000 });
        } finally {
            if (abortRef.current === controller) abortRef.current = null;
        }
    }, [mode, settings, stream, streamingServer.selected, toast, uiLog, video]);

    const runBest = useCallback(async (trigger: 'auto' | 'click' | 'switch') => {
        const props = menuPropsRef.current;
        const log = uiLog.run();
        const offered = frenchCandidates(props.extraSubtitlesTracks, TRACK_PREFIX, 100);
        const candidates = offered.slice(0, settings.bestMax);
        const toasts = toast as unknown as Toasts;
        if (candidates.length === 0) {
            log.log('best-skipped', { trigger, why: 'no-candidate' });
            if (trigger !== 'auto') {
                toasts.show({ type: 'info', title: BEST_TITLE, message: 'Aucun sous-titre FR proposé par les addons pour cette vidéo.', timeout: 6000 });
            }
            return;
        }
        if (trigger === 'auto' && manualThisVideo.current) {
            log.log('best-skipped', { trigger, why: 'manual-choice' });
            return;
        }
        const target = resolveVideo(stream, streamingServer.selected?.transportUrl, streamingServer.selected?.statistics);
        if (!target) {
            log.log('best-skipped', { trigger, why: 'unsupported-stream' });
            if (trigger !== 'auto') toasts.show({ type: 'error', title: BEST_TITLE, message: 'Flux non pris en charge.', timeout: 5000 });
            return;
        }
        const { time, paused } = videoStateRef.current;
        const position = typeof time === 'number' && Number.isFinite(time) ? { ms: Math.max(0, Math.round(time)), playing: paused === false } : undefined;
        const audio = selectedAudio(video.state.audioTracks, video.state.selectedAudioTrackId);
        log.log('best-start', {
            trigger,
            offered: offered.length,
            asked: candidates.length,
            max: settings.bestMax,
            openSubtitles: candidates.filter((candidate) => /opensubtitles/i.test(candidate.origin)).length,
            positionMs: position?.ms,
        });
        bestAbort.current?.abort();
        const controller = new AbortController();
        bestAbort.current = controller;
        const session = new SyncRun(null);
        bestRun.current = session;
        setBestState('syncing');
        setBestStep('Meilleur FR : envoi au service');
        try {
            const started = await startBest(settings.serviceUrl, {
                video: target,
                candidates: candidates.map(({ url, label, origin, lang }) => ({ url, label, origin, lang })),
                max: settings.bestMax,
                trigger,
                audio,
                position,
            }, controller.signal);
            setServiceUp(true);
            log.setJob(started.jobId);
            const job = await waitForJob(settings.serviceUrl, started as unknown as Job, (current) => {
                setBestStep(current.step);
            }, controller.signal) as unknown as BestJob;
            session.jobDone();
            if (controller.signal.aborted) return;
            if (!job.result) throw new ServiceError('Le service n\'a pas renvoyé de résultat.');
            const { report } = job.result;
            if (report.skipped) {
                log.log('best-skipped', { trigger, why: report.skipped });
                setBestState('idle');
                setBestStep(null);
                if (trigger === 'switch') {
                    // Audio fallback on the new source: only on an explicit click.
                    setPrompt({
                        message: 'Nouvelle source sans piste de sous-titres de référence : Meilleur FR passerait par l\'audio, il ne se lance pas tout seul.',
                        actionLabel: 'Meilleur FR',
                        onAction: () => bestClickRef.current(),
                        onDismiss: () => setPrompt(null),
                    });
                    log.log('source-subtitles', { action: 'prompt-best', why: report.skipped });
                }
                return;
            }
            for (const scored of report.candidates ?? []) {
                log.log('best-candidate', {
                    rank: scored.index,
                    origin: scored.origin,
                    lang: scored.lang,
                    error: scored.error,
                    score: scored.score,
                    match: scored.match,
                    coverage: scored.coverage,
                    simplicity: scored.simplicity,
                    already: scored.already,
                    forced: scored.forced,
                    offsetMs: scored.offsetMs,
                    splits: scored.splits,
                });
            }
            const winner = candidates[report.winner ?? -1];
            if (!winner) throw new ServiceError('Résultat Meilleur FR incomplet.');
            // A manual choice is never overridden: during the search (any trigger),
            // or since the video loaded (automatic search).
            const select = !session.overridden && !(trigger === 'auto' && manualThisVideo.current);
            let selectedId: string;
            if (report.keepOriginal || !job.result.srtUrl) {
                selectedId = winner.track.id;
                if (select) {
                    props.onExtraSubtitlesTrackSelected(winner.track);
                    props.onExtraSubtitlesDelayChanged(0);
                }
            } else {
                const buffer = await fetchResult(job.result.srtUrl, controller.signal);
                if (controller.signal.aborted) return;
                const key = /\/result\/([0-9a-f]+)\.srt$/.exec(job.result.srtUrl)?.[1] ?? `${job.jobId}best`;
                selectedId = `${TRACK_PREFIX}${key}`;
                session.offer(selectedId, buffer, true);
                synced.current.add(selectedId, winner.track);
                video.addExtraSubtitlesTracks([{
                    id: selectedId,
                    url: null,
                    buffer,
                    filename: `${key}.srt`,
                    lang: winner.track.lang,
                    label: `${shortLanguage(winner.track.lang)} · meilleur FR (synchro auto)`,
                    origin: ORIGIN,
                }]);
                setSyncedVersion((version) => version + 1);
                if (select) pendingSelection.current = { id: selectedId, final: true, at: Date.now(), log };
            }
            log.log('best-chosen', {
                trigger,
                rank: winner ? report.winner : undefined,
                origin: winner.origin,
                keepOriginal: report.keepOriginal === true,
                tested: report.tested,
                limit: report.limit,
                selected: select,
                reference: report.reference,
                requests: report.requests,
                elapsedS: report.elapsedS,
            });
            const notSelected = select ? [] : ['Ajouté sans être sélectionné : tu as choisi un autre sous-titre.'];
            toasts.show({
                type: notSelected.length > 0 ? 'info' : 'success',
                title: BEST_TITLE,
                message: [report.summary, ...notSelected].join('\n'),
                timeout: 8000,
            });
            setBestState('done');
            setBestStep(null);
        } catch (error) {
            if (controller.signal.aborted) return;
            const message = error instanceof ServiceError ? error.message : 'Erreur inattendue.';
            log.log('best-error', { trigger, message, error: errorName(error) });
            if (message.includes('injoignable')) setServiceUp(false);
            setBestState('error');
            setBestStep(null);
            if (trigger !== 'auto') toast.show({ type: 'error', title: BEST_TITLE, message, timeout: 8000 });
        } finally {
            if (bestAbort.current === controller) bestAbort.current = null;
        }
    }, [settings, stream, streamingServer.selected, toast, uiLog, video]);

    const onBestClick = useCallback(() => {
        if (bestState === 'syncing') return;
        setPrompt(null);
        autoTrigger.current.cancel();
        checkHealth(settings.serviceUrl).then((health) => {
            warnedIncompatible.current = false;
            if (onHealth(health)) runBest('click');
            else if (!health.up) toast.show({
                type: 'error',
                title: BEST_TITLE,
                message: `Service injoignable sur ${settings.serviceUrl}. Lance-le puis réessaie.`,
                timeout: 8000,
            });
        });
    }, [bestState, onHealth, runBest, settings.serviceUrl, toast]);
    const bestClickRef = useRef(onBestClick);
    bestClickRef.current = onBestClick;

    // After a change of source with a French subtitle shown: Meilleur FR again,
    // like a click (indexed or not), once the addons' French list settles;
    // the service skips the audio fallback ("switch"), answered by a prompt.
    useEffect(() => {
        const intent = switchIntent.current;
        if (!bestOn || !videoStream || intent?.kind !== 'fr') return undefined;
        const trigger = switchTrigger.current;
        const urls = frenchCandidates(menuProps.extraSubtitlesTracks, TRACK_PREFIX, settings.bestMax).map((candidate) => candidate.url);
        const delay = trigger.observe(urls, Date.now()) ?? (trigger.done ? null : MAX_WAIT_MS);
        if (delay === null) return undefined;
        const timer = setTimeout(() => {
            if (switchTrigger.current !== trigger || trigger.done) return;
            const ready = trigger.ready(Date.now());
            if (!ready && urls.length > 0) return;
            trigger.cancel();
            switchIntent.current = null;
            uiLog.run().log('source-subtitles', { action: 'best', from: intent.from, candidates: urls.length });
            checkHealth(settings.serviceUrl).then((health) => {
                if (switchTrigger.current === trigger && onHealth(health)) runBest('switch');
            });
        }, delay);
        return () => clearTimeout(timer);
    }, [bestOn, menuProps.extraSubtitlesTracks, videoStream, settings, onHealth, runBest, uiLog]);

    // After a change of source with another language shown: offer to sync its
    // equivalent on the new source (same addon URL, else language and addon).
    useEffect(() => {
        const intent = switchIntent.current;
        if (!syncOn || !videoStream || intent?.kind !== 'other') return undefined;
        const log = uiLog.run();
        if (intent.embedded) {
            // Embedded tracks come with the new file: nothing to sync.
            switchIntent.current = null;
            log.log('source-subtitles', { action: 'none', lang: intent.lang, embedded: true });
            return undefined;
        }
        const tracks = menuProps.extraSubtitlesTracks.filter((track) => !track.id.startsWith(TRACK_PREFIX));
        const equivalent = findEquivalent(tracks, intent);
        const offer = (track: Track | null) => {
            switchIntent.current = null;
            log.log('source-subtitles', { action: track ? 'prompt-resync' : 'no-equivalent', lang: intent.lang, origin: intent.origin });
            setPrompt(track ? {
                message: `Sous-titre ${shortLanguage(intent.lang)} (${intent.origin ?? 'addon'}) : il était calé sur l'ancienne source.`,
                actionLabel: 'Resynchroniser',
                onAction: () => {
                    setPrompt(null);
                    log.log('source-subtitles', { action: 'resync', lang: intent.lang });
                    menuPropsRef.current.onExtraSubtitlesTrackSelected(track);
                    syncRef.current(track);
                },
                onDismiss: () => setPrompt(null),
            } : {
                message: `Sous-titre ${shortLanguage(intent.lang)} introuvable dans la nouvelle source : choisis-le dans le menu des sous-titres puis Synchro auto.`,
                actionLabel: null,
                onAction: () => setPrompt(null),
                onDismiss: () => setPrompt(null),
            });
        };
        if (equivalent) {
            offer(equivalent);
            return undefined;
        }
        const timer = setTimeout(() => {
            if (switchIntent.current === intent) offer(null);
        }, MAX_WAIT_MS);
        return () => clearTimeout(timer);
    }, [syncOn, menuProps.extraSubtitlesTracks, videoStream, uiLog]);

    // Automatic search when a video loads, once the addons' French list settles.
    // The service runs it only when the reference has Matroska timings (no
    // request per candidate); otherwise it answers "skipped" at once.
    useEffect(() => {
        if (!bestOn || !settings.bestAuto || !videoStream) return undefined;
        const trigger = autoTrigger.current;
        const urls = frenchCandidates(menuProps.extraSubtitlesTracks, TRACK_PREFIX, settings.bestMax).map((candidate) => candidate.url);
        const delay = trigger.observe(urls, Date.now());
        if (delay === null) return undefined;
        const timer = setTimeout(() => {
            if (autoTrigger.current !== trigger || !trigger.ready(Date.now())) return;
            if (manualThisVideo.current) {
                uiLog.run().log('best-skipped', { trigger: 'auto', why: 'manual-choice' });
                return;
            }
            checkHealth(settings.serviceUrl).then((health) => {
                if (autoTrigger.current === trigger && onHealth(health)) runBest('auto');
            });
        }, delay);
        return () => clearTimeout(timer);
    }, [bestOn, menuProps.extraSubtitlesTracks, videoStream, settings, onHealth, runBest, uiLog]);

    const syncRef = useRef<(track?: Track) => void>(() => undefined);
    const onClick = useCallback(() => {
        if (state === 'syncing') return;
        setPrompt(null);
        if (serviceUp === false || incompatible !== undefined) {
            checkHealth(settings.serviceUrl).then((health) => {
                warnedIncompatible.current = false;
                if (onHealth(health)) run();
                else if (!health.up) toast.show({
                    type: 'error',
                    title: TITLE,
                    message: `Service injoignable sur ${settings.serviceUrl}. Lance-le puis réessaie.`,
                    timeout: 8000,
                });
            });
            return;
        }
        run();
    }, [incompatible, onHealth, run, serviceUp, settings.serviceUrl, state, toast]);
    // Resynchroniser (after a change of source): the sync of a given track.
    syncRef.current = (track?: Track) => {
        checkHealth(settings.serviceUrl).then((health) => {
            warnedIncompatible.current = false;
            if (onHealth(health)) run(track);
        });
    };

    // Subtitle shown now: what a change of source carries to the new player.
    const selectionIntent = useCallback((): SubtitleIntent => {
        const props = menuPropsRef.current as P & EmbeddedProps;
        const extra = props.extraSubtitlesTracks.find((track) => track.id === props.selectedExtraSubtitlesTrackId);
        if (extra) {
            const source = synced.current.sourceOf(extra.id) ?? extra;
            if (isFrench(source.lang)) return { kind: 'fr', from: source === extra && !extra.id.startsWith(TRACK_PREFIX) ? 'addon' : 'synced' };
            return { kind: 'other', lang: source.lang, embedded: false, url: source.fallbackUrl ?? source.url ?? null, origin: source.origin ?? null, label: source.label ?? null };
        }
        const embedded = props.subtitlesTracks?.find((track) => track.id === props.selectedSubtitlesTrackId);
        if (embedded) {
            return isFrench(embedded.lang) ? { kind: 'fr', from: 'embedded' } : { kind: 'other', lang: embedded.lang ?? '', embedded: true };
        }
        return { kind: 'none', manual: manualThisVideo.current };
    }, []);

    const onModeChange = useCallback(() => {
        setMode((current) => {
            const next = MODES[(MODES.indexOf(current) + 1) % MODES.length];
            saveMode(next);
            return next;
        });
    }, []);

    const displayState: AlassSyncState = (serviceUp === false || incompatible !== undefined) && state !== 'syncing' ? 'offline' : state;
    const label = displayState === 'syncing' ?
        step ?? 'Synchro en cours'
        :
        displayState === 'offline' ?
            incompatible !== undefined ? 'Service alass à mettre à jour' : 'Service alass arrêté'
            :
            displayState === 'done' ? 'Resynchroniser (alass)' : 'Synchro auto (alass)';

    const bestDisplay: AlassSyncState = (serviceUp === false || incompatible !== undefined) && bestState !== 'syncing' ? 'offline' : bestState;
    const best = useMemo<BestFrProps | null>(() => !bestOn ? null : ({
        state: bestDisplay,
        label: bestDisplay === 'syncing' ? bestStep ?? 'Meilleur FR en cours' : bestDisplay === 'done' ? 'Meilleur FR (relancer)' : 'Meilleur FR',
        title: bestDisplay === 'offline' ?
            'Service de synchro injoignable ou à mettre à jour'
            :
            `Choisit et synchronise le meilleur sous-titre FR des addons (jusqu'à ${settings.bestMax} testés)`,
        onClick: onBestClick,
    }), [bestOn, bestDisplay, bestStep, onBestClick, settings.bestMax]);

    const alassSync = useMemo<AlassSyncProps>(() => ({
        best,
        syncEnabled: syncOn,
        selectionIntent,
        prompt,
        state: displayState,
        label,
        title: displayState === 'offline' ?
            incompatible !== undefined ? `Service incompatible (API ${incompatible ?? 'inconnue'}, attendue ${SERVICE_API_VERSION})` : `Service injoignable sur ${settings.serviceUrl}`
            :
            'Synchroniser le sous-titre sélectionné avec alass',
        mode,
        modeLabel: MODE_LABELS[mode],
        modeTitle: MODE_TITLES[mode],
        onClick,
        onModeChange,
    }), [best, syncOn, selectionIntent, prompt, displayState, incompatible, label, mode, onClick, onModeChange, settings.serviceUrl]);

    // One synced entry per original track in the menu: the newest listed (and
    // the one shown, if the user picked an older one).
    const extraSubtitlesTracks = useMemo(
        () => synced.current.visible(menuProps.extraSubtitlesTracks, menuProps.selectedExtraSubtitlesTrackId),
        // syncedVersion: `synced` is a ref, this recomputes when it changes.
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [menuProps.extraSubtitlesTracks, menuProps.selectedExtraSubtitlesTrackId, syncedVersion],
    );

    // Picks made in the menu are the user's: a choice other than the running
    // sync's own tracks keeps that sync from selecting its next result.
    const notePick = useCallback((id: string | null, embedded = false) => {
        // Any pick in the menu is the user's choice: no automatic Meilleur FR
        // over it, and a running Meilleur FR does not select its winner.
        manualThisVideo.current = true;
        autoTrigger.current.cancel();
        bestRun.current?.picked(id);
        if (bestRun.current?.overridden && pendingSelection.current && bestRun.current.owns(pendingSelection.current.id)) {
            pendingSelection.current = null;
        }
        const session = activeRun.current;
        if (!session) return;
        const kind: PickKind = embedded ? 'embedded' : id === null ? 'off' : session.owns(id) ? 'synced-own' :
            id.startsWith(TRACK_PREFIX) ? 'synced-other' : id === session.originalId ? 'source' : 'original';
        session.picked(id);
        const cancelsSelection = session.overridden && session.owns(pendingSelection.current?.id ?? null);
        if (cancelsSelection) pendingSelection.current = null;
        lastPick.current = kind;
        activeLog.current?.log('manual-pick', { kind, duringJob: !session.finished, overrides: session.overridden, cancelsSelection });
    }, []);
    const onExtraSubtitlesTrackSelected = useCallback((track: Track | null) => {
        notePick(track?.id ?? null);
        menuPropsRef.current.onExtraSubtitlesTrackSelected(track);
    }, [notePick]);
    const onSubtitlesTrackSelected = useCallback((track: unknown) => {
        notePick(null, true);
        menuPropsRef.current.onSubtitlesTrackSelected?.(track);
    }, [notePick]);
    const hasEmbeddedCallback = typeof menuProps.onSubtitlesTrackSelected === 'function';

    // Both features off: Stremio's own menu, untouched.
    return useMemo(() => !active ? menuProps : ({
        ...menuProps,
        extraSubtitlesTracks,
        onExtraSubtitlesTrackSelected,
        ...(hasEmbeddedCallback ? { onSubtitlesTrackSelected } : {}),
        alassSync,
    }), [active, menuProps, extraSubtitlesTracks, onExtraSubtitlesTrackSelected, hasEmbeddedCallback, onSubtitlesTrackSelected, alassSync]);
};

export default useAlassSync;
