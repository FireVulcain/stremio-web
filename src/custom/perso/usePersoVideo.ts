// Fork addition: speed and zoom of the shell player (mpv). See CUSTOM.md.
//
// Wraps the result of useVideo() in the Player:
//
// - `state.playbackSpeed` is the last speed mpv reported, read straight from
//   the shell. ShellVideo's own copy can be wrong: it resets it to 1 on every
//   load and reports it before mpv answers, so the speed menu could read 1x
//   while mpv played at the 1.4 of mpv.conf.
// - Every file mpv loads starts at the mpv.conf speed (see readDefaultSpeed),
//   like mpv itself: a speed changed by hand is not carried to the next video.
// - Every file mpv loads gets the stream's zoom, or the "Autosync / perso"
//   default ("cover", mpv's panscan=1.0).
// - A change of source in the sources drawer is the same video: the speed and
//   zoom in use then are carried over to the new source instead.
//
// Why on the shell's own load events: ShellVideo sends speed 1 (or its stale
// copy) and panscan 0 on each load, and the Player's effects run too early to
// come after it. The `stream` they wait for is reported by withStreamingServer
// as soon as the load starts, before the stream is converted and ShellVideo
// loads it: what they set then is dropped or overwritten. The shell reports a
// load (`mpv-event-video-ready` with `ready: false`, and the new `path`) only
// once it has received ShellVideo's loadfile, and ShellVideo sends its speed
// and zoom in the same batch, so what is sent here arrives after them.
//
// Everything else of the video object is passed through unchanged.
//
// Features (src/custom/features.ts): "speed" (mpv's speed in the UI, the
// mpv.conf speed at each load), "zoomDefault" (the default zoom at each load)
// and "sources" (speed and zoom carried over a change of source). All three
// off: no listener, the video object is returned as it is.

import { useEffect, useMemo, useRef, useState } from 'react';
import { usePlatform } from 'stremio/common';
import { captureDefaultSpeed, isValidSpeed, readDefaultSpeed, sameSpeed, sessionStore } from './speed';
import { defaultVideoScale } from './settings';
import { switchStore } from '../sources/sourceSwitch';
import { isFeatureEnabled } from '../features';
import { useFeatureState } from '../useFeatures';

type VideoLike = {
    state: {
        manifest: { name: string, props: string[] } | null,
        playbackSpeed: number | null,
    },
    setPlaybackSpeed: (speed: number) => void,
    setVideoScale: (scale: string) => void,
};

type ShellEvent = { name?: string, data?: unknown, ready?: unknown };

// mpv outlives the player, so its speed is kept across player mounts.
let lastMpvSpeed: number | null = null;

const isShellVideo = (manifest: VideoLike['state']['manifest']) =>
    typeof manifest?.name === 'string' && manifest.name.startsWith('ShellVideo');

const usePersoVideo = <V extends VideoLike>(video: V, streamVideoScale?: string | null): V => {
    const platform = usePlatform();
    const features = useFeatureState();
    const speedOn = isFeatureEnabled('speed', features);
    const zoomOn = isFeatureEnabled('zoomDefault', features);
    const sourcesOn = isFeatureEnabled('sources', features);
    const shellActive = platform.shell.active === true && (speedOn || zoomOn || sourcesOn);
    const { on, off } = platform.shell;
    const [mpvSpeed, setMpvSpeed] = useState<number | null>(lastMpvSpeed);

    // Read at event time, without registering the listeners again.
    const latest = useRef({ video, streamVideoScale, speedOn, zoomOn, sourcesOn });
    latest.current = { video, streamVideoScale, speedOn, zoomOn, sourcesOn };

    useEffect(() => {
        if (!shellActive) return;

        const onFileLoad = () => {
            const { video, streamVideoScale, speedOn, zoomOn, sourcesOn } = latest.current;
            if (!isShellVideo(video.state.manifest)) return;
            // During a change of source, every load (the old file stops, the new
            // one starts) gets the speed and zoom of the old source.
            const carried = sourcesOn ? switchStore.active(Date.now()) : null;
            const speed = carried !== null && isValidSpeed(carried.speed) ? carried.speed : speedOn ? readDefaultSpeed(sessionStore()) : null;
            if (speed !== null) video.setPlaybackSpeed(speed);
            // Zoom off: only a carried zoom (with the stream's own first), else Stremio's.
            const scale = zoomOn ? streamVideoScale ?? carried?.videoScale ?? defaultVideoScale() : carried?.videoScale ? streamVideoScale ?? carried.videoScale : null;
            if (scale) video.setVideoScale(scale);
        };

        const onPropChange = (change: ShellEvent) => {
            if (change?.name === 'speed' && isValidSpeed(change.data) && latest.current.speedOn) {
                captureDefaultSpeed(sessionStore(), change.data);
                lastMpvSpeed = change.data;
                setMpvSpeed(change.data);
            } else if (change?.name === 'path' && typeof change.data === 'string' && change.data.length > 0) {
                onFileLoad();
            }
        };

        // Sent for every stop and loadfile, with a new id each time, even when
        // the same file is loaded again (its path then does not change).
        const onVideoReady = (event: ShellEvent) => {
            if (event?.ready === false) onFileLoad();
        };

        on('mpv-prop-change', onPropChange);
        on('mpv-event-video-ready', onVideoReady);
        return () => {
            off('mpv-prop-change', onPropChange);
            off('mpv-event-video-ready', onVideoReady);
        };
    }, [shellActive, on, off]);

    // ShellVideo reports the same mpv events, so the two agree except while its
    // copy is stale. Only then is the state replaced, by an object kept across
    // renders: effects that depend on `video.state` must not run for nothing.
    const stale = speedOn && isShellVideo(video.state.manifest) && video.state.playbackSpeed !== null && mpvSpeed !== null && !sameSpeed(mpvSpeed, video.state.playbackSpeed);
    const state = useMemo(() => (
        stale ? { ...video.state, playbackSpeed: mpvSpeed } : video.state
    ), [stale, video.state, mpvSpeed]);

    return state === video.state ? video : { ...video, state };
};

export default usePersoVideo;
