"""Shared helpers for curses UI tests.

MagicMock screen/window factories and config patchers used across the suite,
so each test file doesn't re-implement them. Importable from both pytest and
plain ``unittest discover`` runs (the tests directory is on sys.path in both).
"""

from unittest import mock
from unittest.mock import MagicMock

DEFAULT_HEIGHT = 24
DEFAULT_WIDTH = 80


def all_tabs():
    """Force the default all-tabs-enabled config for layout/navigation tests."""
    return mock.patch("mtop.ui.tabs.cfg.tabs", None, create=True)


def make_stdscr(keys=None, height=DEFAULT_HEIGHT, width=DEFAULT_WIDTH):
    """A MagicMock main screen with an optional scripted getch sequence."""
    stdscr = MagicMock()
    stdscr.getmaxyx.return_value = (height, width)
    if keys is not None:
        stdscr.getch.side_effect = keys
    return stdscr


def make_mock_win(height, width, y, x, keys=None):
    """A MagicMock curses window with geometry and an optional getch script."""
    win = MagicMock()
    win.getmaxyx.return_value = (height, width)
    win.getbegyx.return_value = (y, x)
    if keys is not None:
        win.getch.side_effect = keys
    return win


class SyncThread:
    """Drop-in for threading.Thread that runs the target synchronously.

    Makes background-refresh code paths deterministic in tests: the "thread"
    body executes during ``start()``, on the caller's thread.
    """

    def __init__(self, target=None, args=(), daemon=None):
        self._target = target
        self._args = args

    def start(self):
        if self._target is not None:
            self._target(*self._args)
