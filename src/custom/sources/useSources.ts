// Fork addition: sources drawer of the player. See CUSTOM.md ("Chantier tiroir
// des sources").
//
// - The streams come from the core's MetaDetails model, as on the episode
//   page (same addons, order and labels). When the episode page under the
//   player already holds them, they are read as they are: no new request.
//   Otherwise they are loaded with the episode page's own arguments. Nothing is
//   asked of Real-Debrid: the cache status is what the addon wrote.
// - The model is never unloaded here: the episode page may still use it.
// - A pick goes through the stream's own player link (the same as on the
//   episode page), so the library item, "Continue watching" and progress stay
//   on the same video. switchStore carries the position, speed, zoom and
//   subtitle to the new player.
// - Feature "sources" (src/custom/features.ts) off: no Sources button
//   (`available` false), nothing loaded, the load time and errors of the
//   player left as they are.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import { useCore } from 'stremio/core';
import useToast from 'stremio/common/Toast/useToast';
import toPath from '../../router/toPath';
import useStreamsByAddon from 'stremio/routes/Details/Streams/useStreamsByAddon';
import { sendUiEvents } from '../autosync/client';
import { loadSettings } from '../autosync/settings';
import { UiLog } from '../autosync/uiLog';
import type { AlassSyncProps, SwitchPrompt } from '../autosync/useAlassSync';
import { debridStatus, sameStream, streamKey, streamTitle, switchStore } from './sourceSwitch';
import { isFeatureEnabled } from '../features';
import { useFeatureState } from '../useFeatures';

type StreamGroups = ReturnType<typeof useStreamsByAddon>;

export type SourcesLayerProps = {
    open: boolean,
    groups: StreamGroups['groups'],
    loadingCount: number,
    total: number,
    loaded: boolean,
    current: Stream | null,
    onSelect: (stream: Stream, addonName: string, rank: number) => void,
    onClose: () => void,
    prompt: SwitchPrompt | null,
};

type Args = {
    // Open state of the drawer, kept by the Player with its other menus.
    open: boolean,
    close: () => void,
    player: {
        selected: { stream: Stream } | null,
        streamState?: { videoScale?: string | null } | null,
    },
    video: {
        state: {
            time: number | null,
            playbackSpeed: number | null,
            loaded?: boolean | null,
        },
    },
    urlParams: { type?: string, id?: string, videoId?: string },
    alass?: AlassSyncProps,
    streamStateChanged: (state: { videoScale?: string }) => void,
};

type PlayerError = { code?: number, message?: string, critical?: boolean };

const matches = (state: MetaDetails | null, type?: string, id?: string, videoId?: string) => {
    const selected = state?.selected;
    return Boolean(selected && selected.metaPath.type === type && selected.metaPath.id === id &&
        selected.streamPath?.id === videoId);
};

const useSources = ({ open, close, player, video, urlParams, alass, streamStateChanged }: Args) => {
    const core = useCore();
    const navigate = useNavigate();
    const toast = useToast();
    const enabled = isFeatureEnabled('sources', useFeatureState());
    const enabledRef = useRef(enabled);
    enabledRef.current = enabled;
    const [uiLog] = useState(() => {
        const settings = loadSettings();
        return new UiLog((events) => sendUiEvents(settings.serviceUrl, events));
    });
    const { type, id, videoId } = urlParams;
    const videoKey = `${type}/${id}/${videoId}`;
    // Loaded once the drawer was opened for this video, then kept up to date.
    const [wanted, setWanted] = useState(false);
    const [details, setDetails] = useState<MetaDetails | null>(null);
    const latest = useRef({ player, video, alass });
    latest.current = { player, video, alass };

    useEffect(() => {
        setWanted(false);
        setDetails(null);
    }, [videoKey]);
    useEffect(() => {
        if (open && enabled) setWanted(true);
    }, [open, enabled, videoKey]);

    useEffect(() => {
        if (!wanted || typeof type !== 'string' || typeof id !== 'string' || typeof videoId !== 'string') return undefined;
        let active = true;
        const refresh = async () => {
            const state = await core.transport.getState('meta_details') as MetaDetails;
            if (active) setDetails(matches(state, type, id, videoId) ? state : null);
            return state;
        };
        refresh().then((state) => {
            if (!active || matches(state, type, id, videoId)) return;
            // Same arguments as the episode page (useDetails).
            core.transport.dispatch({
                action: 'Load',
                args: {
                    model: 'MetaDetails',
                    args: {
                        metaPath: { resource: 'meta', type, id, extra: [] },
                        streamPath: { resource: 'stream', type, id: videoId, extra: [] },
                        guessStream: true,
                    },
                },
            }, 'meta_details');
        }).catch(() => undefined);
        const onState = (models: string[]) => {
            if (models.includes('meta_details') || models.includes('streaming_server')) refresh().catch(() => undefined);
        };
        core.on('state', onState);
        return () => {
            active = false;
            core.off('state', onState);
        };
    }, [wanted, type, id, videoId, core]);

    const { groups, loadingCount, total } = useStreamsByAddon(details?.streams ?? []);
    const current = player.selected?.stream ?? null;

    // Opening, once the list is known (or what is known after 3 s).
    const openLogged = useRef(false);
    useEffect(() => {
        if (!open) {
            openLogged.current = false;
            return undefined;
        }
        if (openLogged.current) return undefined;
        const write = () => {
            if (openLogged.current) return;
            openLogged.current = true;
            const rank = groups.flatMap((group) => group.streams).findIndex((stream) => sameStream(stream, current));
            uiLog.run().log('sources-open', {
                sources: total,
                addons: groups.length,
                loading: loadingCount,
                currentRank: rank >= 0 ? rank + 1 : undefined,
                reused: details !== null && loadingCount === 0 ? 'yes' : undefined,
            });
        };
        if (details !== null && loadingCount === 0) {
            write();
            return undefined;
        }
        const timer = setTimeout(write, 3000);
        return () => clearTimeout(timer);
    }, [open, details, groups, loadingCount, total, current, uiLog]);

    const onSelect = useCallback((stream: Stream, addonName: string, rank: number) => {
        const { player, video, alass } = latest.current;
        if (sameStream(stream, player.selected?.stream)) {
            close();
            return;
        }
        const target = streamKey(stream);
        const link = stream.deepLinks?.player;
        if (target === null || typeof link !== 'string') {
            toast.show({ type: 'error', title: 'Sources', message: 'Cette source ne peut pas être lue dans le lecteur.', timeout: 6000 });
            return;
        }
        const time = video.state.time;
        const change = {
            videoKey,
            target,
            title: streamTitle(stream),
            resumeMs: typeof time === 'number' && Number.isFinite(time) && time > 0 ? Math.round(time) : null,
            speed: video.state.playbackSpeed,
            videoScale: player.streamState?.videoScale ?? null,
            subtitle: alass?.selectionIntent() ?? { kind: 'none' as const, manual: false },
            at: Date.now(),
        };
        switchStore.start(change);
        uiLog.run().log('source-chosen', {
            rank,
            addon: addonName,
            title: change.title,
            debrid: debridStatus(stream),
            from: player.selected ? streamTitle(player.selected.stream) : undefined,
            resumeMs: change.resumeMs,
            speed: change.speed,
            zoom: change.videoScale,
            subtitle: change.subtitle.kind,
        });
        uiLog.flush();
        close();
        navigate(toPath(link), { replace: true });
    }, [close, navigate, toast, uiLog, videoKey]);

    // The new source plays: finished (the old file unloaded first, then the new
    // one loaded). Its stream state gets the carried zoom, so V keeps working.
    const unloadedSince = useRef(false);
    const loaded = video.state.loaded === true;
    useEffect(() => {
        const change = switchStore.pendingFor(player.selected?.stream, Date.now());
        if (change === null) {
            unloadedSince.current = false;
            return;
        }
        if (!loaded) {
            unloadedSince.current = true;
            return;
        }
        if (!unloadedSince.current) return;
        unloadedSince.current = false;
        uiLog.run().log('source-loaded', {
            title: change.title,
            resumeMs: change.resumeMs,
            timeMs: typeof video.state.time === 'number' ? Math.round(video.state.time) : undefined,
            afterMs: Date.now() - change.at,
        });
        if (change.videoScale && !player.streamState?.videoScale) streamStateChanged({ videoScale: change.videoScale });
        switchStore.finish();
        toast.show({ type: 'success', title: 'Source changée', message: change.title, timeout: 4000 });
        // video.state.time: read once, when loaded.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [player.selected, loaded, player.streamState, streamStateChanged, toast, uiLog]);

    // Load time of the new source: the position of the old one.
    const resumeTime = useCallback((fallback: number) => {
        if (!enabledRef.current) return fallback;
        const change = switchStore.pendingFor(latest.current.player.selected?.stream, Date.now());
        return change?.resumeMs ?? fallback;
    }, []);

    // A failure of the new source: a clear toast, the drawer stays there to
    // pick another one. Never an automatic switch.
    const noteError = useCallback((error: PlayerError) => {
        if (!enabledRef.current) return;
        const change = switchStore.pendingFor(latest.current.player.selected?.stream, Date.now());
        if (change === null) return;
        uiLog.run().log('source-failed', { title: change.title, code: error?.code, critical: error?.critical === true });
        if (error?.critical !== true) return;
        switchStore.finish();
        toast.show({
            type: 'error',
            title: 'Source en échec',
            message: `${change.title}\n${error.message ?? 'Lecture impossible.'}\nChoisis une autre source (bouton Sources de la barre du lecteur).`,
            timeout: 12000,
        });
    }, [toast, uiLog]);

    const layer = useMemo<SourcesLayerProps>(() => ({
        open: open && enabled,
        groups,
        loadingCount,
        total,
        loaded: details !== null,
        current,
        onSelect,
        onClose: close,
        prompt: alass?.prompt ?? null,
    }), [open, enabled, groups, loadingCount, total, details, current, onSelect, close, alass?.prompt]);

    return { available: enabled, resumeTime, noteError, layer };
};

export default useSources;
