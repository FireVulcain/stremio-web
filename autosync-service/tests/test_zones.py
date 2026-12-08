"""Unit tests for the zone helpers (ratio re-choice, window trust).

python -m unittest tests.test_zones   (from autosync-service/)
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync.subs import Cue  # noqa: E402
from autosync.zones import Window, _contrast, _projected, zone_count  # noqa: E402


class ZoneCountTest(unittest.TestCase):
    def test_constant_runs(self):
        self.assertEqual(zone_count([1000, 1100, 1200, 9000, 9100, None, 9050]), 2)

    def test_drift_is_not_one_zone(self):
        # 300 ms between neighbours, 1.5 s overall: neighbours agree, the run does not.
        self.assertEqual(zone_count([0, 300, 600, 900, 1200, 1500]), 3)

    def test_empty(self):
        self.assertEqual(zone_count([None, None]), 0)


class ProjectedTest(unittest.TestCase):
    def test_drift_becomes_constant_at_the_right_ratio(self):
        # Candidate drifts at 1.001 with a +108.7 s offset: at ratio 1 each window
        # has another offset, at 1.001 all windows share one.
        windows = []
        for centre in (600_000, 3_000_000, 6_000_000, 9_000_000):
            candidate = (centre - 108_700) / 1.001
            window = Window(centre - 60_000, 120_000, [])
            window.offsets[1.0] = round(centre - candidate)
            windows.append(window)
        self.assertGreater(zone_count([w.offsets[1.0] for w in windows]), 1)
        projected = [_projected(w, 1.0, 1.001) for w in windows]
        self.assertEqual(zone_count(projected), 1)
        for offset in projected:
            self.assertAlmostEqual(offset, 108_700, delta=20)


class ContrastTest(unittest.TestCase):
    def test_regular_timing_has_no_contrast(self):
        # Cues every 2 s in both: every 2 s shift matches as well, the offset is not unique.
        reference = [Cue(t, t + 1500, "") for t in range(0, 120_000, 2000)]
        base = list(range(-200_000, 300_000, 2000))
        self.assertLess(_contrast(reference, base, 0, 0, 30_000), 0.1)

    def test_irregular_timing_is_unique(self):
        times, t = [], 0
        for k in range(60):
            t += 1200 + (k * 7919) % 3100
            times.append(t)
        reference = [Cue(t, t + 1000, "") for t in times]
        base = [t - 5000 for t in times]
        self.assertGreater(_contrast(reference, base, 5000, 5000, 30_000), 0.5)


if __name__ == "__main__":
    unittest.main()
