// Fork addition: which audio track to select when a video loads. See CUSTOM.md.
//
// Pure logic, no React: tracks as mpv lists them (its `track-list`, which
// keeps the titles that ShellVideo drops for tracks without a language), and
// the rules of the "Autosync / perso" settings.
//
// 1. Never a track whose language is blacklisted (default: rus, ukr).
// 2. Else the first track of a preferred language, in the order of the list.
// 3. Else Stremio's own preferred audio languages (Settings > Player > Audio),
//    so that setting keeps its meaning.
// 4. Else the first track not blacklisted.
// 5. All blacklisted: nothing is selected here (Stremio's choice stays).
//
// A track without a language, or with one that is not a language ("und",
// "mul", a codec name...), is taken as Russian when its title has Cyrillic or
// a Russian dubbing marker (MVO, DVO, Дубляж...), or as Ukrainian when the
// Cyrillic has letters only Ukrainian uses (і, ї, є, ґ).

import langs from 'langs';

export type MpvTrack = {
    id: number | string,
    type: string,
    lang?: string | null,
    title?: string | null,
    selected?: boolean,
    default?: boolean,
};

export type AudioRules = {
    blacklist: string[],
    preferred: string[],
    markers: string[],
    // Stremio's audioLanguage and secondaryAudioLanguage, in that order.
    stremioLanguages: (string | null | undefined)[],
};

export type AudioReason = 'preferred' | 'stremio-language' | 'first-allowed' | 'all-blacklisted' | 'no-tracks';

export type SeenTrack = {
    // Stremio's id of the track (ShellVideo's): 'EMBEDDED_' + mpv id.
    id: string,
    mpvId: string,
    title: string,
    // Normalised language, or null when the track has none worth trusting.
    language: string | null,
    // Language assumed from the title, for a track without a trusted one.
    assumed: string | null,
    blacklisted: boolean,
};

export type AudioChoice = {
    trackId: string | null,
    reason: AudioReason,
    // The language that decided (preferred or Stremio's), if any.
    language: string | null,
    tracks: SeenTrack[],
};

// Codes that say nothing about the language spoken.
const NOT_A_LANGUAGE = new Set(['und', 'unk', 'unknown', 'mul', 'mis', 'zxx', 'none', 'n/a', 'na', 'other']);

// "rus", "ru", "RUS", "Russian", "ru-RU" -> "rus"; null when not a language.
export const normalizeLanguage = (value: string | null | undefined): string | null => {
    if (typeof value !== 'string') return null;
    const code = value.trim().toLowerCase();
    if (code.length === 0 || NOT_A_LANGUAGE.has(code) || /^q[a-t][a-z]$/.test(code)) return null;
    const base = code.split(/[-_]/)[0];
    for (const key of ['1', '2', '2B', '2T', '3'] as const) {
        const found = langs.where(key, base);
        if (found) return found['2'];
    }
    const named = langs.all().find((lang) => lang.name.toLowerCase() === code || lang.local.toLowerCase() === code);
    return named ? named['2'] : null;
};

export const normalizeList = (values: (string | null | undefined)[]) => {
    const list: string[] = [];
    for (const value of values) {
        const code = normalizeLanguage(value);
        if (code !== null && !list.includes(code)) list.push(code);
    }
    return list;
};

const CYRILLIC = /\p{Script=Cyrillic}/u;
const UKRAINIAN_LETTERS = /[іїєґІЇЄҐ]/u;

const escapeRegExp = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

// Whole words only, any case: "MVO" in "Rus MVO" but not in "MVOX".
export const hasMarker = (title: string, markers: string[]) => markers.some((marker) => {
    const word = marker.trim();
    if (word.length === 0) return false;
    return new RegExp(`(^|[^\\p{L}\\p{N}])${escapeRegExp(word)}($|[^\\p{L}\\p{N}])`, 'iu').test(title);
});

export const assumeLanguage = (title: string, markers: string[]): string | null => {
    if (UKRAINIAN_LETTERS.test(title)) return 'ukr';
    if (CYRILLIC.test(title) || hasMarker(title, markers)) return 'rus';
    return null;
};

export const describeTracks = (tracks: MpvTrack[], rules: Pick<AudioRules, 'blacklist' | 'markers'>): SeenTrack[] => {
    const blacklist = normalizeList(rules.blacklist);
    return tracks
        .filter((track) => track.type === 'audio')
        .map((track) => {
            const title = typeof track.title === 'string' ? track.title : '';
            const language = normalizeLanguage(track.lang);
            const assumed = language === null ? assumeLanguage(title, rules.markers) : null;
            const effective = language ?? assumed;
            return {
                id: `EMBEDDED_${track.id}`,
                mpvId: String(track.id),
                title,
                language,
                assumed,
                blacklisted: effective !== null && blacklist.includes(effective),
            };
        });
};

const effectiveLanguage = (track: SeenTrack) => track.language ?? track.assumed;

export const chooseAudioTrack = (tracks: MpvTrack[], rules: AudioRules): AudioChoice => {
    const seen = describeTracks(tracks, rules);
    if (seen.length === 0) return { trackId: null, reason: 'no-tracks', language: null, tracks: seen };

    const allowed = seen.filter((track) => !track.blacklisted);
    if (allowed.length === 0) return { trackId: null, reason: 'all-blacklisted', language: null, tracks: seen };

    const steps: [AudioReason, string[]][] = [
        ['preferred', normalizeList(rules.preferred)],
        ['stremio-language', normalizeList(rules.stremioLanguages)],
    ];
    for (const [reason, languages] of steps) {
        for (const language of languages) {
            const track = allowed.find((candidate) => effectiveLanguage(candidate) === language);
            if (track) return { trackId: track.id, reason, language, tracks: seen };
        }
    }

    return { trackId: allowed[0].id, reason: 'first-allowed', language: null, tracks: seen };
};

// One line for the UI log: "1:jpn Japanese | 2:rus? MVO [x] | 3:eng".
// "?" marks a language assumed from the title, "[x]" a blacklisted track.
export const summarizeTracks = (tracks: SeenTrack[], titleLength = 24) => tracks.map((track) => {
    const language = track.language ?? (track.assumed !== null ? `${track.assumed}?` : 'und');
    const title = track.title.length > titleLength ? `${track.title.slice(0, titleLength - 1)}…` : track.title;
    return [`${track.mpvId}:${language}`, title, track.blacklisted ? '[x]' : ''].filter(Boolean).join(' ');
}).join(' | ');
