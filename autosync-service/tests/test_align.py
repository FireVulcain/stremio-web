"""Unit tests for the measurement of the correction alass applied.

python -m unittest tests.test_align   (from autosync-service/)
"""

from __future__ import annotations

import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync.align import FPS, measure, ratio_label, refine_borders  # noqa: E402
from autosync.subs import Cue  # noqa: E402

FPS_BY_LABEL = {label: fps for fps, label in FPS}


def fps_ratio(pair: str) -> float:
    reference, candidate = pair.split("/")
    return FPS_BY_LABEL[reference] / FPS_BY_LABEL[candidate]


def make_cues(minutes: float, seed: int) -> list[Cue]:
    rng = random.Random(seed)
    cues, t = [], 3000
    while t < minutes * 60_000:
        if rng.random() < 0.06:
            t += rng.randint(20_000, 90_000)
        length = rng.randint(800, 4000)
        cues.append(Cue(t, t + length, "x"))
        t += length + rng.randint(150, 3000)
    return cues


def apply(cues: list[Cue], ratio: float, offset_ms: float, cut_at_ms: int | None = None,
          cut_ms: int = 0) -> list[Cue]:
    """What alass outputs: one ratio for the file, one offset per segment, rounded to ms."""
    out = []
    for cue in cues:
        shift = offset_ms + (cut_ms if cut_at_ms is not None and cue.start >= cut_at_ms else 0)
        out.append(Cue(round(cue.start * ratio + shift), round(cue.end * ratio + shift), cue.text))
    return out


class RatioTest(unittest.TestCase):
    PAIRS = ["24/23,976", "23,976/24", "30/29,97", "29,97/30", "25/24", "24/25",
             "25/23,976", "23,976/25", "30/25", "25/30"]

    def test_every_framerate_pair_is_found(self):
        cues = make_cues(110, seed=1)
        for pair in self.PAIRS:
            with self.subTest(pair=pair):
                ratio = fps_ratio(pair)
                correction = measure(cues, apply(cues, ratio, -1800))
                self.assertAlmostEqual(correction.ratio, ratio, places=6)
                self.assertLessEqual(abs(correction.offset_ms + 1800), 2)
                self.assertEqual(correction.to_dict()["splits"], 0)
                self.assertIn(pair, correction.ratio_label or "")

    def test_1001_is_not_mistaken_for_no_change(self):
        # 3 ms between two cues, 6.6 s at the end of a 110 min film.
        cues = make_cues(110, seed=2)
        correction = measure(cues, apply(cues, 1001 / 1000, 500))
        self.assertAlmostEqual(correction.ratio, 1.001, places=6)
        self.assertEqual(correction.ratio_label, "24/23,976 ou 30/29,97")

    def test_no_change_stays_at_1(self):
        cues = make_cues(110, seed=3)
        correction = measure(cues, apply(cues, 1.0, 2500))
        self.assertEqual(correction.ratio, 1.0)
        self.assertIsNone(correction.ratio_label)
        self.assertEqual(correction.offset_ms, 2500)

    def test_1001_with_a_cut(self):
        cues = make_cues(110, seed=4)
        cut_at = 50 * 60_000
        correction = measure(cues, apply(cues, 1001 / 1000, -700, cut_at, -6000))
        self.assertAlmostEqual(correction.ratio, 1.001, places=6)
        self.assertEqual(correction.to_dict()["splits"], 1)
        offsets = sorted(segment.offset_ms for segment in correction.segments)
        self.assertLessEqual(abs(offsets[0] + 6700), 2)
        self.assertLessEqual(abs(offsets[1] + 700), 2)

    def test_25_24_is_not_mistaken_for_25_23976(self):
        # The two ratios differ by 0.1 %, as much as 1001/1000.
        cues = make_cues(110, seed=5)
        for pair in ("25/24", "25/23,976"):
            with self.subTest(pair=pair):
                correction = measure(cues, apply(cues, fps_ratio(pair), 0))
                self.assertEqual(correction.ratio_label, pair)


class LabelTest(unittest.TestCase):
    def test_labels(self):
        self.assertIsNone(ratio_label(1.0))
        self.assertIsNone(ratio_label(1.0002))
        self.assertEqual(ratio_label(25 / 24), "25/24")
        self.assertEqual(ratio_label(25 / (24000 / 1001)), "25/23,976")
        self.assertEqual(ratio_label(1.001), "24/23,976 ou 30/29,97")
        self.assertEqual(ratio_label(1 / 1.001), "23,976/24 ou 29,97/30")
        self.assertIsNone(ratio_label(1.07))


class RefineBordersTest(unittest.TestCase):
    """The case of the real episode (cuts2, full analysis): alass put the last cue
    before a cut on the far side, 5 s away from its line."""

    def setUp(self):
        # Reference every 4 s; the candidate is +1.5 s before the cut at 100 s, +6.5 s after.
        self.reference = [Cue(t, t + 1500, str(t)) for t in range(0, 200_000, 4000)]
        self.before = [Cue(c.start + (1500 if c.start < 100_000 else 6500), c.end, c.text) for c in self.reference]

    def corrected(self, wrong: set[int]) -> list[Cue]:
        out = []
        for i, (b, r) in enumerate(zip(self.before, self.reference)):
            offset = -6500 if (r.start >= 100_000) != (i in wrong) else -1500
            out.append(Cue(b.start + offset, b.end + offset, b.text))
        return out

    def test_cue_on_the_wrong_side_moves(self):
        last_before = max(i for i, r in enumerate(self.reference) if r.start < 100_000)
        after, moved = refine_borders(self.before, self.corrected({last_before, last_before + 1}), self.reference, 1.0)
        self.assertEqual(moved, 2)
        self.assertEqual([c.start for c in after], [r.start for r in self.reference])

    def test_correct_cut_is_left_alone(self):
        after, moved = refine_borders(self.before, self.corrected(set()), self.reference, 1.0)
        self.assertEqual(moved, 0)

    def test_cue_without_a_line_stays(self):
        # No reference line for the cue at 96 s: nothing says which side it belongs to.
        last_before = max(i for i, r in enumerate(self.reference) if r.start < 100_000)
        reference = [r for i, r in enumerate(self.reference) if i != last_before]
        after, moved = refine_borders(self.before, self.corrected({last_before}), reference, 1.0)
        self.assertEqual(moved, 0)


if __name__ == "__main__":
    unittest.main()
