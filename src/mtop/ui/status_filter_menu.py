import curses


def show_filter_menu(stdscr, sections, selected, radio_sections=None):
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

    Controls:
        ↑/↓    Move between items
        Enter  Toggle the highlighted item (single-select in radio sections)
        a      Toggle all on / all off (checkbox sections only)
        Esc    Close the menu (keeps the current selection)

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

    hint = "Enter: toggle  a: all  Esc: close"
    content_widths = [len(label_for(r)) for r in rows] + [len(hint), len("Filter")]
    menu_width = min(max(max(content_widths) + 4, 32), max(10, stdscr.getmaxyx()[1] - 2))
    menu_height = len(rows) + 5

    height, width = stdscr.getmaxyx()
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

    while True:
        menu_win.addstr(1, 2, "Filter", curses.color_pair(3) | curses.A_BOLD)
        menu_win.addstr(2, 2, hint[: menu_width - 4], curses.color_pair(6))

        for i, row in enumerate(rows):
            y = rows_top + i
            if y >= menu_height - 1:
                break
            text = label_for(row).ljust(menu_width - 4)[: menu_width - 4]
            if row[0] == "header":
                attr = curses.color_pair(3) | curses.A_BOLD
            elif row[0] == "placeholder":
                attr = curses.color_pair(2) | curses.A_DIM
            elif row[0] == "item" and item_rows and item_rows[cursor] == i:
                attr = curses.color_pair(1)
            else:
                attr = curses.color_pair(2)
            menu_win.addstr(y, 2, text, attr)

        menu_win.refresh()
        key = menu_win.getch()

        if key == curses.KEY_UP and item_rows:
            cursor = (cursor - 1) % len(item_rows)
        elif key == curses.KEY_DOWN and item_rows:
            cursor = (cursor + 1) % len(item_rows)
        elif key in (ord("\n"), curses.KEY_ENTER) and item_rows:
            _, section_index, item = rows[item_rows[cursor]]
            key_tuple = (section_index, item)
            if section_index in radio_sections:
                # Single-select: replace whatever was chosen in this section.
                selected = {k for k in selected if k[0] != section_index}
                selected.add(key_tuple)
            elif key_tuple in selected:
                selected.discard(key_tuple)
            else:
                selected.add(key_tuple)
        elif key in (ord("a"), ord("A")):
            if all_selected():
                selected -= toggle_keys
            else:
                selected |= toggle_keys
        elif key == 27:  # ESC
            menu_win.clear()
            del menu_win
            return selected
