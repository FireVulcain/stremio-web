// Fork addition: seek-bar thumbnails, logic without React. See CUSTOM.md
// ("Chantier miniatures").

// Position of the thumbnail for a hovered time: the grid point nearest to it.
export const gridPosition = (ms: number, gridMs: number) => (
    Math.max(0, Math.round(ms / Math.max(1000, gridMs)) * Math.max(1000, gridMs))
);

// Thumbnails already shown on this page, by grid position (most recent last).
export class ThumbMemory {
    private items = new Map<number, string>();

    constructor(private readonly max = 400) {}

    get(position: number) {
        const image = this.items.get(position);
        if (image !== undefined) {
            this.items.delete(position);
            this.items.set(position, image);
        }
        return image;
    }

    set(position: number, image: string) {
        this.items.delete(position);
        this.items.set(position, image);
        while (this.items.size > this.max) {
            const oldest = this.items.keys().next().value as number;
            this.items.delete(oldest);
        }
    }

    get size() {
        return this.items.size;
    }
}

// Torrents played through the streaming server: off unless allowed.
export const isTorrentTarget = (target: { key: string } | null, stream: { infoHash?: string } | null | undefined) => (
    Boolean(stream?.infoHash) || Boolean(target?.key.startsWith('bt:'))
);

export type Availability =
    'pending' | 'ready' | 'unsupported' | 'disabled' | 'torrent' | 'incompatible' | 'offline' | 'budget' | 'refused';

// Can a new thumbnail be asked for now? (cached ones are always shown)
export const canExtract = (availability: Availability, pausedUntil: number, buffering: boolean, now: number) => (
    (availability === 'ready' || availability === 'pending' || (availability === 'refused' && now >= pausedUntil)) &&
    !buffering && now >= pausedUntil
);
