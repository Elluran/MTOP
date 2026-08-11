"""Tests for the startup "newer version on master" check."""

import unittest
from unittest import mock

from mtop import version_check
from mtop.ui.constants import PAIR_WARNING

PYPROJECT = """
[project]
name = "mtop"
version = "0.3.0"
"""


class ParseVersionTest(unittest.TestCase):
    def test_numeric_parts(self):
        self.assertEqual(version_check.parse_version("1.2.3"), (1, 2, 3))

    def test_suffix_is_dropped(self):
        self.assertEqual(version_check.parse_version("1.2.0rc1"), (1, 2, 0))

    def test_unparsable(self):
        self.assertIsNone(version_check.parse_version(""))
        self.assertIsNone(version_check.parse_version("dev"))
        self.assertIsNone(version_check.parse_version(None))


class LatestVersionTest(unittest.TestCase):
    def test_version_is_read_from_the_master_pyproject(self):
        response = mock.Mock(text=PYPROJECT)
        with mock.patch.object(version_check.http, "get", return_value=response) as get:
            self.assertEqual(version_check.latest_version(), "0.3.0")
        self.assertEqual(get.call_args[0][0], version_check.PYPROJECT_URL)


class UpdateMessageTest(unittest.TestCase):
    def _message(self, current, latest):
        with mock.patch.object(version_check, "installed_version", return_value=current), \
             mock.patch.object(version_check, "latest_version", return_value=latest):
            return version_check.update_message()

    def test_older_installed_version_is_reported(self):
        message = self._message("0.1.0", "0.3.0") or ""
        self.assertIn("0.1.0", message)
        self.assertIn("0.3.0", message)

    def test_same_version_is_quiet(self):
        self.assertIsNone(self._message("0.3.0", "0.3.0"))

    def test_newer_installed_version_is_quiet(self):
        self.assertIsNone(self._message("0.4.0", "0.3.0"))

    def test_unknown_versions_are_quiet(self):
        self.assertIsNone(self._message(None, "0.3.0"))
        self.assertIsNone(self._message("0.1.0", None))

    def test_a_failed_fetch_is_swallowed(self):
        with mock.patch.object(version_check, "installed_version", return_value="0.1.0"), \
             mock.patch.object(version_check, "latest_version", side_effect=OSError("offline")):
            self.assertIsNone(version_check.update_message())


class NotifyTest(unittest.TestCase):
    def test_notice_is_shown_in_orange_for_five_seconds(self):
        screen = mock.Mock()
        with mock.patch.object(version_check, "update_message", return_value="Update available"):
            version_check.notify_if_outdated(screen, seconds=5.0).join(timeout=2)
        screen.set_notice.assert_called_once_with("Update available", 5.0, PAIR_WARNING)

    def test_nothing_is_shown_when_up_to_date(self):
        screen = mock.Mock()
        with mock.patch.object(version_check, "update_message", return_value=None):
            version_check.notify_if_outdated(screen).join(timeout=2)
        screen.set_notice.assert_not_called()
