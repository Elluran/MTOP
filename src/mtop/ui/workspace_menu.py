import curses

from mtop.ui.constants import PAIR_HEADER, PAIR_INFO, PAIR_NORMAL, PAIR_SELECTED
from mtop.ui.mouse import is_left_click, mouse_event, wheel_direction, window_coords

# Selectable workspaces (API ``region``), offered on first launch when none is
# configured yet and in the Settings tab; persisted to config.toml as ``region``.
WORKSPACES = ["DGX2-MT", "A100-MT", "SR003", "SR004", "SR005", "SR006", "SR008"]


def show_workspace_menu(stdscr, workspaces, title="Select a workspace"):
    """Show a blocking, single-select startup menu of workspaces.

    Used on launch when no workspace (``region``) is configured yet. Unlike the
    filter menu, a choice is mandatory: Enter confirms the highlighted item,
    a left click chooses the item under the mouse directly, and Esc/Ctrl+C
    aborts (returns None) so the caller can exit.

    Args:
        stdscr: The main curses screen.
        workspaces (list): Ordered list of workspace names to choose from.
        title (str): Heading shown above the list.

    Returns:
        str | None: The chosen workspace name, or None if the user aborted.
    """
    curses.curs_set(0)
    stdscr.nodelay(False)
    stdscr.timeout(-1)

    hint = "↑↓: Navigate  Enter: Select  Esc: Quit"
    content_widths = [len(w) + 6 for w in workspaces] + [len(hint), len(title)]
    menu_width = min(max(max(content_widths) + 4, 32), max(10, stdscr.getmaxyx()[1] - 2))
    menu_height = len(workspaces) + 6

    height, width = stdscr.getmaxyx()
    if height < 6 or width < 20 or not workspaces:
        return None
    menu_height = min(menu_height, height)
    menu_y = max(0, (height - menu_height) // 2)
    menu_x = max(0, (width - menu_width) // 2)

    menu_win = curses.newwin(menu_height, menu_width, menu_y, menu_x)
    menu_win.keypad(True)

    cursor = 0
    rows_top = 4

    while True:
        menu_win.erase()
        menu_win.box()
        menu_win.addstr(1, 2, title[: menu_width - 4], curses.color_pair(PAIR_HEADER) | curses.A_BOLD)
        menu_win.addstr(2, 2, hint[: menu_width - 4], curses.color_pair(PAIR_INFO))

        visible_rows = max(1, menu_height - rows_top - 1)
        top = max(0, min(cursor - visible_rows // 2, len(workspaces) - visible_rows))
        for i, name in enumerate(
            workspaces[top : top + visible_rows],
            start=top,
        ):
            y = rows_top + i - top
            if y >= menu_height - 1:
                break
            mark = "(*)" if i == cursor else "( )"
            text = f"  {mark} {name}".ljust(menu_width - 4)[: menu_width - 4]
            attr = curses.color_pair(PAIR_SELECTED) if i == cursor else curses.color_pair(PAIR_NORMAL)
            menu_win.addstr(y, 2, text, attr)

        menu_win.refresh()
        key = menu_win.getch()

        if key == curses.KEY_UP:
            cursor = (cursor - 1) % len(workspaces)
        elif key == curses.KEY_DOWN:
            cursor = (cursor + 1) % len(workspaces)
        elif key == curses.KEY_MOUSE:
            event = mouse_event()
            direction = wheel_direction(event)
            if direction:
                cursor = (cursor + direction) % len(workspaces)
            elif event is not None and is_left_click(event[2]):
                coords = window_coords(menu_win, event[0], event[1])
                if coords is not None:
                    wy, wx = coords
                    index = wy - rows_top + top
                    if 0 < wx < menu_width - 1 and 0 <= index < len(workspaces):
                        menu_win.clear()
                        return workspaces[index]
        elif key in (ord("\n"), curses.KEY_ENTER):
            menu_win.clear()
            return workspaces[cursor]
        elif key in (27, 3):  # Esc / Ctrl+C
            menu_win.clear()
            return None
