"""UI sync events written to the service log: what is kept, what never is."""

from __future__ import annotations

import logging
import unittest

from autosync import uilog

NOW = 1_796_740_000_000


class SanitizeTests(unittest.TestCase):
    def test_known_event_keeps_job_time_and_plain_fields(self) -> None:
        event = uilog.sanitize_event({
            "event": "partial-applied", "jobId": "d7857676d7857676", "at": NOW,
            "details": {"seq": 5, "step": 1, "selected": True, "reason": "progress"},
        }, NOW)
        self.assertEqual(event["job"], "d7857676")
        self.assertEqual(event["at"], NOW)
        self.assertEqual(event["fields"], {"seq": 5, "step": 1, "selected": True, "reason": "progress"})

    def test_audio_choice_keeps_cyrillic_titles(self) -> None:
        event = uilog.sanitize_event({
            "event": "audio-selected", "at": NOW,
            "details": {"run": 1, "reason": "first-allowed", "chosen": "1:jpn",
                        "tracks": "1:jpn Japanese | 2:rus? Многоголосый [x]"},
        }, NOW)
        self.assertEqual(event["event"], "audio-selected")
        self.assertEqual(event["fields"]["tracks"], "1:jpn Japanese | 2:rus? Многоголосый [x]")

    def test_unknown_event_and_bad_shapes_are_refused(self) -> None:
        self.assertIsNone(uilog.sanitize_event({"event": "anything"}, NOW))
        self.assertIsNone(uilog.sanitize_event("click", NOW))
        self.assertIsNone(uilog.sanitize_event({"event": None}, NOW))

    def test_no_stream_url_nor_subtitle_text(self) -> None:
        event = uilog.sanitize_event({"event": "error", "at": NOW, "details": {
            "message": "Echec sur https://debrid.example/dl/abc?token=secret puis magnet:?xt=urn:btih:abc",
            "url": "https://debrid.example/video.mkv",
            "srtUrl": "http://127.0.0.1:11488/result/abc.srt",
            "text": "1\n00:00:01,000 --> 00:00:02,000\nBonjour",
            "nested": {"url": "https://x"},
            "list": ["https://x"],
        }}, NOW)
        line = uilog.format_event(event)
        self.assertNotIn("debrid.example", line)
        self.assertNotIn("token", line)
        self.assertNotIn("btih", line)
        self.assertNotIn("Bonjour", line)
        self.assertNotIn("127.0.0.1", line)
        self.assertEqual(set(event["fields"]), {"message"})
        self.assertIn("<url>", event["fields"]["message"])

    def test_sizes_are_capped(self) -> None:
        details = {f"k{i}": i for i in range(40)}
        details["k0"] = "x" * 5000
        event = uilog.sanitize_event({"event": "click", "details": details}, NOW)
        self.assertLessEqual(len(event["fields"]), uilog.MAX_FIELDS)
        self.assertEqual(len(event["fields"]["k0"]), uilog.MAX_STRING)

    def test_bad_job_id_and_far_time_are_dropped(self) -> None:
        event = uilog.sanitize_event({"event": "seek", "jobId": "../etc", "at": NOW + 30 * 24 * 3600 * 1000}, NOW)
        self.assertNotIn("job", event)
        self.assertNotIn("at", event)

    def test_line_is_one_line(self) -> None:
        event = uilog.sanitize_event({"event": "error", "details": {"message": "a\nb\rc"}}, NOW)
        self.assertNotIn("\n", uilog.format_event(event))


class WriteTests(unittest.TestCase):
    def test_events_are_logged_and_rate_limited(self) -> None:
        payload = {"events": [{"event": "click", "details": {"mode": "auto"}}] * 10 + [{"event": "nope"}]}
        with self.assertLogs("autosync.ui", logging.INFO) as logs:
            written = uilog.write_events(payload, uilog.RateLimit(limit=4))
        self.assertEqual(written, 4)
        infos = [line for line in logs.output if line.startswith("INFO")]
        self.assertEqual(len(infos), 4)
        self.assertIn("ui click mode=auto", infos[0])
        self.assertTrue(any(line.startswith("WARNING") for line in logs.output))

    def test_events_per_request_are_capped(self) -> None:
        payload = {"events": [{"event": "seek"}] * (uilog.MAX_EVENTS_PER_REQUEST + 20)}
        with self.assertLogs("autosync.ui", logging.INFO):
            written = uilog.write_events(payload, uilog.RateLimit())
        self.assertEqual(written, uilog.MAX_EVENTS_PER_REQUEST)


if __name__ == "__main__":
    unittest.main()
