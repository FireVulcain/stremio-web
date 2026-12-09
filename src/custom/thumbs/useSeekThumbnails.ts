// Fork addition: seek-bar thumbnails, the controller of the video being played.
// See CUSTOM.md ("Chantier miniatures").
//
// Feature "thumbs" (src/custom/features.ts) off: null, the seek bar shows the
// time only, and nothing is asked of the service (no index preloaded). On: the
// index is asked for once the video is loaded, and the thumbnails pause while
// the player is buffering.

import { useEffect, useMemo, useState } from 'react';
import { sendUiEvents } from '../autosync/client';
import { resolveVideo, StatisticsSelection, StreamLike } from '../autosync/resolveVideo';
import { loadSettings as loadAutosyncSettings } from '../autosync/settings';
import { UiLog } from '../autosync/uiLog';
import { loadSettings as loadPersoSettings } from '../perso/settings';
import { isFeatureEnabled } from '../features';
import { useFeatureState } from '../useFeatures';
import { ThumbController } from './ThumbController';
import { isTorrentTarget } from './thumbLogic';

type Args = {
    player: { selected: { stream: StreamLike & { infoHash?: string } } | null },
    video: { state: { loaded?: boolean | null, buffering?: boolean | null } },
    streamingServer: { selected: { transportUrl: string, statistics: StatisticsSelection } | null },
};

const useSeekThumbnails = ({ player, video, streamingServer }: Args): ThumbController | null => {
    const enabled = isFeatureEnabled('thumbs', useFeatureState());
    const [uiLog] = useState(() => new UiLog((events) => sendUiEvents(loadAutosyncSettings().serviceUrl, events)));
    const stream = player.selected?.stream ?? null;
    const serverUrl = streamingServer.selected?.transportUrl;
    // The statistics selection changes all the time: only the stream and server matter here.
    const target = useMemo(() => resolveVideo(stream, serverUrl, streamingServer.selected?.statistics),
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [stream, serverUrl]);
    const controller = useMemo(() => {
        const settings = loadPersoSettings();
        if (!enabled || target === null) return null;
        return new ThumbController(target, {
            delayMs: settings.thumbsDelayMs,
            gridS: settings.thumbsGridS,
            budget: settings.thumbsBudget,
            torrents: settings.thumbsTorrents,
        }, loadAutosyncSettings().serviceUrl, () => uiLog.run(), isTorrentTarget(target, stream));
    }, [enabled, target?.url, target?.key, uiLog]); // eslint-disable-line react-hooks/exhaustive-deps

    useEffect(() => () => controller?.dispose(), [controller]);

    // Index ahead of the first hover, once the video is loaded.
    const loaded = video.state.loaded === true;
    useEffect(() => {
        if (controller !== null && loaded && controller.availability !== 'ready') {
            controller.prepare().catch(() => undefined);
        }
    }, [controller, loaded]);

    const buffering = video.state.buffering === true;
    useEffect(() => {
        controller?.setBuffering(buffering);
    }, [controller, buffering]);

    return controller;
};

export default useSeekThumbnails;
