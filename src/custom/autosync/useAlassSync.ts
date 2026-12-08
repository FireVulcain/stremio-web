// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.
//
// Wraps the subtitles menu props: adds `alassSync` (rendered by AlassSync) and
// leaves every upstream prop untouched.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { languages, useToast } from 'stremio/common';
import { candidateFromTrack, checkHealth, fetchResult, ServiceError, startSync, waitForJob } from './client';
import type { Job, JobResult } from './client';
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
    const abortRef = useRef<AbortController | null>(null);
    // Synced track id to the track it was made from, to re-sync from the original.
    const sources = useRef(new Map<string, Track>());
    const pendingSelection = useRef<string | null>(null);
    const menuPropsRef = useRef(menuProps);
    menuPropsRef.current = menuProps;

    const stream = player.selected?.stream ?? null;
    const videoStream = video.state.stream;

    useEffect(() => {
        let cancelled = false;
        checkHealth(settings.serviceUrl).then((up) => {
            if (!cancelled) setServiceUp(up);
        });
        return () => {
            cancelled = true;
        };
    }, [settings.serviceUrl, videoStream]);

    useEffect(() => {
        abortRef.current?.abort();
        abortRef.current = null;
        sources.current.clear();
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
            const started = await startSync(settings.serviceUrl, { video: target, subtitle: candidate, mode, options, audio }, controller.signal);
            setServiceUp(true);
            const toasts = toast as unknown as Toasts;

            const addTrack = (key: string, buffer: ArrayBuffer) => {
                const id = `${TRACK_PREFIX}${key}`;
                const track: Track = {
                    id,
                    url: null,
                    buffer,
                    filename: `${key}.srt`,
                    lang: source.lang,
                    label: `${shortLanguage(source.lang)} · synchro auto`,
                    origin: ORIGIN,
                };
                sources.current.set(id, source);
                video.addExtraSubtitlesTracks([track]);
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

            let provisional: { id: string, buffer: ArrayBuffer } | null = null;
            let provisionalLoading = false;
            const applyProvisional = async (result: JobResult) => {
                provisionalLoading = true;
                try {
                    const buffer = await fetchResult(result.srtUrl, controller.signal);
                    if (controller.signal.aborted) return;
                    const id = addTrack(resultKey(result, `${started.jobId}p`), buffer);
                    provisional = { id, buffer };
                    pendingSelection.current = id;
                    clearProgress();
                    toasts.show({
                        type: 'info',
                        title: 'Sous-titres synchronisés (provisoire)',
                        message: [result.summary, ...result.report.warnings].join('\n'),
                        timeout: 8000,
                    });
                } catch (error) {
                    // The final result will come anyway: a failed provisional load is not fatal.
                    if (!controller.signal.aborted) console.warn('alass: provisional result not loaded', error);
                }
            };

            const onUpdate = (current: Job) => {
                const stepName = current.step.split(' : ')[0];
                const eta = typeof current.etaS === 'number' ? ` · reste ${remaining(current.etaS)}` : '';
                setStep(`${current.step}${eta}`);
                const newStage = Boolean(current.stage) && current.stage !== lastStage;
                if (newStage) lastStage = current.stage ?? null;
                if (current.status === 'running' && (newStage || eta)) {
                    showProgress(`${provisional ? 'Analyse complète en cours' : 'Étape'} : ${stepName}${eta}`, newStage);
                }
                if (current.provisional && !provisional && !provisionalLoading) {
                    applyProvisional(current.provisional);
                }
            };
            const job: Job = await waitForJob(settings.serviceUrl, started, onUpdate, controller.signal);
            clearProgress();
            if (controller.signal.aborted || !job.result) return;

            const buffer = await fetchResult(job.result.srtUrl, controller.signal);
            if (controller.signal.aborted) return;
            const { warnings, cached } = job.result.report;
            const temp = provisional as { id: string, buffer: ArrayBuffer } | null;
            if (temp && sameTimings(temp.buffer, buffer)) {
                // Same cues to a few ms: the provisional track stays, no reload.
                toasts.show({
                    type: warnings.length > 0 ? 'info' : 'success',
                    title: 'Sous-titres synchronisés (définitif, identique au provisoire)',
                    message: [job.result.summary, ...warnings].join('\n'),
                    timeout: warnings.length > 0 ? 10000 : 6000,
                });
            } else {
                const id = addTrack(resultKey(job.result, job.jobId), buffer);
                // Follow the user: replace the provisional track only if it is still the one shown.
                const shown = menuPropsRef.current.selectedExtraSubtitlesTrackId;
                if (!temp || shown === temp.id || pendingSelection.current === temp.id) {
                    pendingSelection.current = id;
                }
                toasts.show({
                    type: warnings.length > 0 ? 'info' : 'success',
                    title: temp ? 'Sous-titres synchronisés (définitif)' : cached ? 'Sous-titres synchronisés (cache)' : 'Sous-titres synchronisés',
                    message: [job.result.summary, ...warnings].join('\n'),
                    timeout: warnings.length > 0 ? 10000 : 6000,
                });
            }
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
        if (serviceUp === false) {
            checkHealth(settings.serviceUrl).then((up) => {
                setServiceUp(up);
                if (up) run();
                else toast.show({
                    type: 'error',
                    title: TITLE,
                    message: `Service injoignable sur ${settings.serviceUrl}. Lance-le puis réessaie.`,
                    timeout: 8000,
                });
            });
            return;
        }
        run();
    }, [run, serviceUp, settings.serviceUrl, state, toast]);

    const onModeChange = useCallback(() => {
        setMode((current) => {
            const next = MODES[(MODES.indexOf(current) + 1) % MODES.length];
            saveMode(next);
            return next;
        });
    }, []);

    const displayState: AlassSyncState = serviceUp === false && state !== 'syncing' ? 'offline' : state;
    const label = displayState === 'syncing' ?
        step ?? 'Synchro en cours'
        :
        displayState === 'offline' ?
            'Service alass arrêté'
            :
            displayState === 'done' ? 'Resynchroniser (alass)' : 'Synchro auto (alass)';

    const alassSync = useMemo<AlassSyncProps>(() => ({
        state: displayState,
        label,
        title: displayState === 'offline' ? `Service injoignable sur ${settings.serviceUrl}` : 'Synchroniser le sous-titre sélectionné avec alass',
        mode,
        modeLabel: MODE_LABELS[mode],
        modeTitle: MODE_TITLES[mode],
        onClick,
        onModeChange,
    }), [displayState, label, mode, onClick, onModeChange, settings.serviceUrl]);

    return useMemo(() => ({ ...menuProps, alassSync }), [menuProps, alassSync]);
};

export default useAlassSync;
