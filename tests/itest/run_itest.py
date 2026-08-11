"""End-to-end integration checks for the clickable UI (mouse support).

Drives the real curses views on a pseudo-terminal with a fully stubbed cloud
layer (see driver.py) and injects SGR 1006 mouse reports
(ESC [ < Cb ; Cx ; Cy M/m, 1-based coords), asserting recorded outcomes.

Not collected by pytest (file name doesn't match test_*.py) because it is
slow (~1 min) and terminal-sensitive. Run manually from the repo root:

    python tests/itest/run_itest.py

Exits non-zero on the first failed check.

Notes for porting/debugging:
- Requires a terminfo entry with SGR mouse (kmous=\\E[<, e.g. xterm-256color).
- Press and release are sent as separate bursts (~120 ms apart), mimicking a
  real terminal; batching them desyncs ncurses' mouse queue.
- ISIG is cleared on the pty so ^C reaches the app as a plain byte (there is
  no foreground process group to signal).
"""
import fcntl
import json
import os
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))
DRIVER = os.path.join(HERE, "driver.py")
OUT_DIR = os.path.join(tempfile.gettempdir(), "mtop_itest")
os.makedirs(OUT_DIR, exist_ok=True)


def press(x, y):
    """SGR 1006 left-button press (1-based coords)."""
    return f"\x1b[<0;{x + 1};{y + 1}M".encode()


def release(x, y):
    """SGR 1006 left-button release (final 'm')."""
    return f"\x1b[<0;{x + 1};{y + 1}m".encode()


def click(x, y):
    """A realistic click: press, short pause, release, as separate bursts."""
    return [(0.0, press(x, y)), (0.12, release(x, y))]


def click_at(delay, x, y):
    """click() with an initial settle delay before the press."""
    actions = click(x, y)
    actions[0] = (delay, actions[0][1])
    return actions


def two_clicks_at(delay, x, y):
    """Two separate clicks on the same cell: select, then open."""
    second = click(x, y)
    second[0] = (0.6, second[0][1])
    return click_at(delay, x, y) + second


def run_mode(mode, actions, rows=24, cols=80, timeout=20):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    # Deliver ^C as a plain byte to the app (no foreground pgrp for SIGINT).
    attrs = termios.tcgetattr(slave)
    attrs[3] = attrs[3] & ~termios.ISIG  # lflag
    termios.tcsetattr(slave, termios.TCSANOW, attrs)
    env = dict(os.environ)
    env.update(
        TERM="xterm-256color",
        MTOP_TEST_MODE=mode,
        MTOP_TEST_OUT=os.path.join(OUT_DIR, f"{mode}.json"),
    )
    if os.path.exists(env["MTOP_TEST_OUT"]):
        os.unlink(env["MTOP_TEST_OUT"])
    proc = subprocess.Popen(
        [sys.executable, DRIVER],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        cwd=REPO_ROOT,
        close_fds=True,
    )
    os.close(slave)
    output = b""
    start = time.time()

    def drain(seconds):
        nonlocal output
        deadline = time.time() + seconds
        while time.time() < deadline:
            r, _, _ = select.select([master], [], [], 0.05)
            if r:
                try:
                    output += os.read(master, 65536)
                except OSError:
                    return

    try:
        for delay, data in actions:
            drain(delay)
            os.write(master, data)
        while proc.poll() is None and time.time() - start < timeout:
            drain(0.1)
    finally:
        if proc.poll() is None:
            proc.kill()
        os.close(master)
    proc.wait()

    result = None
    if os.path.exists(env["MTOP_TEST_OUT"]):
        with open(env["MTOP_TEST_OUT"]) as fh:
            result = json.load(fh)
    return proc.returncode, result, output


failures = []


def check(name, cond, detail=""):
    status = "PASS" if cond else "FAIL"
    print(f"[{status}] {name} {detail}")
    if not cond:
        failures.append(name)


def main():
    # --- main view: click the Queue tab, then the "Tab filters" hint ---
    # Hint x must land inside the "Tab filters" span, which starts right after
    # the tab panel (tabs_end + 2 = 60 with all six tabs enabled).
    rc, result, output = run_mode(
        "main",
        click_at(2.0, 12, 23) + click_at(1.0, 65, 23) + [(1.0, b"\x03")],
        cols=160,
    )
    check("main: exit clean", rc == 0, f"rc={rc}")
    check(
        "main: tab click switches view",
        result and result["switch"] == ["queue"],
        f"switch={result and result['switch']}",
    )
    check(
        "main: hint click opens filter menu",
        result and result["menus"] == ["open_filter_menu"],
        f"menus={result and result['menus']}",
    )
    if rc != 0:
        print(output.decode(errors="replace")[-2000:])

    # --- main view: a click selects a job row, clicking it again opens it ---
    # Rows are drawn at screen rows 10 and 12 (separated by a rule); the first
    # one is selected on startup, so the checks below click the second.
    rc, result, output = run_mode(
        "main",
        click_at(2.0, 5, 12) + [(1.0, b"\x03")],
        cols=160,
    )
    check(
        "main: first click on a job row opens nothing",
        result and result["menus"] == [],
        f"menus={result and result['menus']}",
    )
    rc, result, output = run_mode(
        "main",
        two_clicks_at(2.0, 5, 12) + [(1.0, b"\x03")],
        cols=160,
    )
    check(
        "main: second click on a job row opens the action menu",
        result and result["menus"] == ["open_action_menu"],
        f"menus={result and result['menus']}",
    )
    if rc != 0:
        print(output.decode(errors="replace")[-2000:])

    # --- settings view: click the Workspace field, then the Jobs tab ---
    rc, result, output = run_mode(
        "settings",
        click_at(1.5, 5, 3) + click_at(1.0, 3, 23),
    )
    check("settings: exit clean", rc == 0, f"rc={rc}")
    check(
        "settings: field click opens editor",
        result and result["menus"] == ["_edit_workspace_field"],
        f"menus={result and result['menus']}",
    )
    check(
        "settings: tab click leaves view",
        result and result["result"] == "jobs",
        f"result={result and result['result']}",
    )
    if rc != 0:
        print(output.decode(errors="replace")[-2000:])

    # --- filter menu: click the "Pending" item, then Esc ---
    rc, result, output = run_mode(
        "filtermenu",
        click_at(1.5, 23, 14) + [(1.0, b"\x1b")],
    )
    selected = {tuple(item) for item in (result or {}).get("result", [])}
    check("filtermenu: exit clean", rc == 0, f"rc={rc}")
    check(
        "filtermenu: click toggles item",
        selected == {(0, "Running"), (0, "Pending")},
        f"selected={selected}",
    )
    if rc != 0:
        print(output.decode(errors="replace")[-2000:])

    # --- action menu: click "Close" ---
    rc, result, output = run_mode("actionmenu", click_at(1.5, 12, 18))
    check("actionmenu: exit clean", rc == 0, f"rc={rc}")
    check(
        "actionmenu: click Close returns",
        result and result["result"] == "returned",
        f"result={result and result['result']}",
    )
    if rc != 0:
        print(output.decode(errors="replace")[-2000:])

    # --- confirmation dialog: click "Yes" ---
    rc, result, output = run_mode("confirm", click_at(1.5, 12, 14))
    check("confirm: exit clean", rc == 0, f"rc={rc}")
    check(
        "confirm: click Yes confirms",
        result and result["result"] is True,
        f"result={result and result['result']}",
    )
    if rc != 0:
        print(output.decode(errors="replace")[-2000:])

    # --- resource screen (Jupyter mode): click the Queue tab ---
    rc, result, output = run_mode("resource", click_at(1.5, 12, 23))
    check("resource: exit clean", rc == 0, f"rc={rc}")
    check(
        "resource: tab click leaves view",
        result and result["result"] == "queue",
        f"result={result and result['result']}",
    )
    if rc != 0:
        print(output.decode(errors="replace")[-2000:])

    # --- free-nodes screen: click the Jupyter tab ---
    rc, result, output = run_mode("freenodes", click_at(1.5, 22, 23))
    check("freenodes: exit clean", rc == 0, f"rc={rc}")
    check(
        "freenodes: tab click leaves view",
        result and result["result"] == "jupyter",
        f"result={result and result['result']}",
    )
    if rc != 0:
        print(output.decode(errors="replace")[-2000:])

    print()
    if failures:
        print(f"{len(failures)} check(s) FAILED")
        sys.exit(1)
    print("All integration checks passed")


if __name__ == "__main__":
    main()
