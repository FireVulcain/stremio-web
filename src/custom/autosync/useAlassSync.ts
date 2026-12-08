// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.
//
// Wraps the subtitles menu props: adds `alassSync` (rendered by AlassSync) and
// leaves every upstream prop untouched.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { languages, useToast } from 'stremio/common';
import { candidateFromTrack, checkHealth, fetchResult, ServiceError, startSync, waitForJob } from './client';
import type { Job } from './client';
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
                title: 'Synchro auto (alass)',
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
                title: 'Synchro auto (alass)',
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
            // One toast per analysis stage (extraits, extraits élargis, analyse complète).
            let lastStage: string | null = null;
            const onStep = (current: string, stage: string | null) => {
                setStep(current);
                if (stage && stage !== lastStage) {
                    const first = lastStage === null;
                    lastStage = stage;
                    toast.show({
                        type: 'info',
                        title: 'Synchro auto (alass)',
                        message: `${first ? 'Étape' : 'Étape suivante'} : ${current.split(' : ')[0]}`,
                        timeout: 4000,
                    });
                }
            };
            const job: Job = await waitForJob(settings.serviceUrl, started, onStep, controller.signal);
            if (controller.signal.aborted || !job.result) return;

            const key = /\/result\/([0-9a-f]+)\.srt$/.exec(job.result.srtUrl)?.[1] ?? job.jobId;
            const id = `${TRACK_PREFIX}${key}`;
            const buffer = await fetchResult(job.result.srtUrl, controller.signal);
            if (controller.signal.aborted) return;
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
            pendingSelection.current = id;
            video.addExtraSubtitlesTracks([track]);
            setState('done');
            setStep(null);
            const { warnings, cached } = job.result.report;
            toast.show({
                type: warnings.length > 0 ? 'info' : 'success',
                title: cached ? 'Sous-titres synchronisés (cache)' : 'Sous-titres synchronisés',
                message: [job.result.summary, ...warnings].join('\n'),
                timeout: warnings.length > 0 ? 10000 : 6000,
            });
        } catch (error) {
            if (controller.signal.aborted) return;
            const message = error instanceof ServiceError ? error.message : 'Erreur inattendue.';
            if (message.includes('injoignable')) setServiceUp(false);
            setState('error');
            setStep(null);
            toast.show({ type: 'error', title: 'Synchro auto (alass)', message, timeout: 8000 });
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
                    title: 'Synchro auto (alass)',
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
