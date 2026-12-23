"""Draw the terminal application from workflow state and viewport positions."""

import curses
import os
from pathlib import Path
import textwrap
import unicodedata

from a4_d05_transfer import APP_NAME
from a4_d05_transfer.workflow import (
    BANK_COLUMNS, BANK_ROWS, BROWSER, COMMIT, DESTINATION, DESTINATION_TABS, FILTER,
    LIVE, PATCH_TAG, POCKET, POOL_CAPACITY, PREVIEW_ROUTES, PROJECTS, READ_A4, SEARCH, SELECTION, SOUNDS,
    SYX, VIEWS, Patch, RomGroup, StoredSound, CLEAR_FILTER_TAGS, A4, D05,
)

# xterm-256 foreground, panel background, and basic-terminal foreground.
PALETTE = {
    "roland_border": (117, 0, curses.COLOR_BLUE),
    "roland_blue": (195, 0, curses.COLOR_CYAN),
    "roland_ice": (195, 0, curses.COLOR_CYAN),
    "roland_text": (252, 0, curses.COLOR_WHITE),
    "roland_muted": (249, 0, curses.COLOR_WHITE),
    "roland_reverb": (183, 0, curses.COLOR_MAGENTA),
    "header_elektron": (196, 0, curses.COLOR_RED),
    "elektron_border": (95, 0, curses.COLOR_RED),
    "elektron_focus_border": (196, 0, curses.COLOR_RED),
    "elektron_red": (196, 0, curses.COLOR_RED),
    "elektron_white": (254, 0, curses.COLOR_WHITE),
    "elektron_muted": (250, 0, curses.COLOR_WHITE),
    "pocket_lcd": (149, 0, curses.COLOR_GREEN),
}

COMPACT_HEADER_HEIGHT = 6
# Four pixel rows per letter, rendered in two terminal lines using half blocks.
BLOCK_LETTERS = {
    "A": ("010", "101", "111", "101"), "D": ("110", "101", "101", "110"),
    "F": ("111", "100", "110", "100"), "G": ("011", "100", "101", "011"),
    "L": ("100", "100", "100", "111"), "N": ("101", "111", "111", "101"),
    "O": ("111", "101", "101", "111"), "R": ("110", "101", "110", "101"),
    "U": ("101", "101", "101", "111"), "0": ("111", "101", "101", "111"),
    "5": ("111", "100", "111", "011"), "-": ("000", "000", "111", "000"),
    " ": ("00", "00", "00", "00"),
}


def block_wordmark(text):
    return [" ".join("".join(" ▀▄█"[int(top) + 2 * int(bottom)]
                             for top, bottom in zip(*BLOCK_LETTERS[ch][row:row + 2]))
                     for ch in text) for row in (0, 2)]


class Renderer:
    def __init__(self, screen, state, header_logos, plain_header_logos):
        self.screen = screen
        self.state = state
        self.colors = {}
        self.color_logos = False
        self.header_logos = header_logos
        self.plain_header_logos = plain_header_logos
        self.logo_palette = {
            f"logo_{foreground}_{background}": (foreground, 0)
            for rows in header_logos.values() for row in rows
            for foreground, background, _ in row if foreground is not None
        }
        self.logo_widths = {
            name: max(sum(len(segment) for _, _, segment in row) for row in rows)
            for name, rows in header_logos.items()
        }
        self.header_logo_height = max(map(len, header_logos.values())) + 2
        self.full_header_width = sum(self.logo_widths.values()) + 8
        self.stacked_header_height = sum(map(len, header_logos.values())) + 3
        self.stacked_header_width = max(self.logo_widths.values()) + 4
        self.browser_display_key = None

    def initialize_colors(self):
        if (not os.environ.get("NO_COLOR") and curses.has_colors()
                and curses.COLORS >= 8 and curses.COLOR_PAIRS > len(PALETTE)):
            background = curses.COLOR_BLACK
            for index, (name, (foreground, panel, fallback)) in enumerate(PALETTE.items(), 1):
                curses.init_pair(index, foreground if curses.COLORS >= 256 else fallback,
                                 panel if curses.COLORS >= 256 else background)
                self.colors[name] = curses.color_pair(index)
            self.screen.bkgd(" ", self.color("roland_text"))
            if curses.COLORS >= 256 and curses.COLOR_PAIRS > len(PALETTE) + len(self.logo_palette):
                for index, (name, (foreground, panel)) in enumerate(self.logo_palette.items(), len(PALETTE) + 1):
                    curses.init_pair(index, foreground, panel)
                    self.colors[name] = curses.color_pair(index)
                self.color_logos = True

    def visible_rows(self, pane, count, cursor, height):
        self.state.page_sizes[pane] = height
        offset = min(cursor, max(0, count - height),
                     max(self.state.offsets.get(pane, 0), cursor - height + 1))
        self.state.offsets[pane] = offset
        return range(offset, min(offset + height, count))

    def color(self, name):
        return self.colors.get(name, 0)

    def put(self, y, x, text, width=None, attr=0):
        height, columns = self.screen.getmaxyx()
        if not (0 <= y < height and 0 <= x < columns - 1):
            return
        available = columns - x - 1
        count = available if width is None else min(available, width)
        if count > 0:
            end = 0
            for char in text:
                if not char.isprintable():
                    cells = 1
                elif unicodedata.combining(char):
                    cells = 0
                else:
                    cells = 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
                if count < cells:
                    break
                count -= cells
                end += 1
            clipped = "".join(char if char.isprintable() else "?" for char in text[:end])
            self.screen.addstr(y, x, clipped, attr)

    def box(self, y, x, height, width, title, tint, active=False, border_tint=None):
        color = self.color(tint)
        border = "roland_border" if tint.startswith("roland_") else "elektron_border"
        rule = self.color(border_tint or (tint if active else border))
        self.put(y, x, "┌" + "─" * (width - 2) + "┐", attr=rule)
        for row in range(y + 1, y + height - 1):
            self.put(row, x, "│" + " " * (width - 2) + "│", attr=rule)
        self.put(y + height - 1, x, "└" + "─" * (width - 2) + "┘", attr=rule)
        style = color | curses.A_BOLD
        if active:
            style |= curses.A_REVERSE
        self.put(y, x + 2, f" {title} ", width - 4, style)

    def draw_header(self, width, height):
        blue, red = self.color("roland_blue"), self.color("header_elektron")
        self.box(0, 0, height, width, f" {APP_NAME} ", "roland_blue")
        if height == self.header_logo_height:
            left, right = self.logo_widths["roland"], self.logo_widths["analog4"]
            padding = (width - left - right) // 4
            self.draw_logo("roland", 1, padding, left)
            self.draw_logo("analog4", 1, width - right - padding, right)
            arrow_x, label_y = (left + width - right) // 2, 3
            self.put(label_y, arrow_x, "→", attr=self.color("roland_muted"))
        elif height == self.stacked_header_height:
            top = 1
            for name in ("roland", "analog4"):
                logo_width = self.logo_widths[name]
                self.draw_logo(name, top, (width - logo_width) // 2, logo_width)
                top += len(self.header_logos[name]) + 1
        else:
            for top, label, tint in ((1, "ROLAND D-05", blue), (3, "ANALOG FOUR", red)):
                for offset, line in enumerate(block_wordmark(label)):
                    style = self.color("elektron_white") if tint == red and not offset else tint
                    self.put(top + offset, (width - len(line)) // 2, line, attr=style)

    def draw_logo(self, name, top, x, width):
        if not self.color_logos:
            for y, row in enumerate(self.plain_header_logos[name], top):
                self.put(y, x, row, width)
            return
        for y, row in enumerate(self.header_logos[name], top):
            column = x
            for foreground, background, segment in row:
                size = min(len(segment), x + width - column)
                if size <= 0:
                    break
                if foreground is not None:
                    self.put(y, column, segment, size, self.color(f"logo_{foreground}_{background}"))
                column += size

    def draw(self):
        self.screen.erase()
        height, columns = self.screen.getmaxyx()
        if height < 60 or columns < 200:
            self.put(0, 0, "Resize to at least 200 columns × 60 rows. Press Q to quit.")
            self.screen.refresh()
            return
        width = columns - 1
        left = min(28, max(21, width // 5 + 2))
        if width >= self.full_header_width:
            longest_view = max(VIEWS, key=len)
            title_width = len(" · ".join((longest_view, *self.state.browser_counts))) + len(" [L]") + 6
            left = max(left, min(title_width, width // 3))
        right = width - left - 1
        available_header = height - (27 - COMPACT_HEADER_HEIGHT)
        header_height = COMPACT_HEADER_HEIGHT
        if width >= self.full_header_width and available_header >= self.header_logo_height:
            header_height = self.header_logo_height
        elif width >= self.stacked_header_width and available_header >= self.stacked_header_height:
            header_height = self.stacked_header_height
        compact_grid = height < header_height + 22
        grid_top = header_height + 3
        grid_height = BANK_ROWS + (2 if compact_grid else 3)
        lower = grid_top + grid_height
        lower_height = height - lower - 2
        gx = left + 1
        pocket_width = min(28, max(16, right // 5))
        destination_x = gx + pocket_width + 1

        blue = self.color("roland_blue")
        red = self.color("header_elektron")
        self.draw_header(width, header_height)
        self.draw_browser(header_height, height - header_height - 2, left)
        self.draw_filters(header_height, gx, right)
        self.draw_bank(grid_top, gx, grid_height, right)
        self.draw_pocket(lower, gx, lower_height, pocket_width)
        self.draw_destination(lower, destination_x, lower_height, width - destination_x)

        shortcuts = f"? Help  ] Play  R Route · {self.state.preview_route}"
        if self.state.midi_pending:
            self.draw_status(height - 2, width, "↑↓ Port · Enter Play · Esc Cancel", blue)
        elif self.state.a4_audition_status:
            self.draw_status(height - 2, width, self.state.a4_audition_status, blue)
        elif self.state.pane == SEARCH:
            self.put(height - 2, 0, "Tab / Shift+Tab Move focus  Esc Return to browser", attr=blue)
        else:
            self.put(height - 2, 0, shortcuts, attr=blue)
        notes = {
            BROWSER: "Enter expands ROM groups or opens D-05 SOUND · PgUp/PgDn Page",
            SEARCH: "Type a patch name · ←→ edit · Home/End move · Enter applies · Esc leaves",
            FILTER: "Enter Choose tags · Home clears",
            PATCH_TAG: "Enter Edit tags",
            SOUNDS: "Shift+arrows highlights · Space adds the range · ] Play",
            POCKET: ("Space marks · B Export checked Sounds as .syx" if self.state.mode == SYX
                     else "Space marks · B Stage checked Pocket Sounds"),
            DESTINATION: "←→ Choose destination · Enter Confirm",
            PROJECTS: "↑↓ Select an .afprj or NEW FILE · Enter Open",
            READ_A4: "Enter READ A4 · Choose an A4 saved project slot",
            SELECTION: "Space toggles marks · B Return staged Sounds or stage Pocket",
            COMMIT: ("Enter SAVE SOUND · Export the highlighted D-05 patch" if self.state.mode == SYX else
                     f"Enter {'COMMIT' if self.state.mode == LIVE else 'SAVE'} preview · Esc cancels the preview"),
        }
        note = self.state.notice or notes[self.state.pane]
        if self.state.pane == SELECTION and self.state.can_undo_pocket_move and not self.state.notice:
            note = "B Returns selected staged Sounds · U Undoes latest Pocket move"
        if self.state.pane == SELECTION and not self.state.notice:
            slot = self.state.pool_cursor + 1
            source = self.state.source_name(self.state.pool_entry(slot))
            if not source and self.state.mode == LIVE and self.state.live_state:
                record = self.state.working_sounds.get(slot, self.state.live_state.records[slot - 1])
                source = self.state.sound_origins.get(record, "")
            if source:
                note = f"{source} · {note}"
        if compact_grid and not self.state.notice and self.state.pane in (BROWSER, SOUNDS, FILTER):
            note = self.patch_detail()
            if self.state.pane == SOUNDS:
                note = "Shift+arrows Range · Space applies · " + note
        if not self.state.notice and self.state.pane in (BROWSER, FILTER, PATCH_TAG, SOUNDS):
            review_note = self.review_status_line()
            if review_note:
                prompt = {PATCH_TAG: "Enter Edit tags · ", FILTER: "Enter Choose tags · "}
                note = prompt.get(self.state.pane, "") + review_note
                if compact_grid and self.state.current is not None:
                    note = f"{self.patch_detail()} | {note}"
        if self.state.midi_pending:
            pending = self.state.midi_pending
            port = pending.ports[pending.matches[self.state.midi_cursor]]
            self.draw_status(height - 1, width, f"MIDI {self.state.midi_cursor + 1}/{len(pending.matches)} · {port}", red)
        elif self.state.notice or (self.state.mode not in (LIVE, SYX) and self.state.plan_error):
            self.draw_status(height - 1, width, self.state.notice or self.state.plan_error, red)
        else:
            self.put(height - 1, 0, note, attr=red)
        if self.state.editing_patch is not None or self.state.pending_tag_filter is not None:
            self.draw_tag_editor(height, columns)
        elif self.state.exit_cursor is not None:
            self.draw_tag_exit(height, columns)
        elif self.state.preview_route_cursor is not None:
            self.draw_preview_routes(height, columns)
        elif self.state.modal:
            self.draw_modal(height, columns)
        self.screen.refresh()

    def draw_status(self, row, width, message, color):
        message = textwrap.shorten(message, width=width, placeholder="…")
        self.put(row, width - len(message), message, attr=color)

    def draw_preview_routes(self, height, columns):
        width, rows = 49, len(PREVIEW_ROUTES) + 4
        y, x = (height - rows) // 2, (columns - width) // 2
        self.box(y, x, rows, width, "ROUTE [R]", "roland_ice", True)
        for i, route in enumerate(PREVIEW_ROUTES):
            style = self.color("roland_text")
            if i == self.state.preview_route_cursor:
                style |= curses.A_REVERSE
            marker = "*" if route == self.state.preview_route else " "
            self.put(y + i + 1, x + 2, f"{marker} {route}".ljust(width - 4), width - 4, style)
        self.put(y + rows - 2, x + 2, "↑↓ Choose · Enter Select · Esc Cancel",
                 width - 4, self.color("roland_blue"))

    def row_style(self, index, cursor, active, normal, muted, count):
        if index == cursor:
            return normal | (curses.A_REVERSE if active else curses.A_BOLD)
        return muted | curses.A_DIM if count > 8 else muted

    def browser_display(self, width):
        if self.state.view != "ALL PATCHES":
            return self.state.browser_rows, self.state.browser_positions
        if (self.browser_display_key is None or self.browser_display_key[0] is not self.state.browser_rows
                or self.browser_display_key[1] != width):
            rows, positions = [], []
            for label, item in self.state.browser_rows:
                if item is None:
                    heading = textwrap.wrap(f"─ {label}", width=width - 4, subsequent_indent="  ")
                    rows.extend((line, None) for line in heading)
                else:
                    positions.append(len(rows))
                    rows.append((label, item))
            self.browser_display_key = self.state.browser_rows, width
            self.wrapped_browser_rows, self.wrapped_browser_positions = rows, positions
        return self.wrapped_browser_rows, self.wrapped_browser_positions

    def draw_browser(self, top, height, width):
        active = self.state.pane == BROWSER
        counts = self.state.browser_counts
        title = " · ".join((self.state.view, *counts)) + " [L]"
        if len(title) + 6 > width:
            title = f"{self.state.view} [L]"
        else:
            counts = ()
        self.box(top, 0, height, width, title, "roland_blue", active)
        blue, dim = self.color("roland_blue"), self.color("roland_muted")
        for y, count in enumerate(counts, top + 1):
            self.put(y, 2, count, width - 4, blue)
        first_row = top + len(counts) + 2
        self.put(first_row - 1, 2, "Enter Select", width - 4, blue)
        if not self.state.browser_rows and self.state.all_patches:
            self.put(first_row, 2, "No matching patches", width - 4, dim)
        elif not self.state.browser_rows:
            self.put(first_row, 2, "Add .syx files", width - 4, dim)
            self.put(first_row + 1, 2, f"to {self.state.d05_in.name},", width - 4, dim)
            self.put(first_row + 2, 2, "then press F5.", width - 4, dim)
        else:
            display, positions = self.browser_display(width)
            current_row = positions[self.state.browser_cursor]
            available = top + height - 1 - first_row - bool(self.state.input_errors)
            rows = self.visible_rows(BROWSER, len(display), current_row, available)
            # When first entering a group, show its heading above the selection.
            if rows.start == current_row:
                start = current_row
                while (start > 0 and current_row - start < available - 1
                       and display[start - 1][1] is None):
                    start -= 1
                if start == current_row and start and isinstance(display[start - 1][1], RomGroup):
                    start -= 1
                rows = range(start, min(start + available, len(display)))
            for y, i in enumerate(rows, first_row):
                label, item = display[i]
                attr = self.row_style(i, current_row, active, blue, dim, len(positions))
                if self.state.view == "ALL PATCHES" and item is None:
                    attr = blue | curses.A_BOLD
                if isinstance(item, Path) and self.state.view != "ALL PATCHES":
                    label = ("› " if i == current_row else "  ") + label
                attr_width = width - 4
                self.put(y, 2, label.ljust(attr_width) if i == current_row else label, attr_width, attr)
        if self.state.input_errors:
            self.put(top + height - 2, 2, f"[I] {len(self.state.input_errors)} skipped", width - 4, dim)

    def draw_pocket(self, y, x, height, width):
        active = self.state.pane == POCKET
        self.box(y, x, height, width, "POCKET [K]", "pocket_lcd", active, border_tint="pocket_lcd")
        lcd = self.color("pocket_lcd")
        count = f"{len(self.state.pocket_marked)}/{len(self.state.pocket)} marked"
        self.put(y + 1, x + 2, count, width - 4, lcd)
        highlighted = self.state.highlighted(POCKET)
        rows = self.visible_rows(POCKET, len(self.state.pocket), self.state.pocket_cursor, height - 3)
        for row, i in enumerate(rows, y + 2):
            patch = self.state.pocket[i]
            name = f"[{'x' if i in self.state.pocket_marked else ' '}] {patch.name}"
            style = lcd | (curses.A_REVERSE if i in highlighted else 0)
            if active and i == self.state.pocket_cursor:
                style |= curses.A_REVERSE | curses.A_BOLD
            self.put(row, x + 2, name.ljust(width - 4), width - 4, style)

    def draw_filters(self, y, x, width):
        search_width = max(15, width // 3)
        sound_width = max(16, width // 3)
        self.box(y, x, 3, search_width, "SEARCH [/]", "roland_blue", self.state.pane == SEARCH)
        query = self.state.query
        if self.state.pane == SEARCH:
            query = query[:self.state.query_cursor] + "▌" + query[self.state.query_cursor:]
            query = query[max(0, self.state.query_cursor - search_width + 5):]
        query = query or ("Patch or ROM name" if self.state.view == "ALL PATCHES" else "Patch name")
        self.put(y + 1, x + 2, query, search_width - 4,
                 self.color("roland_blue") | (curses.A_REVERSE if self.state.pane == SEARCH else 0))
        x += search_width + 1
        filter_width = width - search_width - sound_width - 2
        self.box(y, x, 3, filter_width, "FILTER [F]", "roland_blue", self.state.pane == FILTER)
        self.box(y, x + filter_width + 1, 3, sound_width, "PATCH TAG [T]", "roland_ice", self.state.pane == PATCH_TAG)
        current = self.state.current
        fields = (
            (x + 2, filter_width, self.state.tag_filter, "All", "roland_blue"),
            (x + filter_width + 3, sound_width,
             self.state.review.tags(current) if current is not None else (), "No tags", "roland_ice"),
        )
        for column, field_width, tags, empty, color in fields:
            label = self.tag_summary(tags) or empty
            available = field_width - 4
            if len(label) > available:
                label = label[:available - 1] + "…"
            self.put(y + 1, column, label, available, self.color(color))

    def draw_bank(self, y, x, height, width):
        blue, green, purple, text = (self.color(name) for name in
                                     ("roland_blue", "pocket_lcd", "roland_reverb", "roland_text"))
        matching = set(self.state.matching_slots)
        highlighted = self.state.highlighted(SOUNDS)
        self.box(y, x, height, width, "D-05 SOUND [S]", "roland_blue", self.state.pane == SOUNDS)
        available = width - 3
        columns = BANK_COLUMNS
        if self.state.view == "ALL PATCHES":
            columns = max(1, (len(self.state.rows) + BANK_ROWS - 1) // BANK_ROWS)
        selected = set(self.state.pocket)
        for index, patch in enumerate(self.state.rows):
            if index not in matching:
                continue
            column, row = divmod(index, BANK_ROWS)
            start = column * available // columns
            end = (column + 1) * available // columns
            cell_width = end - start - 1
            mark = "+" if patch in selected else "*" if patch.reverb else " "
            style = green | curses.A_BOLD if patch in selected else purple if patch.reverb else text
            if index in highlighted or (index == self.state.patch and self.state.pane == SOUNDS):
                style = green | curses.A_REVERSE
                if index == self.state.patch:
                    style |= curses.A_BOLD
            room = cell_width - 3
            label = patch.name if len(patch.name) <= room else patch.name[:room - 1] + "…"
            self.put(y + 1 + row, x + 2 + start,
                     f"{patch.ordinal:02}{mark}{label}".ljust(cell_width), cell_width, style)
        if height > BANK_ROWS + 2:
            patch = self.state.current
            self.put(y + height - 2, x + 2, self.patch_detail(), width - 4,
                     purple if patch and patch.reverb else blue)

    def patch_detail(self):
        patch = self.state.current
        if patch is None:
            detail = "No matching patches" if self.state.all_patches else "No D-05 patches loaded"
        else:
            source = self.state.catalogue_bank_names.get(patch.source, patch.source.name)
            detail = f"{patch.ordinal:02} {patch.name} · {source}"
            if patch.reverb:
                detail = f"RV{patch.reverb} · {detail}"
        return detail

    def sound_list(self):
        planned = {row["pool_slot"]: row for row in self.state.planned_rows}
        return [(slot, planned.get(slot), self.state.pool_entry(slot)) for slot in range(1, POOL_CAPACITY + 1)]

    def draw_destination(self, y, x, height, width):
        red, dim, white = (self.color(name) for name in ("elektron_red", "elektron_muted", "elektron_white"))
        live = self.state.mode == LIVE
        self.box(y, x, height, width, "DESTINATION [D]", "elektron_red",
                 self.state.pane == DESTINATION, border_tint="elektron_red")
        rule = "─" * (width - 2)
        self.put(y + 1, x + 1, rule, attr=red)
        mode_title_style = red | curses.A_BOLD
        if self.state.pane == DESTINATION:
            mode_title_style |= curses.A_REVERSE
        self.put(y + 1, x + 2, " MODE [M] ", attr=mode_title_style)
        mode_row = y + 2
        current_tab = self.state.mode if self.state.mode in (LIVE, SYX) else ".AFPRJ FILE"
        column = x + (width - len("  ".join(DESTINATION_TABS))) // 2
        for label in DESTINATION_TABS:
            style = dim
            if label == current_tab:
                style = (white if self.state.pane == DESTINATION else red) | curses.A_REVERSE | curses.A_BOLD
                if self.state.pane == DESTINATION:
                    style |= curses.A_UNDERLINE
            self.put(mode_row, column, label, attr=style)
            column += len(label) + 2
        self.put(mode_row + 1, x, f"├{rule}┤", width, red)
        action_row = mode_row + 2
        action = "COMMIT" if live else "SAVE SOUND" if self.state.mode == SYX else "SAVE"
        action = f"[{action}]" if self.state.pane == COMMIT else f" {action} "
        action_x = x + width - len(action) - 2
        if live:
            read_label = "READ A4"
            style = white | curses.A_REVERSE if self.state.pane == READ_A4 else red
            self.put(action_row, x + 2, read_label, attr=style)
            action_x = x + 2 + len(read_label) + 2
        self.put(action_row, action_x, action,
                 attr=(white if self.state.pane == COMMIT else red) | curses.A_REVERSE | curses.A_BOLD)
        top = action_row + 1
        rows = y + height - top - 2
        sound_x = x + 2
        if self.state.mode == SYX:
            if self.state.current is not None:
                self.put(top, sound_x, self.state.current.name, width - 4, white)
                if height > 5:
                    self.put(top + 1, sound_x, self.state.source_name(self.state.current), width - 4, dim)
            else:
                self.put(top, sound_x, "Highlight a D-05 Sound.", width - 4, dim)
            return
        if live:
            state = self.state.live_state
            title = f"SOUND POOL · {state.label}" if state is not None else "SOUND POOL"
            labels = [self.live_sound_label(slot) for slot in range(1, POOL_CAPACITY + 1)] if state else []
            empty = "Use READ A4 to view a saved Pool."
        else:
            projects = ["NEW FILE", *(str(path.relative_to(self.state.a4_in)) for path in self.state.projects)]
            if self.state.file_loaded:
                loaded = self.state.projects.index(self.state.project) + 1 if self.state.project is not None else 0
                projects[loaded] = "› " + projects[loaded]
            project_width = min(32, max(12, (width - 5) // 3))
            self.draw_list(PROJECTS, top, sound_x, rows, project_width, "PROJECTS",
                           projects, self.state.project_cursor, "")
            sound_x += project_width + 1
            for line in range(top, y + height - 1):
                self.put(line, sound_x - 1, "│", attr=self.color("elektron_border"))
            sound_width = x + width - 2 - sound_x
            labels = [self.sound_label(slot, row, entry, sound_width) for slot, row, entry in self.sound_list()]
            title, empty = "SOUND POOL", ""
        self.draw_list(SELECTION, top, sound_x, rows, x + width - 2 - sound_x, title,
                       labels, self.state.pool_cursor, empty)

    def live_sound_label(self, slot):
        state = self.state.live_state
        occupied = slot - 1 in state.occupied or slot in self.state.working_sounds
        protected = slot - 1 in state.protected
        status = "Protected" if protected else "Occupied" if occupied else "Free"
        if protected and occupied:
            status = "Occupied/Protected"
        entry = self.state.edits.get(slot)
        target = "→" if slot == self.state.pool_destination else " "
        if entry is not None:
            source = self.state.source_name(entry)
            status = f"Staged {entry.name}" + (f" · {source}" if source else "")
            if occupied or protected:
                status += " · Blocked"
                target = "!"
        elif occupied:
            record = self.state.working_sounds.get(slot, state.records[slot - 1])
            name = record[12:28].split(b"\0", 1)[0].decode("ascii", "replace")
            source = self.state.sound_origins.get(record)
            status += f" {name}" if name else ""
            if source:
                status += f" · {source}"
        checked = "[x]" if slot in self.state.marked else "[ ]"
        return f"{checked}{slot:03}{target} {status}"

    @staticmethod
    def sound_columns(width):
        # Eight columns of slot/checkbox, two single-column gaps, and six for reverb.
        available = width - 16
        name_width = min(16, available // 2)
        return name_width, min(48, available - name_width)

    def sound_label(self, slot, row, entry, width):
        checked = "[x]" if slot in self.state.marked else "[ ]"
        marker = "!" if slot in self.state.protected[self.state.mode] else " "
        if isinstance(entry, Patch):
            marker = "+"
            name = row["exported_name"] if row else entry.name
            dependency = row["custom_reverb"] if row else None
            reverb = f"RV{dependency['type']}" if dependency else "—"
            source = self.state.source_name(entry)
        else:
            name = entry.name if entry is not None else "—"
            if isinstance(entry, StoredSound) and slot in self.state.edits:
                marker = "+"
            source, reverb = self.state.source_name(entry), ""
        if slot == self.state.pool_destination and marker == " ":
            marker = "→"
        prefix = f"{checked}{slot:03}{marker} "
        if width >= 25:
            name_width, source_width = self.sound_columns(width)
            if len(source) > source_width:
                source = source[:source_width - 1] + "…"
            return f"{prefix}{name[:name_width]:<{name_width}} {source:<{source_width}} {reverb}"
        tail = f" {reverb}" if reverb.startswith("RV") and width >= 15 else ""
        available = max(0, width - len(prefix) - len(tail))
        if source and available >= 5:
            name_width = available // 2
            return f"{prefix}{name[:name_width]:<{name_width}} {source[:available - name_width - 1]}{tail}"
        return prefix + name[:available] + tail

    def draw_list(self, pane, y, x, height, width, title, labels, cursor, empty):
        red, dim, white = (self.color(name) for name in ("elektron_red", "elektron_muted", "elektron_white"))
        active = self.state.pane == pane
        style = (red | curses.A_REVERSE if active else dim) | curses.A_BOLD
        self.put(y, x, title, width, style)
        if not labels:
            self.put(y + 1, x, empty, width, dim)
        highlighted = self.state.highlighted(SELECTION) if pane == SELECTION else ()
        for row, i in enumerate(self.visible_rows(pane, len(labels), cursor, height), y + 1):
            style = self.row_style(i, cursor, active, white, dim, len(labels))
            if pane == SELECTION and (i + 1 in highlighted or (active and i == cursor)):
                style = red | curses.A_REVERSE
                if active and i == cursor:
                    style |= curses.A_BOLD
            self.put(row, x, labels[i].ljust(width), width, style)

    def draw_modal(self, height, columns):
        title, lines, pending = self.state.modal
        width = min(104, columns - 4)
        wrapped = [part for line in lines for part in (textwrap.wrap(line, width - 4) or [""])]
        visible = min(height - 8, len(wrapped))
        self.state.modal_offset = min(self.state.modal_offset, len(wrapped) - visible)
        y, x = (height - visible - 4) // 2, (columns - width) // 2
        self.box(y, x, visible + 4, width, title, "elektron_red", True)
        for i in range(self.state.modal_offset, self.state.modal_offset + visible):
            style = self.color("elektron_white")
            self.put(y + 1 + i - self.state.modal_offset, x + 2, wrapped[i], width - 4, style)
        scroll = ""
        if visible < len(wrapped):
            scroll = f" · ↑↓ / PgUp/PgDn · {self.state.modal_offset + 1}–{self.state.modal_offset + visible}/{len(wrapped)}"
        if self.state.read_slot_edit is not None:
            controls = "Enter Read · Esc Cancel"
        elif self.state.live_pool_preview is not None:
            controls = "Enter COMMIT · Esc Cancel" if self.state.live_pool_preview.slot is not None else "Esc Close"
        else:
            controls = "Enter Export · Esc Cancel" if pending else "Enter / Esc Close"
        self.put(y + visible + 2, x + 2, controls + scroll, width - 4, self.color("elektron_muted"))

    def tag_summary(self, tags):
        common, specific = (
            ", ".join(sorted(name for category, name in tags if category == group))
            for group in (A4, D05)
        )
        return " · ".join(filter(None, (common, f"D-05 {specific}" if specific else "")))

    def review_status_line(self):
        if self.state.review.saved_error or self.state.review.index_error:
            return self.state.review.saved_error or self.state.review.index_error
        current = self.state.current
        if current is None:
            return "No matching sound"
        status = self.state.review.status(current)
        tags = self.tag_summary(self.state.review.tags(current))
        return f"{status} · {tags}" if tags else status

    def draw_tag_editor(self, height, columns):
        patch = self.state.editing_patch
        filtering = self.state.pending_tag_filter is not None
        chosen = self.state.pending_tag_filter if filtering else self.state.review.tags(patch)
        title = "FILTER" if filtering else f"PATCH TAG · {patch.name}"
        controls = ("Space Toggle / Clear · Enter Apply · Esc Cancel" if filtering else
                    "Space Toggle · S Save Patch · Esc Close")
        rows = self.state.tag_editor_rows(filtering)
        positions = [i for i, (_, tag) in enumerate(rows) if tag is not None]
        selected = positions[self.state.tag_cursor]
        width = min(68, columns - 4)
        visible = min(len(rows), height - 11)
        self.state.tag_offset = min(selected, len(rows) - visible,
                              max(self.state.tag_offset, selected - visible + 1))
        y, x = (height - visible - 6) // 2, (columns - width) // 2
        self.box(y, x, visible + 6, width, title, "roland_ice", True)
        blue, text = self.color("roland_blue"), self.color("roland_text")
        for out, i in enumerate(range(self.state.tag_offset, self.state.tag_offset + visible), y + 2):
            label, tag = rows[i]
            attr = blue | curses.A_BOLD if tag is None else text
            if tag is not None and tag is not CLEAR_FILTER_TAGS:
                label = f"[{'x' if tag in chosen else ' '}] {label}"
            if i == selected:
                attr |= curses.A_REVERSE
            self.put(out, x + 2, label.ljust(width - 4), width - 4, attr)
        self.put(y + visible + 2, x + 2, controls, width - 4, blue)
        self.put(y + visible + 3, x + 2, self.state.notice, width - 4, text)

    def draw_tag_exit(self, height, columns):
        width = min(52, columns - 4)
        y, x = (height - 7) // 2, (columns - width) // 2
        self.box(y, x, 7, width, "Unsaved tag drafts", "roland_ice", True)
        for i, label in enumerate(("Save All", "Discard Changes", "Cancel")):
            attr = self.color("roland_text") | (curses.A_REVERSE if i == self.state.exit_cursor else 0)
            self.put(y + 1 + i, x + 2, label.ljust(width - 4), width - 4, attr)
        self.put(y + 5, x + 2, "↑↓ Choose · Enter Confirm · Esc Cancel", width - 4, self.color("roland_blue"))
