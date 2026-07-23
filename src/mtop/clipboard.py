"""Best-effort copy to the *local* clipboard via the OSC 52 terminal escape.

Unlike xclip/pbcopy (which would target the machine MTOP runs on), the escape
is handled by the terminal emulator displaying MTOP, so it works over SSH.
Supported by iTerm2, kitty, WezTerm, Alacritty, foot and Windows Terminal;
inside tmux it needs ``set -g set-clipboard on``.
"""

import base64
import sys


def copy_to_clipboard(text: str) -> bool:
    """Copy ``text`` to the clipboard; return False if there is no tty."""
    if not text:
        return False
    payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
    seq = f"\x1b]52;c;{payload}\x07"
    try:
        # Write to the tty directly to bypass curses' stdout buffering; the
        # sequence prints nothing visible, so the screen stays intact.
        with open("/dev/tty", "w") as tty:
            tty.write(seq)
            tty.flush()
    except OSError:
        try:
            sys.stdout.write(seq)
            sys.stdout.flush()
        except OSError:
            return False
    return True
