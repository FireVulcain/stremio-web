"""Single instance of the service: the lock in data/service.lock."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from autosync.server import acquire_instance_lock


class InstanceLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "data" / "service.lock"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_second_instance_is_refused_with_the_holder_pid(self) -> None:
        first, holder = acquire_instance_lock(self.path)
        self.assertIsNotNone(first)
        self.assertIsNone(holder)
        try:
            second, holder = acquire_instance_lock(self.path)
            self.assertIsNone(second)
            self.assertEqual(holder, str(os.getpid()))
        finally:
            first.close()

    def test_lock_is_free_again_once_released(self) -> None:
        first, _ = acquire_instance_lock(self.path)
        first.close()
        again, holder = acquire_instance_lock(self.path)
        self.assertIsNotNone(again)
        self.assertIsNone(holder)
        again.close()


if __name__ == "__main__":
    unittest.main()
