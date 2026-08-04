from datetime import datetime
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from accounts_core.backup_b2 import is_sunday_in_beirut


class BackupScheduleTests(SimpleTestCase):
    def test_sunday_detection_in_beirut(self):
        beirut = ZoneInfo("Asia/Beirut")
        sunday = datetime(2026, 8, 2, 0, 5, tzinfo=beirut)  # Sunday
        monday = datetime(2026, 8, 3, 0, 5, tzinfo=beirut)
        self.assertTrue(is_sunday_in_beirut(sunday))
        self.assertFalse(is_sunday_in_beirut(monday))
