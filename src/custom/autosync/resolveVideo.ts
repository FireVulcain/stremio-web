// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.
//
// stremio-video computes the URL it really plays (mediaURL) internally and does
// not expose it. This mirrors its convertStream/createTorrent/buildProxyUrl
// logic for the cases the desktop player uses.

export type StreamLike = {
    url?: string,
    infoHash?: string,
    fileIdx?: number | null,
    behaviorHints?: {
        proxyHeaders?: {
            request?: Record<string, string>,
            response?: Record<string, string>,
        },
        videoHash?: string,
        videoSize?: number,
        filename?: string,
    },
};

export type StatisticsSelection = {
    infoHash: string,
    fileIdx: number | null,
} | null | undefined;

export type VideoTarget = {
    url: string,
    streamUrl: string | null,
    streamingServerUrl: string | null,
    key: string,
};

const isHttp = (value: unknown): value is string => {
    return typeof value === 'string' && /^https?:\/\//i.test(value);
};

const magnetInfoHash = (url: string) => {
    const match = /xt=urn:btih:([a-f0-9]{40})/i.exec(url);
    return match ? match[1].toLowerCase() : null;
};

const buildProxyUrl = (server: string, streamUrl: string, request: Record<string, string>, response: Record<string, string>) => {
    const parsed = new URL(streamUrl);
    const options = new URLSearchParams();
    options.set('d', parsed.origin);
    Object.entries(request).forEach(([name, value]) => options.append('h', `${name}:${value}`));
    Object.entries(response).forEach(([name, value]) => options.append('r', `${name}:${value}`));
    return new URL(`/proxy/${options.toString()}${parsed.pathname}`, server).toString() + parsed.search;
};

const videoKey = (stream: StreamLike, url: string, infoHash: string | null, fileIdx: number | null) => {
    const hints = stream.behaviorHints;
    if (hints?.videoHash) {
        return `hash:${hints.videoHash}`;
    }
    if (infoHash) {
        return `bt:${infoHash}:${fileIdx ?? ''}`;
    }
    if (hints?.filename && hints.videoSize) {
        return `file:${hints.filename}:${hints.videoSize}`;
    }
    // Debrid links often carry a changing token in the query string.
    return `url:${url.split('?')[0]}`;
};

export const resolveVideo = (
    stream: StreamLike | null | undefined,
    streamingServerUrl: string | null | undefined,
    statistics?: StatisticsSelection,
): VideoTarget | null => {
    if (!stream) {
        return null;
    }
    const server = isHttp(streamingServerUrl) ? streamingServerUrl : null;

    if (isHttp(stream.url)) {
        const proxyHeaders = stream.behaviorHints?.proxyHeaders;
        const url = proxyHeaders && server ?
            buildProxyUrl(server, stream.url, proxyHeaders.request ?? {}, proxyHeaders.response ?? {})
            :
            stream.url;
        return {
            url,
            streamUrl: stream.url,
            streamingServerUrl: server,
            key: videoKey(stream, stream.url, stream.infoHash?.toLowerCase() ?? null, stream.fileIdx ?? null),
        };
    }

    const infoHash = typeof stream.infoHash === 'string' ?
        stream.infoHash.toLowerCase()
        :
        typeof stream.url === 'string' ? magnetInfoHash(stream.url) : null;
    if (infoHash && server) {
        const statsIdx = statistics && statistics.infoHash.toLowerCase() === infoHash ? statistics.fileIdx : null;
        const fileIdx = typeof stream.fileIdx === 'number' ? stream.fileIdx : statsIdx;
        // -1 lets the streaming server pick the main video file.
        const url = new URL(`/${encodeURIComponent(infoHash)}/${fileIdx ?? -1}`, server).toString();
        return { url, streamUrl: null, streamingServerUrl: server, key: videoKey(stream, url, infoHash, fileIdx) };
    }

    return null;
};
