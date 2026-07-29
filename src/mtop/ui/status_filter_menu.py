import curses

from mtop.ui.mouse import is_left_click, mouse_event, wheel_direction, window_coords
from mtop.ui.constants import KEY_ESC, PAIR_HEADER, PAIR_INFO, PAIR_NORMAL, PAIR_SELECTED


def show_filter_menu(
    stdscr,
    sections,
    selected,
    radio_sections=None,
    on_change=None,
    modal_title="Filter"
):
    """Show a modal checkbox menu grouped into labelled sections.

    Args:
        stdscr: The main curses screen.
        sections (list): Ordered list of ``(title, items)`` pairs, where
            ``items`` is an ordered list of item values (strings).
        selected (set): Set of ``(section_index, item)`` tuples that are
            currently checked.
        radio_sections (set, optional): Section indices that behave as
            single-select (radio) groups. In such a section exactly one item
            is selected at a time: choosing an item deselects the others, and
            the "toggle all" shortcut ignores it.
        on_change (callable, optional): Called with the updated selection
            after every change while the menu remains open.
        modal_title (str, optional): Title shown at the top of the modal.

    Controls:
        ↑/↓    Move between items
        Enter  Toggle the highlighted item
        Click  Toggle the item under the mouse
        a      Toggle all on / all off (checkbox sections only)
        Esc    Close the menu

    Returns:
        set: The updated set of ``(section_index, item)`` tuples.
    """
    selected = set(selected)
    radio_sections = set(radio_sections or ())

    # Build the ordered list of rows to draw. Rows are one of:
    #   ("header", title) | ("empty",) | ("item", section_index, item)
    rows = []
    item_rows = []  # indices into rows that are selectable items
    for section_index, (title, items) in enumerate(sections):
        if section_index > 0:
            rows.append(("empty",))
        rows.append(("header", title))
        if not items:
            rows.append(("placeholder",))
            continue
        for item in items:
            rows.append(("item", section_index, item))
            item_rows.append(len(rows) - 1)

    all_keys = {(si, item) for si, (_, items) in enumerate(sections) for item in items}
    # Keys eligible for the "toggle all" shortcut (radio sections excluded).
    toggle_keys = {(si, item) for (si, item) in all_keys if si not in radio_sections}

    def label_for(row):
        if row[0] == "item":
            _, section_index, item = row
            is_selected = (section_index, item) in selected
            if section_index in radio_sections:
                mark = "(*)" if is_selected else "( )"
                return "  {} {}".format(mark, item)
            checked = "x" if is_selected else " "
            return "  [{}] {}".format(checked, item)
        if row[0] == "header":
            return row[1]
        if row[0] == "placeholder":
            return "  (none)"
        return ""

    hint = "Enter: select  a: all  Esc: close"
    content_widths = [len(label_for(r)) for r in rows] + [len(hint), len(modal_title)]
    menu_width = min(max(max(content_widths) + 4, 32), max(10, stdscr.getmaxyx()[1] - 2))
    menu_height = len(rows) + 5

    height, width = stdscr.getmaxyx()
    if height < 6 or width < 20:
        return selected
    menu_height = min(menu_height, height)
    menu_y = max(0, (height - menu_height) // 2)
    menu_x = max(0, (width - menu_width) // 2)

    menu_win = curses.newwin(menu_height, menu_width, menu_y, menu_x)
    menu_win.keypad(True)
    menu_win.box()

    rows_top = 4
    cursor = 0  # index into item_rows

    def all_selected():
        return toggle_keys and toggle_keys.issubset(selected)

    def toggle_current():
        nonlocal selected
        _, section_index, item = rows[item_rows[cursor]]
        key_tuple = (section_index, item)
        if section_index in radio_sections:
            selected = {key for key in selected if key[0] != section_index}
            selected.add(key_tuple)
        elif key_tuple in selected:
            selected.discard(key_tuple)
        else:
            selected.add(key_tuple)

    def apply_change():
        """Notify the live-update callback after a selection change."""
        if on_change:
            on_change(set(selected))
            menu_win.touchwin()
            menu_win.noutrefresh()
            curses.doupdate()

    while True:
        menu_win.erase()
        menu_win.box()
        menu_win.addstr(1, 2, modal_title, curses.color_pair(PAIR_HEADER) | curses.A_BOLD)
        menu_win.addstr(2, 2, hint[: menu_width - 4], curses.color_pair(PAIR_INFO))

        visible_rows = max(1, menu_height - rows_top - 1)
        selected_row = item_rows[cursor] if item_rows else 0
        top = max(0, min(selected_row - visible_rows // 2, len(rows) - visible_rows))
        for i, row in enumerate(rows[top : top + visible_rows], start=top):
            y = rows_top + i - top
            if y >= menu_height - 1:
                break
            text = label_for(row).ljust(menu_width - 4)[: menu_width - 4]
            if row[0] == "header":
                attr = curses.color_pair(PAIR_HEADER) | curses.A_BOLD
            elif row[0] == "placeholder":
                attr = curses.color_pair(PAIR_NORMAL) | curses.A_DIM
            elif row[0] == "item" and item_rows and item_rows[cursor] == i:
                attr = curses.color_pair(PAIR_SELECTED)
            else:
                attr = curses.color_pair(PAIR_NORMAL)
            menu_win.addstr(y, 2, text, attr)

        menu_win.refresh()
        key = menu_win.getch()

        if key == curses.KEY_UP and item_rows:
            cursor = (cursor - 1) % len(item_rows)
        elif key == curses.KEY_DOWN and item_rows:
            cursor = (cursor + 1) % len(item_rows)
        elif key == curses.KEY_MOUSE and item_rows:
            event = mouse_event()
            direction = wheel_direction(event)
            if direction:
                cursor = (cursor + direction) % len(item_rows)
            elif event is not None and is_left_click(event[2]):
                coords = window_coords(menu_win, event[0], event[1])
                if coords is not None:
                    wy, wx = coords
                    row_index = wy - rows_top + top
                    if (
                        0 < wx < menu_width - 1
                        and 0 <= row_index < len(rows)
                        and rows[row_index][0] == "item"
                    ):
                        cursor = item_rows.index(row_index)
                        toggle_current()
                        apply_change()
        elif key in (ord("\n"), curses.KEY_ENTER) and item_rows:
            toggle_current()
            apply_change()
        elif key in (ord("a"), ord("A")):
            if all_selected():
                selected -= toggle_keys
            else:
                selected |= toggle_keys
            apply_change()
        elif key == KEY_ESC:
            menu_win.clear()
            del menu_win
            return selected
