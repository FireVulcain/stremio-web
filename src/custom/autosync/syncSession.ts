// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.
//
// Bookkeeping of synced tracks, without React, so it can be tested on its own:
// which results of a run are added to the player, which one is selected, and
// which synced tracks the menu lists.

import { sameTimings } from './srtTiming';

type Identified = { id: string };

// Synced tracks of one video, across runs: the original each one was made
// from, and the add order per original. stremio-video cannot remove a track,
// so older synced tracks of an original are hidden from the menu instead.
export class SyncedTracks<S extends Identified> {
    private sources = new Map<string, S>();
    private order = new Map<string, string[]>();

    add(id: string, source: S) {
        this.sources.set(id, source);
        const ids = this.order.get(source.id) ?? [];
        this.order.set(source.id, ids.filter((other) => other !== id).concat(id));
    }

    sourceOf(id: string): S | undefined {
        return this.sources.get(id);
    }

    clear() {
        this.sources.clear();
        this.order.clear();
    }

    // One synced entry per original: the newest one the player lists (an older
    // one stays until the newer one is listed), plus the one shown.
    visible<T extends Identified>(tracks: T[], selectedId: string | null): T[] {
        const listed = new Set(tracks.map((track) => track.id));
        const newest = new Map<string, string>();
        for (const [sourceId, ids] of this.order) {
            const id = [...ids].reverse().find((candidate) => listed.has(candidate));
            if (id !== undefined) newest.set(sourceId, id);
        }
        return tracks.filter((track) => {
            const source = this.sources.get(track.id);
            return !source || track.id === selectedId || newest.get(source.id) === track.id;
        });
    }
}

export type Offer = {
    // Partial results are numbered from 1 in the order they are added.
    step?: number,
    // Select the new track: false only after a manual choice of the user.
    select: boolean,
};

// A result that is not added: a partial after the end of the job, or one with
// the timings of the last result.
export type Drop = { dropped: 'late' | 'same-timings' };

export const isDrop = (result: Offer | Drop): result is Drop => 'dropped' in result;

// One click on the sync button: partial results, then the final one.
export class SyncRun {
    private applied: { buffer: ArrayBuffer, final: boolean } | null = null;
    private done = false;
    private manual = false;
    private partials = 0;
    private readonly tracks = new Set<string>();

    // originalId: the track the sync was made from.
    constructor(readonly originalId: string | null = null) {}

    // The job is over: partial results still downloading are now useless.
    jobDone() {
        this.done = true;
    }

    owns(id: string | null): boolean {
        return id !== null && this.tracks.has(id);
    }

    // The user picked a subtitle in the menu (null: subtitles off). Only a
    // choice other than this run's tracks stops the run from selecting.
    picked(id: string | null) {
        this.manual = !this.owns(id);
    }

    // A result arrived. Returns how to add it, or why it is dropped. The final
    // result is always added after a partial, so that the menu ends on it even
    // when the timings did not change.
    offer(id: string, buffer: ArrayBuffer, final: boolean): Offer | Drop {
        if (!final && this.done) return { dropped: 'late' };
        if (this.applied && sameTimings(this.applied.buffer, buffer) && (!final || this.applied.final)) {
            return { dropped: 'same-timings' };
        }
        this.applied = { buffer, final };
        this.tracks.add(id);
        if (!final) this.partials += 1;
        return { step: final ? undefined : this.partials, select: !this.manual };
    }

    get finished(): boolean {
        return this.done;
    }

    // A manual choice stopped the run from selecting its results.
    get overridden(): boolean {
        return this.manual;
    }

    // The last result added, if it was a partial one.
    get showsPartial(): boolean {
        return this.applied !== null && !this.applied.final;
    }
}
