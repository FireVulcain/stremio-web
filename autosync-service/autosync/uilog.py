"""Sync events sent by the web UI, written to the service log.

The UI reports what it does with a job (click, partial and final results
received, applied or dropped, manual choices, seeks, errors) so that a problem
can be diagnosed from the logs alone. Each event is checked here before it is
written: known names only, a few short plain values, and nothing that could
carry a stream URL or subtitle text (URLs are masked, text fields refused).
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone

log = logging.getLogger("autosync.ui")

MAX_BODY_BYTES = 32 * 1024
MAX_EVENTS_PER_REQUEST = 50
# Events accepted per rolling minute; the rest is dropped with one warning.
MAX_EVENTS_PER_MINUTE = 600

EVENTS = frozenset({
    "click",               # sync button: mode, player position, original track kind
    "job-started",         # job id known: status, cached
    "partial-received",    # interim result seen in the job status
    "partial-applied",     # added to the player (step, selected or not)
    "partial-ignored",     # dropped: late, same-timings, load-failed, aborted
    "final-received",      # job done: stage, cached, warnings
    "final-applied",       # added to the player, selected or not
    "final-not-selected",  # the user had picked another subtitle
    "track-selected",      # stremio-video listed the track and the UI selected it
    "manual-pick",         # subtitle picked in the menu during or after a sync
    "seek",                # the player jumped while the job ran
    "error",               # error shown to the user
    "aborted",             # run cancelled (new click, other video): phase reached
    "audio-selected",      # perso: audio track picked at load (tracks seen, choice, reason)
    "best-start",          # Meilleur FR: trigger (auto or click), French candidates offered and asked
    "best-skipped",        # Meilleur FR not run: no candidate, not indexed, manual choice first...
    "best-candidate",      # one candidate as scored: rank, origin, score, match, coverage, correction
    "best-chosen",         # the winner: rank, kept as is or corrected, selected or not
    "best-error",          # search failed
    "sources-open",        # sources drawer opened: sources listed, addons still loading
    "source-chosen",       # source picked: rank, addon, title (no URL), cached or not, resume position
    "source-loaded",       # the new source plays: position asked and reached
    "source-failed",       # the new source failed: error code
    "source-subtitles",    # subtitle after the change: Meilleur FR relaunched, prompt shown, resync
    "thumbs-index",        # thumbnails: index ready (cached or read: requests, bytes) or not available
    "thumb-requested",     # thumbnail asked after the cursor stopped: grid position
    "thumb-cache",         # served from the cache (memory of the page or disk of the service)
    "thumb-extracted",     # key frame read and decoded: requests, bytes, time
    "thumb-cancelled",     # the cursor moved on, or left the bar
    "thumb-paused",        # the player is loading (buffering): no thumbnail meanwhile
    "thumb-refused",       # the server refused or cut: pause, retry delay
    "thumb-budget",        # request budget of the video reached: cached thumbnails only
    "thumb-unavailable",   # no thumbnail for this video: no index, torrent, service...
    "features",            # fork feature switches when the player starts: all, on, off
})

JOB_ID = re.compile(r"^[0-9a-f]{8,32}$")
KEY = re.compile(r"^[a-zA-Z][a-zA-Z0-9]{0,31}$")
# Keys that could hold subtitle text or a stream address: never written.
FORBIDDEN_KEYS = frozenset({"url", "srt", "srturl", "body", "bodybase64", "content", "text", "subtitle",
                            "stream", "streamurl", "video", "videourl", "buffer", "cues", "lines"})
URL = re.compile(r"\b(?:[a-z][a-z0-9+.-]*://|data:|blob:|magnet:)\S*", re.IGNORECASE)
MAX_FIELDS = 12
MAX_STRING = 200
MAX_AT_SKEW_MS = 7 * 24 * 3600 * 1000


def _clean_value(value):
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value if abs(value) < 2 ** 53 else None
    if isinstance(value, float):
        return round(value, 3) if value == value and abs(value) < 1e15 else None
    if isinstance(value, str):
        text = URL.sub("<url>", value.replace("\r", " ").replace("\n", " "))
        return text[:MAX_STRING]
    return None


def sanitize_event(raw, now_ms: float | None = None) -> dict | None:
    """The event as it will be written, or None if it is refused."""
    if not isinstance(raw, dict):
        return None
    name = raw.get("event")
    if name not in EVENTS:
        return None
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    event: dict = {"event": name}
    job = raw.get("jobId")
    if isinstance(job, str) and JOB_ID.match(job):
        event["job"] = job[:8]
    at = raw.get("at")
    if isinstance(at, (int, float)) and not isinstance(at, bool) and abs(at - now_ms) <= MAX_AT_SKEW_MS:
        event["at"] = int(at)
    fields: dict = {}
    details = raw.get("details")
    if isinstance(details, dict):
        for key, value in details.items():
            if len(fields) >= MAX_FIELDS:
                break
            if not isinstance(key, str) or not KEY.match(key) or key.lower() in FORBIDDEN_KEYS:
                continue
            if isinstance(value, (dict, list, tuple)):
                continue
            fields[key] = _clean_value(value)
    event["fields"] = fields
    return event


def format_event(event: dict) -> str:
    """One log line: `ui partial-applied job=d7857676 at=...Z step=1 selected=true`."""
    parts = ["ui", event["event"]]
    if "job" in event:
        parts.append(f"job={event['job']}")
    if "at" in event:
        stamp = datetime.fromtimestamp(event["at"] / 1000, tz=timezone.utc)
        parts.append(f"at={stamp.strftime('%H:%M:%S')}.{stamp.microsecond // 1000:03d}Z")
    for key, value in event["fields"].items():
        if isinstance(value, str) and value and re.fullmatch(r"[\w.:<>/+-]+", value):
            text = value
        else:
            text = json.dumps(value, ensure_ascii=False)
        parts.append(f"{key}={text}")
    return " ".join(parts)


class RateLimit:
    """At most `limit` events per rolling minute."""

    def __init__(self, limit: int = MAX_EVENTS_PER_MINUTE) -> None:
        self.limit = limit
        self.window_start = time.monotonic()
        self.count = 0
        self.warned = False

    def take(self, wanted: int) -> int:
        now = time.monotonic()
        if now - self.window_start >= 60:
            self.window_start, self.count, self.warned = now, 0, False
        granted = max(0, min(wanted, self.limit - self.count))
        self.count += granted
        if granted < wanted and not self.warned:
            self.warned = True
            log.warning("ui events over %d per minute: the rest of this minute is dropped", self.limit)
        return granted


def write_events(payload: dict, rate: RateLimit) -> int:
    """Writes the valid events of a request; returns how many were written."""
    events = payload.get("events")
    if not isinstance(events, list):
        return 0
    cleaned = [event for event in (sanitize_event(raw) for raw in events[:MAX_EVENTS_PER_REQUEST]) if event]
    granted = rate.take(len(cleaned))
    for event in cleaned[:granted]:
        log.info(format_event(event))
    return granted
