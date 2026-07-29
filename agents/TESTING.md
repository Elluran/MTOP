# Testing: clickable tabs, footer hints & modal menus

How the mouse-support feature (clickable bottom-panel tabs, clickable footer
hints, clickable modal menu items) was verified. Two layers: permanent unit
tests in the repo, and a throwaway end-to-end harness driving the real curses
UI on a pseudo-terminal.

## 1. Unit tests — `tests/test_click.py` (permanent)

Run with: `python -m pytest tests/test_click.py` (21 tests).

Style follows the existing suite: `unittest` + `MagicMock` screens +
`@mock.patch("curses.color_pair", return_value=0)`.

### Pure helpers

| Area | What's covered |
|------|----------------|
| `tab_spans` / `tab_at` | Span layout (contiguous, starts at col 1), hit/miss per tab, outside clicks return None, respects `tabs` config (disabled tabs vanish, numbers adapt), narrow-screen truncation, `draw_tabs` renders exactly the computed spans |
| `draw_hints` / `hint_at` | Segments joined with `" · "`, spans recorded only for actionable segments, truncation drops tail segments, zero width draws nothing, hit-testing edges |
| `window_coords` | Screen→window translation inside the window, None outside (all four sides) |

### Modal menus (no real terminal)

Technique: `mock.patch.object(<module>.curses, "newwin", ...)` returns a
`MagicMock` window whose `getmaxyx`/`getbegyx` match the geometry the real
code computes; `getch.side_effect` replays `[curses.KEY_MOUSE, 27]`; the
module's `mouse_event` is patched to return a synthetic
`(x, y, curses.BUTTON1_CLICKED)` at the computed screen position of the
target row.

| Menu | Checks |
|------|--------|
| Filter menu (`show_filter_menu`) | Click toggles a checkbox item; click on a section header does nothing; click outside the window is ignored; click on a radio item replaces the section selection |
| Workspace menu (`show_workspace_menu`) | Click selects-and-confirms the item; Esc still aborts with None |
| Confirmation dialog (`show_confirmation_dialog`) | Click "Yes" → True; click "No" → False |

## 2. Integration tests — `tests/itest/` (pty harness)

Mocks can't validate coordinate math against *real* ncurses mouse decoding,
so the actual views are driven on a pseudo-terminal. The harness lives in
`tests/itest/` but is **deliberately not collected by pytest** (file names
don't match `test_*.py`): it is slow (~1 min) and terminal-sensitive. Run it
manually from the repo root: `python tests/itest/run_itest.py`.

- `driver.py` — runs one view per process (selected by `MTOP_TEST_MODE`) with
  the **entire cloud layer stubbed** (`list_jobs`, allocations, monitoring,
  nodes) so nothing touches the network or real jobs. Records outcomes
  (switched tabs, opened menus, returned values, decoded mouse events) to a
  JSON file under the system temp dir.
- `run_itest.py` — expect-style runner: `pty.openpty()` + `TIOCSWINSZ`
  (80x24 or 160x24), spawns the driver with `TERM=xterm-256color` from the
  repo root, injects input with delays, asserts the recorded JSON.

### Terminal quirks discovered (why the first attempts failed)

- **SGR 1006 mouse format**: this environment's terminfo has `kmous=\E[<`,
  not classic X10. Injected reports must be
  `ESC [ < Cb ; Cx ; Cy M` (press) / `...m` (release), 1-based coords.
  X10 (`ESC [ M ...`) decodes byte-by-byte as Esc, `[`, `M`, ... — which
  initially caused the action menu test to "pass" for the wrong reason
  (Esc closed it).
- **Press/release must be separate bursts** (~120 ms apart). A real terminal
  never batches them; batching desyncs ncurses' mouse queue (`getmouse`
  starts failing on trailing events). Button-release events arrive as extra
  `KEY_MOUSE`s with `BUTTON1_RELEASED` and are correctly ignored by
  `is_left_click`.
- **`^C` needs ISIG cleared** on the pty: with no foreground process group
  the signal goes nowhere, so `\x03` must be delivered as a plain byte for
  the app to quit.

### Checks (all 16 PASS)

| Mode | Checks |
|------|--------|
| Main jobs view | Click "2 Queue" tab → `_switch_view("queue")`; click "Tab filters" hint → `open_filter_menu` called (dispatched via `curses.ungetch`) |
| Settings view | Click "Workspace" field → editor opened; click "1 Jobs" tab → view returns "jobs" |
| Filter menu | Click "Pending" row → selection becomes {Running, Pending} |
| Job action menu | Click "Close" → menu returns (no API calls) |
| Confirmation dialog | Click "Yes" → True |
| Resource screen (Jupyter mode) | Click "2 Queue" tab → returns "queue" |
| Free-nodes screen | Click "3 Jupyter" tab → returns "jupyter" |

Each mode also asserts a clean exit (rc=0). Wheel scroll paths were left
untouched and covered by existing behavior; release events were explicitly
observed to be ignored.

## 3. Results

- Unit suite: **205 passed** (the formerly pre-existing
  `test_workload_field_mapping` failure has since been fixed).
- Integration harness: **16/16 checks PASS**. (The "Tab filters" hint click
  coordinate was updated after the Tags tab shifted the footer layout —
  the check now clicks inside the current hint span.)

## 4. Reproducing

```bash
# Unit tests
cd /home/jovyan/ellur4n/mtop
python -m pytest tests/ -q

# Integration harness (not collected by pytest; ~1 min)
python tests/itest/run_itest.py
```

Manual smoke test in a real terminal: run `mtop`, click footer tabs,
click "Tab filters" in the footer, click items in the modal, click a job
name (copy notice), open a job's action menu with Enter and click options.
