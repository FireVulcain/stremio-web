// Fork addition: the audio track of each video, picked by the perso rules. See CUSTOM.md.
//
// Same trigger as the speed and zoom (usePersoVideo): the shell's own load
// event (`mpv-event-video-ready`, `ready: false`) arms the pick, after
// ShellVideo has sent its settings for the load. The tracks are not known yet
// then: the pick is made on the first `track-list` with audio tracks that mpv
// reports after it, read raw from the shell because ShellVideo drops the title
// of a track without a language, and a title is what gives a mislabeled
// Russian dub away (see audioSelect.ts).
//
// Stremio picks a track too (useAudio): the track kept in the stream state,
// carried over from the previous episode, else its preferred audio language.
// Its effect runs in the same commit as the one here, on the same tracks, so
// the pick here is sent just after (setTimeout 0), and wins. Stremio does not
// pick again for the same tracks. A track chosen by hand in the audio menu is
// left alone: one pick per load, and it is not stored in the stream state, so
// the next video gets its own pick.
//
// Feature "audioAuto" (src/custom/features.ts) off: no listener, Stremio's
// own pick stays.

import { useEffect, useRef, useState } from 'react';
import { usePlatform, useToast } from 'stremio/common';
import { chooseAudioTrack, normalizeList, summarizeTracks } from './audioSelect';
import type { AudioChoice, MpvTrack } from './audioSelect';
import { loadSettings } from './settings';
import { persoLog } from './persoLog';
import { isFeatureEnabled } from '../features';
import { useFeatureState } from '../useFeatures';

type VideoLike = {
    setAudioTrack: (id: string) => void,
};

type StremioSettings = {
    audioLanguage?: string | null,
    secondaryAudioLanguage?: string | null,
};

type ShellEvent = { name?: string, data?: unknown, ready?: unknown };

type Pending = { tracks: MpvTrack[], load: number };

const TOAST_TITLE = 'Piste audio';

const REASON_LABELS: Record<AudioChoice['reason'], string> = {
    'preferred': 'langue préférée',
    'stremio-language': 'langue audio de Stremio',
    'first-allowed': 'première piste hors liste noire',
    'all-blacklisted': 'toutes en liste noire, choix de Stremio gardé',
    'no-tracks': 'aucune piste audio',
};

const usePersoAudio = (video: VideoLike, settings: StremioSettings) => {
    const platform = usePlatform();
    const toast = useToast();
    const enabled = isFeatureEnabled('audioAuto', useFeatureState());
    const shellActive = platform.shell.active === true && enabled;
    const { on, off } = platform.shell;
    const [pending, setPending] = useState<Pending | null>(null);

    const latest = useRef({ video, settings, toast });
    latest.current = { video, settings, toast };

    useEffect(() => {
        if (!shellActive) return;
        let armed = false;
        let videoReadySeen = false;
        let loads = 0;

        const onVideoReady = (event: ShellEvent) => {
            if (event?.ready !== false) return;
            videoReadySeen = true;
            armed = true;
        };

        const onPropChange = (change: ShellEvent) => {
            if (change?.name === 'path') {
                // Older shells have no load event: a new path stands in for it.
                if (!videoReadySeen && typeof change.data === 'string' && change.data.length > 0) armed = true;
                return;
            }
            if (change?.name !== 'track-list' || !armed || !Array.isArray(change.data)) return;
            const tracks = change.data as MpvTrack[];
            if (!tracks.some((track) => track?.type === 'audio')) return;
            armed = false;
            setPending({ tracks, load: ++loads });
        };

        on('mpv-event-video-ready', onVideoReady);
        on('mpv-prop-change', onPropChange);
        return () => {
            off('mpv-event-video-ready', onVideoReady);
            off('mpv-prop-change', onPropChange);
        };
    }, [shellActive, on, off]);

    useEffect(() => {
        if (pending === null) return;

        const timer = setTimeout(() => {
            const { video, settings, toast } = latest.current;
            const perso = loadSettings();
            if (!isFeatureEnabled('audioAuto')) return;

            const choice = chooseAudioTrack(pending.tracks, {
                blacklist: perso.audioBlacklist,
                preferred: perso.audioPreferred,
                markers: perso.audioMarkers,
                stremioLanguages: [settings.audioLanguage, settings.secondaryAudioLanguage],
            });
            const chosen = choice.tracks.find((track) => track.id === choice.trackId) ?? null;

            persoLog().run().log('audio-selected', {
                reason: choice.reason,
                why: REASON_LABELS[choice.reason],
                chosen: chosen !== null ? `${chosen.mpvId}:${chosen.language ?? chosen.assumed ?? 'und'}` : null,
                language: choice.language,
                tracks: summarizeTracks(choice.tracks),
                count: choice.tracks.length,
                blacklist: normalizeList(perso.audioBlacklist).join(','),
                preferred: normalizeList(perso.audioPreferred).join(','),
                stremio: normalizeList([settings.audioLanguage, settings.secondaryAudioLanguage]).join(','),
            });

            if (choice.trackId !== null) {
                video.setAudioTrack(choice.trackId);
            } else if (choice.reason === 'all-blacklisted') {
                toast.show({
                    type: 'info',
                    title: TOAST_TITLE,
                    message: `Toutes les pistes audio sont en liste noire (${normalizeList(perso.audioBlacklist).join(', ')}) : choix de Stremio conservé.`,
                    timeout: 6000,
                });
            }
        }, 0);
        return () => clearTimeout(timer);
    }, [pending]);
};

export default usePersoAudio;
