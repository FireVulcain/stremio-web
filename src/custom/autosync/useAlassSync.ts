// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.
//
// Wraps the subtitles menu props: adds `alassSync` (rendered by AlassSync) and
// leaves every upstream prop untouched.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { languages, useToast } from 'stremio/common';
import { candidateFromTrack, checkHealth, fetchResult, sendPosition, SERVICE_API_VERSION, ServiceError, startSync, waitForJob } from './client';
import type { Health, InterimResult, Job, JobResult, PlayerPosition } from './client';
import { sameTimings } from './srtTiming';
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
    // Synced track id to the track it was made from, to re-sync from the original.
    const sources = useRef(new Map<string, Track>());
    // Original track id to its latest synced track: older synced tracks of the
    // same original are hidden from the menu (stremio-video cannot remove a
    // track, and a track with an id it already has is ignored, not replaced).
    const latest = useRef(new Map<string, string>());
    const [latestVersion, setLatestVersion] = useState(0);
    const pendingSelection = useRef<string | null>(null);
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
        sources.current.clear();
        latest.current.clear();
        setLatestVersion((version) => version + 1);
        pendingSelection.current = null;
        setState('idle');
        setStep(null);
    }, [videoStream]);

    useEffect(() => () => abortRef.current?.abort(), []);

    // Select the synced track once stremio-video lists it.
    useEffect(() => {
        const id = pendingSelection.current;
        if (id === null) return;
        const props = menuPropsRef.current;
        const track = props.extraSubtitlesTracks.find((candidate) => candidate.id === id);
        if (track) {
            pendingSelection.current = null;
            props.onExtraSubtitlesTrackSelected(track);
            // The offset is in the file now: drop any manual delay.
            props.onExtraSubtitlesDelayChanged(0);
        }
    }, [menuProps.extraSubtitlesTracks]);

    const run = useCallback(async () => {
        const props = menuPropsRef.current;
        const selected = props.extraSubtitlesTracks.find((track) => track.id === props.selectedExtraSubtitlesTrackId);
        const source = selected ? sources.current.get(selected.id) ?? selected : null;
        if (!source) {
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
        setState('syncing');
        setStep('Envoi au service');
        try {
            const options = mode === 'samples' ?
                { sampleMinutes: settings.sampleMinutes }
                :
                mode === 'window' ? { windowMinutes: settings.windowMinutes } : undefined;
            const audio = selectedAudio(video.state.audioTracks, video.state.selectedAudioTrackId);
            const playerPosition = (): PlayerPosition | undefined => {
                const { time, paused } = videoStateRef.current;
                return typeof time === 'number' && Number.isFinite(time) ? { ms: Math.max(0, Math.round(time)), playing: paused === false } : undefined;
            };
            const position = playerPosition();
            const clickedAt = Date.now();
            const started = await startSync(settings.serviceUrl, { video: target, subtitle: candidate, mode, options, audio, position }, controller.signal);
            setServiceUp(true);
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
                sources.current.set(id, source);
                video.addExtraSubtitlesTracks([track]);
                latest.current.set(source.id, id);
                setLatestVersion((version) => version + 1);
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

            // Results of this run applied so far: the last one shown, and every id
            // (to follow the user: a track they picked themselves is never replaced).
            let applied: { id: string, buffer: ArrayBuffer } | null = null;
            const runTracks = new Set<string>();
            let interimSeq = 0;
            let interimCount = 0;
            let interimLoading = false;
            const following = () => {
                const shown = menuPropsRef.current.selectedExtraSubtitlesTrackId;
                return shown === null || shown === selected?.id || runTracks.has(shown) ||
                    (pendingSelection.current !== null && runTracks.has(pendingSelection.current));
            };
            // Adds the result unless its timings match the last one to 50 ms; selects
            // it if the user still shows this run's track. True when it was added.
            const apply = (key: string, buffer: ArrayBuffer, step?: number) => {
                if (applied && sameTimings(applied.buffer, buffer)) return false;
                const follow = following();
                const id = addTrack(key, buffer, step);
                runTracks.add(id);
                applied = { id, buffer };
                if (follow) pendingSelection.current = id;
                return true;
            };
            const applyInterim = async (result: InterimResult) => {
                interimLoading = true;
                try {
                    const buffer = await fetchResult(result.srtUrl, controller.signal);
                    if (controller.signal.aborted) return;
                    interimSeq = result.seq;
                    const title = INTERIM_TITLES[result.reason];
                    if (apply(resultKey(result, `${started.jobId}i${result.seq}`), buffer, interimCount + 1)) {
                        interimCount += 1;
                    }
                    if (title) {
                        clearProgress();
                        toasts.show({ type: 'info', title, message: result.summary, timeout: 6000 });
                    }
                } catch (error) {
                    // The next result or the final one will come: not fatal.
                    if (!controller.signal.aborted) console.warn('alass: interim result not loaded', error);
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
                if (expected !== null && Math.abs(now.ms - expected) <= SEEK_MS && sent && now.playing === sent.playing &&
                    Date.now() - sent.at < POSITION_REFRESH_MS) return;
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
                    showProgress(`${applied ? 'Calage en cours' : 'Étape'} : ${stepName}${eta}`, newStage);
                }
                if (current.status === 'running') followPlayer(current.jobId);
                // A fast final result makes partial ones useless: wait interimDelayMs first.
                if (current.interim && current.interim.seq > interimSeq && !interimLoading &&
                    Date.now() - clickedAt >= settings.interimDelayMs) {
                    applyInterim(current.interim);
                }
            };
            const job: Job = await waitForJob(settings.serviceUrl, started, onUpdate, controller.signal);
            clearProgress();
            if (controller.signal.aborted || !job.result) return;

            const buffer = await fetchResult(job.result.srtUrl, controller.signal);
            if (controller.signal.aborted) return;
            const { warnings, cached } = job.result.report;
            const before = applied as { id: string, buffer: ArrayBuffer } | null;
            const added = apply(resultKey(job.result, job.jobId), buffer);
            toasts.show({
                type: warnings.length > 0 ? 'info' : 'success',
                title: !before ? cached ? 'Sous-titres synchronisés (cache)' : 'Sous-titres synchronisés' :
                    added ? 'Sous-titres synchronisés (définitif)' : 'Sous-titres synchronisés (définitif, identique)',
                message: [job.result.summary, ...warnings].join('\n'),
                timeout: warnings.length > 0 ? 10000 : 6000,
            });
            setState('done');
            setStep(null);
        } catch (error) {
            if (controller.signal.aborted) return;
            const message = error instanceof ServiceError ? error.message : 'Erreur inattendue.';
            if (message.includes('injoignable')) setServiceUp(false);
            setState('error');
            setStep(null);
            toast.show({ type: 'error', title: TITLE, message, timeout: 8000 });
        } finally {
            if (abortRef.current === controller) abortRef.current = null;
        }
    }, [mode, settings, stream, streamingServer.selected, toast, video]);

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

    // One synced entry per original track in the menu: the latest (and the one
    // shown, if the user picked an older one).
    const extraSubtitlesTracks = useMemo(() => menuProps.extraSubtitlesTracks.filter((track) => {
        const source = sources.current.get(track.id);
        if (!source || track.id === menuProps.selectedExtraSubtitlesTrackId) return true;
        const newest = latest.current.get(source.id);
        return newest === undefined || newest === track.id;
        // latestVersion: the maps above are refs, this recomputes when they change.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }), [menuProps.extraSubtitlesTracks, menuProps.selectedExtraSubtitlesTrackId, latestVersion]);

    return useMemo(() => ({ ...menuProps, extraSubtitlesTracks, alassSync }), [menuProps, extraSubtitlesTracks, alassSync]);
};

export default useAlassSync;
