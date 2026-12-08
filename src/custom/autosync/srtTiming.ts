// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.
//
// Cue timings of an SRT file, to tell whether the final result of a sync
// differs from the provisional one already loaded in the player.

const TIME = /(\d+):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d+):(\d{2}):(\d{2})[,.](\d{3})/g;

const toMs = (h: string, m: string, s: string, ms: string) =>
    ((Number(h) * 60 + Number(m)) * 60 + Number(s)) * 1000 + Number(ms);

export const srtTimings = (buffer: ArrayBuffer): number[][] => {
    const text = new TextDecoder('utf-8').decode(buffer);
    const timings: number[][] = [];
    for (const match of text.matchAll(TIME)) {
        timings.push([toMs(match[1], match[2], match[3], match[4]), toMs(match[5], match[6], match[7], match[8])]);
    }
    return timings;
};

// Same cues, each start and end within toleranceMs.
export const sameTimings = (a: ArrayBuffer, b: ArrayBuffer, toleranceMs = 50): boolean => {
    const first = srtTimings(a);
    const second = srtTimings(b);
    return first.length === second.length && first.every(([start, end], i) =>
        Math.abs(start - second[i][0]) <= toleranceMs && Math.abs(end - second[i][1]) <= toleranceMs);
};
