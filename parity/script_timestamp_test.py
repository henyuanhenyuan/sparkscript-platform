"""Status changes must always invalidate a previous optimistic concurrency token."""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from app.core.scripts import actions as script_actions


class ScriptTimestampTests(unittest.TestCase):
    def test_repeated_status_changes_within_one_millisecond_advance_the_token(self):
        instant = datetime(2026, 12, 4, 8, 30, 0, 123900, tzinfo=timezone.utc)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return instant

        previous = "2026-12-04T08:30:00.123Z"
        with patch.object(script_actions, "datetime", Clock):
            for _ in range(5):
                current = script_actions._monotonic(previous)
                self.assertGreater(datetime.fromisoformat(current), datetime.fromisoformat(previous))
                previous = current

    def test_clock_rollback_still_advances_a_future_token(self):
        previous = "2099-01-01T00:00:00.999Z"
        self.assertEqual(script_actions._monotonic(previous), "2099-01-01T00:00:01.000Z")

    def test_an_older_token_uses_current_time_in_milliseconds(self):
        instant = datetime(2026, 12, 4, 8, 30, 0, 123900, tzinfo=timezone.utc)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return instant

        with patch.object(script_actions, "datetime", Clock):
            self.assertEqual(script_actions._monotonic("2026-12-04T08:29:59.999Z"),
                             "2026-12-04T08:30:00.123Z")