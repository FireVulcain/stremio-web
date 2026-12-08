// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.
//
// Wraps the subtitles menu props: adds `alassSync` (rendered by AlassSync),
// lists one synced entry per original track, and notes the tracks the user
// picks in the menu (a manual choice is the only thing that stops a sync from
// selecting its result). Every other upstream prop is left untouched.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { languages, useToast } from 'stremio/common';
import { candidateFromTrack, checkHealth, fetchResult, sendPosition, sendUiEvents, SERVICE_API_VERSION, ServiceError, startSync, waitForJob } from './client';
import type { Health, InterimResult, Job, JobResult, PlayerPosition } from './client';
import { isDrop, SyncedTracks, SyncRun } from './syncSession';
import { UiLog } from './uiLog';
import type { UiRunLog } from './uiLog';
import { resolveVideo } from './resolveVideo';
import type { StreamLike, StatisticsSelection } from './resolveVideo';
import { loadSettings, MODE_LABELS, MODE_TITLES, MODES, saveMode } from './settings';
import type { AlassMode } from './settings';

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

export type AlassSyncProps = {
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

const useAlassSync = <P extends MenuProps>({ player, video, streamingServer, menuProps }: Args<P>): P & { alassSync: AlassSyncProps } => {
    const toast = useToast();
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
        let cancelled = false;
        checkHealth(settings.serviceUrl).then((health) => {
            if (!cancelled) onHealth(health);
        });
        return () => {
            cancelled = true;
        };
    }, [settings.serviceUrl, videoStream, onHealth]);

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
    }, [videoStream]);

    useEffect(() => () => {
        abortRef.current?.abort();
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

    const run = useCallback(async () => {
        const props = menuPropsRef.current;
        const log = uiLog.run();
        const playerPosition = (): PlayerPosition | undefined => {
            const { time, paused } = videoStateRef.current;
            return typeof time === 'number' && Number.isFinite(time) ? { ms: Math.max(0, Math.round(time)), playing: paused === false } : undefined;
        };
        const selected = props.extraSubtitlesTracks.find((track) => track.id === props.selectedExtraSubtitlesTrackId);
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

    const onClick = useCallback(() => {
        if (state === 'syncing') return;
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

    const alassSync = useMemo<AlassSyncProps>(() => ({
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
    }), [displayState, incompatible, label, mode, onClick, onModeChange, settings.serviceUrl]);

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

    return useMemo(() => ({
        ...menuProps,
        extraSubtitlesTracks,
        onExtraSubtitlesTrackSelected,
        ...(hasEmbeddedCallback ? { onSubtitlesTrackSelected } : {}),
        alassSync,
    }), [menuProps, extraSubtitlesTracks, onExtraSubtitlesTrackSelected, hasEmbeddedCallback, onSubtitlesTrackSelected, alassSync]);
};

export default useAlassSync;
