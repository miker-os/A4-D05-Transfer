#!/usr/bin/env python3
"""Own converter workflow state and perform user-initiated operations."""

from bisect import bisect_left
from hashlib import sha256
from collections import defaultdict
import curses
import csv
from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep

from a4_d05_transfer.keyboard import (
    CSI_ARROWS, ENTER, SHIFTED_ARROWS, SHIFT_DOWN, SHIFT_LEFT, SHIFT_RIGHT, SHIFT_UP, translate_key,
)
from mods.d05.sound_conversion.build_two_patch_project import (
    POOL_CAPACITY, pool_record,
    pool_references, pool_slot_occupied, require_editable_slots, valid_typed_sound,
)
from mods.d05.sound_conversion.d05_import import (
    BANK_PATCH_COUNT, REVERB_INDEX, make_dt1, patch_name, patch_sound_key, read_patches,
)
from mods.d05.sound_conversion.project_cli import read_project
from mods.d05.sound_conversion.afprj_export import clean_archive
from mods.d05.sound_conversion.a4_audition import a4_ports, load_working_cv, preview_midi_out
from mods.d05.sound_conversion.a4_sound_sysex import (
    SavedPool, WorkingSlotOccupied, read_saved_pool, send_sound, sound_message,
)
from mods.d05.sound_conversion.d05_to_a4 import sound_record, write_record
from mods.d05.sound_conversion.tag_review import A4, D05, TagReview
from d05_sysex import iter_frames

ROOT = Path(__file__).resolve().parents[1]

BROWSER, SEARCH, FILTER, PATCH_TAG, SOUNDS, POCKET, DESTINATION, PROJECTS, READ_A4, SELECTION, COMMIT = range(11)
PANE_SHORTCUTS = {
    "l": BROWSER, "s": SOUNDS, "k": POCKET, "d": DESTINATION,
    "f": FILTER, "t": PATCH_TAG, "/": SEARCH, "m": DESTINATION,
}
KEYBOARD_HELP = (
    "Navigation",
    "Tab / Shift+Tab  Move focus forward / back",
    "Arrows  Move within a pane · Left/Right choose a destination mode",
    "Page Up/Down  Scroll lists · Home/End jump to the ends",
    "Enter  Open, apply, or confirm · Esc cancels or closes",
    "Shift+arrows  Highlight a range · Space applies the range",
    "In SEARCH, letters and punctuation type the query. Tab leaves SEARCH.",
    "",
    "Pane shortcuts",
    "L  Cycle source views · S  D-05 SOUND · K  POCKET",
    "D  Destination / SOUND POOL / SAVE SOUND · M  MODE selector",
    "F  FILTER · T  PATCH TAG · /  SEARCH",
    "",
    "Sound and project shortcuts",
    "]  Play the highlighted Sound · R  Choose the preview route",
    "A  Stage the browser bank · Space in D-05 SOUND adds to POCKET",
    "Space in POCKET or SOUND POOL  Mark or unmark Sounds or slots",
    "B  Stage checked Pocket Sounds, return staged Sounds, or undo the batch",
    "B in .SYX FILE  Export checked Pocket Sounds in order",
    "U  Undo the latest Pocket batch · W  Return checked Pool Sounds",
    "Delete / Backspace  Remove from POCKET or stage Pool deletion",
    "E  Preview .AFPRJ export · I  Show skipped inputs when available",
    "",
    "Tags and app shortcuts",
    "FILTER  Home jumps to Clear All in the list or clears the applied filter",
    "Space  Toggle a tag · Enter applies FILTER · S saves PATCH TAG",
    "F2  Save All tag reviews · F5  Reload sources",
    "?  Keyboard help · Q  Quit",
)
CLEAR_FILTER_TAGS = object()
VIEWS = ("LIBRARY", "FILE", "ALL PATCHES")
LIVE, UPDATE, LIBRARY, SYX = "ANALOG FOUR", "Update Project", "New Library", ".SYX FILE"
DESTINATION_TABS = (LIVE, ".AFPRJ FILE", SYX)
ROLAND_USB = "Roland USB"
A4_SILENT = "Silent A4 audition"
A4_MIDI_OUT = "A4 MIDI OUT"
DUAL_PREVIEW = "Roland USB + silent A4"
PREVIEW_ROUTES = (ROLAND_USB, A4_SILENT, A4_MIDI_OUT, DUAL_PREVIEW)
A4_TAGS = (
    "Bass", "Lead", "Pad", "Texture", "Chord", "Keys", "Brass", "Strings",
    "Transient", "Sound FX", "Kick", "Snare", "Hi-Hat", "Percussion",
    "Atmosphere", "Evolving", "Noisy", "Glitch", "Hard", "Soft", "Expressive",
    "Deep", "Dark", "Bright", "Vintage", "Acid", "Epic", "Fall", "Tempo Sync",
    "Input", "Mine", "Favourite",
)
BANK_COLUMNS = 8
BANK_ROWS = 8

@dataclass(frozen=True)
class Patch:
    source: Path
    ordinal: int
    name: str
    reverb: int
    review_id: str
    source_bytes: bytes = field(repr=False, compare=False)


@dataclass(frozen=True)
class StoredSound:
    name: str
    record: bytes = field(repr=False)


@dataclass(frozen=True)
class PocketMove:
    mode: str
    slots: tuple[int, ...]
    items: tuple[tuple[int, Patch | StoredSound], ...]
    pool_cursor: int
    pool_marks: frozenset[int]


@dataclass(frozen=True)
class MidiAudition:
    patch: Patch
    output: object
    ports: tuple[str, ...]
    matches: tuple[int, ...]
    backend: object
    route: str


def input_files(root, suffix):
    return sorted(
        (path for path in root.rglob("*") if path.suffix.lower() == suffix and path.is_file()),
        key=lambda path: tuple((part.casefold(), part) for part in path.relative_to(root).parts),
    )


def catalogue_groups(banks, source_root):
    # The parser already loads and validates the local Bobby Blues catalogue.
    from d05_catalogue import Catalogue, DEFAULT_CATALOGUE, name_key

    if not DEFAULT_CATALOGUE.is_file():
        unsorted = [(patches[0].name if len(patches) == 1 else path.stem, path)
                    for path, patches in banks.items()]
        return {"UNSORTED": unsorted}, {}
    catalogue = Catalogue(DEFAULT_CATALOGUE)
    signatures = defaultdict(set)
    for index, entry in enumerate(catalogue.entries):
        if entry.issue is None:
            signatures[tuple(entry.slots[n] for n in range(BANK_PATCH_COUNT))].add(index)

    matched, unsorted = defaultdict(list), []
    for path, patches in banks.items():
        candidates = set()
        if len(patches) == BANK_PATCH_COUNT:
            signature = tuple(name_key(patch.name) for patch in patches)
            candidates = signatures.get(signature, set()).copy()
            relative = path.relative_to(source_root)
            parts = (*relative.parts[:-1], relative.stem)
            pairs = (f"{first} {second}" for first, second in zip(parts, parts[1:]))
            for hints in catalogue.hints((*parts, *pairs)).values():
                candidates.intersection_update(hints)
        if len(candidates) == 1:
            matched[candidates.pop()].append(path)
        else:
            label = patches[0].name if len(patches) == 1 else path.stem
            unsorted.append((label, path))

    groups, catalogued = {}, {}

    def alphabetical(index):
        entry = catalogue.entries[index]
        return name_key(entry.author), entry.author, name_key(entry.title)

    for index in sorted(matched, key=alphabetical):
        entry = catalogue.entries[index]
        for path in matched[index]:
            groups.setdefault(entry.author, []).append((entry.title, path))
            catalogued[path] = (entry.author, entry.title)
    if unsorted:
        groups["UNSORTED"] = unsorted
    return groups, catalogued


@dataclass(frozen=True)
class RomGroup:
    name: str


def move_cursor(index, count, key, page):
    if key == curses.KEY_HOME:
        return 0
    if key == curses.KEY_END:
        return max(0, count - 1)
    steps = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -page, curses.KEY_NPAGE: page}
    return max(0, min(count - 1, index + steps.get(key, 0)))


def project_cli(args):
    result = subprocess.run(
        [sys.executable, "-m", "mods.d05.sound_conversion.project_cli", *args],
        cwd=ROOT, capture_output=True, text=True,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip().split(": error: ")[-1] or "project_cli returned no error details")
    return json.loads(result.stdout)


@dataclass(frozen=True)
class SoundTransfer:
    project: SavedPool
    slot: int | None
    record: bytes
    name: str


class Workflow:
    def __init__(self, d05_in, a4_in, output_dir, tag_index=None, tag_reviews=None):
        self.review = TagReview(tag_index or ROOT / "d50_patch_tag_index.json",
                                tag_reviews or ROOT / ".d50_tag_reviews.json", A4_TAGS)
        self.editing_patch = None
        self.pending_tag_filter = None
        self.tag_cursor = 0
        self.tag_offset = 0
        self.exit_cursor = None
        self.midi_pending = None
        self.a4_audition_status = ""
        self.preview_route = DUAL_PREVIEW
        self.preview_route_cursor = None
        self.live_pool_preview = None
        self.d05_in, self.a4_in, self.output_dir = d05_in, a4_in, output_dir
        self.projects = input_files(a4_in, ".afprj")

        self.view = "LIBRARY"
        self.browser_rows = []
        self.browser_positions = []
        self.browser_cursor = 0
        self.offsets = {}
        self.page_sizes = {}
        self.rows = []
        self.patch = 0
        self.sound_start = 0
        self.tag_filter = frozenset()
        self.query = ""
        self.query_cursor = 0
        self.filtered_patches = []
        self.pocket = []
        self.pocket_cursor = 0
        self.mode = LIVE
        self.file_mode = LIBRARY
        self.file_loaded = False
        self.file_edits = {}
        self.pool_edits = {LIVE: {}, UPDATE: {}, LIBRARY: {}, SYX: {}}
        self.protected = {UPDATE: {}, LIBRARY: {}}
        self.live_state = None
        self.saved_pool_number = None
        self.read_slot_edit = None
        self.sound_origins = {}
        self.working_sounds = {}
        self.live_preview_source = None
        self.marked = set()
        self.pocket_marked = set()
        self.ranges = {}
        self.pool_batch_highlight = set()
        self.last_pocket_move = None
        self.pool_destination = None
        self.project_cursor = 0
        self.project = None
        self.pool = {}
        self.pool_cursor = 0
        self.pool_cursors = {}
        self.destination_chosen = False
        self.last_plan_key = None
        self.planned_rows = []
        self.plan_error = ""
        self.pane = BROWSER
        self.notice = ""
        self.modal = None
        self.modal_offset = 0
        self.midi_cursor = 0
        self.open_groups = set()
        self.reload_sources()

    def reload_sources(self):
        anchor = self.rows[self.patch] if self.rows else self.browser_item
        self.review.cache.clear()
        self.banks = {}
        self.input_errors = []
        for source in input_files(self.d05_in, ".syx"):
            try:
                patches, _, _ = read_patches(source.read_bytes(), strict=True)
            except (OSError, ValueError) as exc:
                self.input_errors.append(f"{source.relative_to(self.d05_in)}: {exc}")
                continue
            rows = []
            for ordinal, patch in enumerate(patches, 1):
                name = patch_name(patch)
                reverb = patch[REVERB_INDEX] + 1
                relative = source.relative_to(self.d05_in)
                review_id = json.dumps([str(relative), ordinal, sha256(patch).hexdigest()], ensure_ascii=False)
                rows.append(Patch(source, ordinal, name, reverb if 17 <= reverb <= 32 else 0,
                                  review_id, patch))
            self.banks[source] = rows
        try:
            self.rom_groups, self.catalogued_banks = catalogue_groups(self.banks, self.d05_in) if self.banks else ({}, {})
        except (ImportError, OSError, ValueError, csv.Error) as exc:
            self.input_errors.append(f"Bobby Blues catalogue: {exc}")
            self.rom_groups = {"UNSORTED": [
                (patches[0].name if len(patches) == 1 else path.stem, path)
                for path, patches in self.banks.items()
            ]}
            self.catalogued_banks = {}
        self.catalogue_bank_names = {path: title for path, (_, title) in self.catalogued_banks.items()}
        self.open_groups.intersection_update(self.rom_groups)
        self.bank_count = sum(len(patches) == BANK_PATCH_COUNT for patches in self.banks.values())
        sources = (*self.catalogued_banks, *(path for path in self.banks if path not in self.catalogued_banks))
        self.all_patches = [patch for path in sources for patch in self.banks[path]]
        self.unique_patch_count = len({patch_sound_key(patch.source_bytes) for patch in self.all_patches})
        self.patch_positions = {patch: i for i, patch in enumerate(self.all_patches)}
        if isinstance(anchor, Patch):
            patches = self.banks.get(anchor.source, ())
            anchor = patches[anchor.ordinal - 1] if anchor.ordinal <= len(patches) else None
        if anchor is None and self.view == "LIBRARY":
            first_group = next(iter(self.rom_groups.values()), [])
            anchor = first_group[0][1] if first_group else None
        self.last_plan_key = None
        self.rebuild_browser(anchor)

    @property
    def current(self):
        return self.rows[self.patch] if self.rows and self.matching_slots else None

    @property
    def browser_counts(self):
        patch_count = len(self.all_patches)
        bank_label = "bank" if self.bank_count == 1 else "banks"
        patch_label = "patch" if patch_count == 1 else "patches"
        return (f"{self.bank_count:,} {bank_label}", f"{patch_count:,} {patch_label}",
                f"{self.unique_patch_count:,} unique")

    @property
    def matching_slots(self):
        return [i for i, patch in enumerate(self.rows)
                if self.view == "ALL PATCHES" or self.matches(patch)]

    def matches(self, patch):
        query = self.query.casefold()
        if query not in patch.name.casefold():
            rom = self.catalogued_banks.get(patch.source)
            if self.view != "ALL PATCHES" or rom is None:
                return False
            distributor, title = rom
            if query not in f"{distributor} · {title}".casefold() and query not in f"{distributor} {title}".casefold():
                return False
        return not self.tag_filter or self.tag_filter.issubset(self.review.tags(patch))

    def refresh_filter(self):
        anchor = self.rows[self.patch] if self.rows else None
        if self.view == "ALL PATCHES":
            self.rebuild_browser(anchor)
        else:
            self.open_browser_row(anchor)

    @property
    def edits(self):
        return self.pool_edits[self.mode]

    def pool_entry(self, slot):
        if self.mode == LIVE:
            return self.edits.get(slot)
        return self.edits.get(slot, self.pool.get(slot))

    def eligible_slots(self, start=1):
        if self.mode == LIVE:
            if self.live_state is None:
                return []
            return [slot + 1 for slot in sorted(self.live_state.free)
                    if slot + 1 >= start and slot + 1 not in self.edits
                    and slot + 1 not in self.working_sounds]
        return [slot for slot in range(start, POOL_CAPACITY + 1)
                if self.pool_entry(slot) is None and slot not in self.protected[self.mode]]

    def commit_pool_edit(self, changes):
        if self.mode != LIVE:
            try:
                require_editable_slots(self.protected[self.mode], changes)
            except ValueError as exc:
                self.notice = str(exc).splitlines()[0]
                return False
        if any(self.pool_entry(slot) != entry for slot, entry in changes.items()):
            self.last_pocket_move = None
            self.pool_batch_highlight.clear()
        for slot, entry in changes.items():
            original = None if self.mode == LIVE else self.pool.get(slot)
            if entry == original:
                self.edits.pop(slot, None)
            else:
                self.edits[slot] = entry
        return True

    def apply_patches(self, patches, start=1, marked=()):
        if self.mode == SYX:
            self.notice = "Highlight a D-05 Sound and choose SAVE SOUND."
            return ()
        if self.mode == LIVE and self.live_state is None:
            self.notice = "Use READ A4 before staging Sounds."
            return ()
        if self.mode != LIVE and not self.file_loaded:
            self.notice = "Open a project or NEW FILE before staging Sounds."
            return ()
        if marked:
            eligible = set(self.eligible_slots())
            blocked = sorted(set(marked) - eligible)
            if blocked:
                self.notice = f"Pool {blocked[0]:03} is occupied or protected. No Sounds staged."
                return ()
            slots = [*sorted(marked), *self.eligible_slots(max(marked) + 1)]
        else:
            slots = self.eligible_slots(start)
        if len(slots) < len(patches):
            self.notice = f"Only {len(slots)} eligible destination slots · {len(patches)} Sounds checked."
            return ()
        slots = tuple(slots[:len(patches)])
        if not self.commit_pool_edit(dict(zip(slots, patches))):
            return ()
        self.pool_cursor = slots[0] - 1
        self.ranges.pop(SELECTION, None)
        self.notice = f"Staged {len(slots)} Sound(s) in the Pool."
        return slots

    def move_pocket_to_pool(self):
        if not self.pocket_marked:
            self.notice = "Mark Sounds in Pocket with Space first."
            return
        positions = sorted(self.pocket_marked)
        items = tuple((i, self.pocket[i]) for i in positions)
        old_cursor = self.pool_cursor
        marks = frozenset(self.marked)
        slots = self.apply_patches([sound for _, sound in items], self.pool_destination or 1, marks)
        if not slots:
            return

        self.last_pocket_move = PocketMove(self.mode, slots, items, old_cursor, marks)
        self.remove_from_pocket(positions)
        self.marked.clear()
        self.pool_batch_highlight = set(slots)
        self.pool_cursor = slots[-1] - 1
        self.pane = SELECTION
        self.notice = f"Staged {len(slots)} Pocket Sound(s) · B Undo"

    @property
    def can_undo_pocket_move(self):
        return self.last_pocket_move is not None and self.last_pocket_move.mode == self.mode

    def move_pool_or_pocket(self):
        selected = self.marked or self.highlighted(SELECTION)
        if not selected:
            selected = (self.pool_cursor + 1,)
        staged = {slot for slot in selected if self.edits.get(slot) is not None}
        if self.can_undo_pocket_move and staged == set(self.last_pocket_move.slots):
            self.undo_pocket_move()
        elif staged:
            self.edit_marked_pool(move_to_pocket=True, slots=staged)
        else:
            self.move_pocket_to_pool()

    def undo_pocket_move(self):
        move = self.last_pocket_move
        # A Pocket batch writes only to empty slots, including staged deletions.
        if not self.commit_pool_edit(dict.fromkeys(move.slots)):
            return
        for position, sound in move.items:
            index = min(position, len(self.pocket))
            self.pocket.insert(index, sound)
            self.pocket_marked = {i + (i >= index) for i in self.pocket_marked}
            self.pocket_marked.add(index)
        self.ranges.pop(SELECTION, None)
        self.ranges.pop(POCKET, None)
        self.pool_cursor = move.pool_cursor
        self.marked = set(move.pool_marks)
        self.pocket_cursor = min(move.items[0][0], len(self.pocket) - 1)
        self.pane = POCKET
        self.notice = f"Undid Pool move · returned {len(move.items)} Sound(s) to Pocket."

    def remove_from_pocket(self, positions):
        for i in sorted(positions, reverse=True):
            del self.pocket[i]
        self.pocket_cursor = min(self.pocket_cursor, max(0, len(self.pocket) - 1))
        self.pocket_marked.clear()
        self.ranges.pop(POCKET, None)

    @property
    def browser_item(self):
        return self.browser_rows[self.browser_positions[self.browser_cursor]][1] if self.browser_positions else None

    def stage_bank(self):
        item = self.browser_item
        source = item.source if isinstance(item, Patch) else item
        if not isinstance(source, Path) or len(self.banks[source]) != BANK_PATCH_COUNT:
            self.notice = "Choose a complete 64-patch bank in the browser, then press A."
            return
        self.apply_patches(self.banks[source])

    @property
    def focus_order(self):
        panes = (BROWSER, SEARCH, FILTER, PATCH_TAG, SOUNDS, POCKET, DESTINATION)
        if self.mode != SYX:
            panes += (READ_A4 if self.mode == LIVE else PROJECTS, SELECTION)
        return (*panes, COMMIT)

    def rebuild_browser(self, anchor=None):
        rows = []
        if self.view == "ALL PATCHES":
            self.filtered_patches = [patch for patch in self.all_patches if self.matches(patch)]
            previous = None
            for patch in self.filtered_patches:
                if patch.source != previous and patch.source in self.catalogued_banks:
                    distributor, bank = self.catalogued_banks[patch.source]
                    rows.append((f"{distributor} · {bank}", None))
                rows.append((patch.name, patch))
                previous = patch.source
            if isinstance(anchor, Path) and anchor in self.banks:
                anchor = self.banks[anchor][0]
        elif self.view == "LIBRARY":
            source = anchor.source if isinstance(anchor, Patch) else anchor
            for name, entries in self.rom_groups.items():
                if isinstance(source, Path) and any(path == source for _, path in entries):
                    self.open_groups.add(name)
                opened = name in self.open_groups
                rows.append((f"{'▾' if opened else '▸'} {name}", RomGroup(name)))
                if opened:
                    rows.extend((f"  {label}", path) for label, path in entries)
        else:
            groups = defaultdict(list)
            for path in self.banks:
                relative = path.relative_to(self.d05_in)
                groups[str(relative.parent)].append((relative.name, path))
            for folder, entries in groups.items():
                rows.append((f"▾ {self.d05_in.name if folder == '.' else folder}", None))
                rows.extend(entries)
        self.browser_rows = rows
        self.browser_positions = [i for i, (_, item) in enumerate(rows) if item is not None]
        patch = anchor if isinstance(anchor, Patch) else None
        if patch is not None and self.view != "ALL PATCHES":
            anchor = patch.source
        if patch is not None and self.view == "ALL PATCHES":
            index = bisect_left(self.filtered_patches, self.patch_positions[patch],
                                key=self.patch_positions.__getitem__)
            self.browser_cursor = min(index, max(0, len(self.filtered_patches) - 1))
        else:
            self.browser_cursor = next(
                (i for i, pos in enumerate(self.browser_positions) if rows[pos][1] == anchor), 0,
            )
        self.offsets[BROWSER] = 0
        self.open_browser_row(patch)

    def open_browser_row(self, patch=None):
        self.ranges.pop(SOUNDS, None)
        self.rows = []
        self.patch = 0
        if not self.browser_positions:
            return
        item = self.browser_item
        if isinstance(item, RomGroup):
            return
        if self.view == "ALL PATCHES":
            self.sound_start = self.browser_cursor
            self.load_sound_window()
        else:
            self.rows = self.banks[item]
            matching = self.matching_slots
            if matching:
                candidate = self.rows.index(patch) if patch in self.rows else 0
                self.patch = candidate if candidate in matching else matching[0]

    def load_sound_window(self):
        self.rows = self.filtered_patches[self.sound_start:self.sound_start + BANK_PATCH_COUNT]
        self.patch = self.browser_cursor - self.sound_start

    def change_view(self):
        anchor = self.current or (self.rows[self.patch] if self.rows else self.browser_item)
        self.view = VIEWS[(VIEWS.index(self.view) + 1) % len(VIEWS)]
        self.rebuild_browser(anchor)

    def toggle_rom_group(self):
        group = self.browser_item
        if group.name in self.open_groups:
            self.open_groups.remove(group.name)
        else:
            self.open_groups.add(group.name)
        self.rebuild_browser(group)

    def load_project(self):
        path = self.projects[self.project_cursor - 1] if self.project_cursor else None
        project_file = path if path is not None else clean_archive()
        try:
            project = read_project(project_file)
            references = pool_references(project)
            occupied = {}
            for n in range(POOL_CAPACITY):
                if pool_slot_occupied(project, n):
                    record = pool_record(project, n)
                    name = record[12:28].split(b"\0", 1)[0].decode("ascii", "replace")
                    occupied[n + 1] = StoredSound(name, record)
        except (OSError, ValueError, ImportError) as exc:
            self.notice = f"Could not open {project_file.name} · {exc}"
            return
        self.mode = self.file_mode = UPDATE if path else LIBRARY
        self.file_loaded = True
        self.project = path
        self.last_plan_key = None
        self.pool = occupied
        self.protected[self.mode] = references
        self.pool_edits[self.mode] = self.file_edits.setdefault(path, {})
        self.reset_pool_selection()
        self.notice = f"Opened {path.name if path else f'NEW FILE · {project_file.stem}'}"

    def reset_pool_selection(self):
        self.last_pocket_move = None
        self.pool_batch_highlight.clear()
        self.marked.clear()
        self.pool_destination = None
        self.ranges.pop(SELECTION, None)
        self.pool_cursor = 0

    def switch_destination(self, step):
        current = self.mode if self.mode in (LIVE, SYX) else ".AFPRJ FILE"
        choice = DESTINATION_TABS[(DESTINATION_TABS.index(current) + step) % len(DESTINATION_TABS)]
        self.pool_cursors[self.mode] = self.pool_cursor
        self.mode = self.file_mode if choice == ".AFPRJ FILE" else choice
        self.reset_pool_selection()
        self.pool_cursor = self.pool_cursors.get(self.mode, 0)
        if choice == ".AFPRJ FILE" and not self.file_loaded:
            self.load_project()

    def update_plan(self):
        if self.mode in (LIVE, SYX) or not self.edits:
            self.clear_plan()
            return
        try:
            args = self.command()
        except ValueError as exc:
            self.clear_plan(str(exc))
            return
        key = tuple(args)
        if key == self.last_plan_key:
            return
        self.last_plan_key = key
        try:
            manifest = project_cli([*args, "--preview"])
            self.planned_rows = manifest["patches"]
            self.plan_error = ""
        except (OSError, ValueError) as exc:
            self.planned_rows = []
            self.plan_error = str(exc).splitlines()[-1]

    def clear_plan(self, error=""):
        self.last_plan_key = None
        self.planned_rows, self.plan_error = [], error

    def source_name(self, entry):
        if isinstance(entry, Patch):
            return self.catalogue_bank_names.get(entry.source, entry.source.name)
        if isinstance(entry, StoredSound):
            return self.sound_origins.get(entry.record, "")
        return ""

    def edit_marked_pool(self, move_to_pocket=False, slots=None):
        slots = sorted(self.marked if slots is None else slots)
        if not slots:
            self.notice = "Mark Pool Sounds with Space first."
            return
        if self.mode == LIVE and any(slot not in self.edits for slot in slots):
            self.notice = "Only staged Sounds can be moved or removed in the live Pool."
            return
        sounds = [self.pool_entry(slot) for slot in slots]
        if move_to_pocket:
            for slot, sound in zip(slots, sounds):
                if not isinstance(sound, Patch) and not (
                        isinstance(sound, StoredSound) and valid_typed_sound(sound.record)):
                    self.notice = f"Pool {slot:03} does not contain a valid D-05 Sound."
                    return
        if not self.commit_pool_edit(dict.fromkeys(slots)):
            return
        if move_to_pocket:
            self.pocket.extend(sounds)
            self.pocket_cursor = len(self.pocket) - len(sounds)
            self.ranges.pop(POCKET, None)
        self.marked.clear()
        self.ranges.pop(SELECTION, None)
        self.notice = (f"Moved {len(slots)} Sound(s) to Pocket · Pool changes staged."
                       if move_to_pocket else f"Staged deletion of {len(slots)} Pool slot(s).")

    def show_modal(self, title, lines, pending=None):
        self.modal = title, lines, pending
        self.modal_offset = 0

    def tag_editor_rows(self, filtering):
        rows = [("Clear All", CLEAR_FILTER_TAGS)] if filtering else []
        for category, tags in self.review.categories.items():
            rows.append((category, None))
            rows.extend((tag, (category, tag)) for tag in tags)
        return rows

    def handle_tag_editor(self, key):
        patch = self.editing_patch
        filtering = self.pending_tag_filter is not None
        if filtering and key in ENTER:
            self.tag_filter = frozenset(self.pending_tag_filter)
            self.pending_tag_filter = None
            self.refresh_filter()
        elif key == "\x1b":
            self.editing_patch = self.pending_tag_filter = None
            self.notice = ""
            if not filtering and self.tag_filter:
                self.refresh_filter()
        elif not filtering and key in ("s", "S"):
            if self.save_tag_reviews(patch):
                self.editing_patch = None
                if self.tag_filter:
                    self.refresh_filter()
        else:
            tags = [tag for _, tag in self.tag_editor_rows(filtering) if tag is not None]
            if key == " ":
                tag = tags[self.tag_cursor]
                if tag is CLEAR_FILTER_TAGS:
                    self.pending_tag_filter.clear()
                elif filtering:
                    self.pending_tag_filter.symmetric_difference_update({tag})
                else:
                    self.review.toggle(patch, tag)
                self.notice = ""
            else:
                self.tag_cursor = move_cursor(self.tag_cursor, len(tags), key, 10)

    def save_tag_reviews(self, patch=None):
        try:
            count = self.review.save(patch)
        except OSError as exc:
            self.notice = f"Tag save failed · {exc}"
            return False
        self.notice = (f"Saved and verified {patch.name}." if patch else
                       f"Saved and verified {count} patch review(s)." if count else "No tag drafts to save.")
        return True

    def handle_tag_exit(self, key):
        if key == "\x1b" or key in ENTER and self.exit_cursor == 2:
            self.exit_cursor = None
        elif key in ENTER:
            choice, self.exit_cursor = self.exit_cursor, None
            if choice == 0:
                return not self.save_tag_reviews()
            self.review.drafts.clear()
            return False
        else:
            self.exit_cursor = move_cursor(self.exit_cursor, 3, key, 3)
        return True

    def audition_patch(self):
        patch = self.current
        if patch is None:
            self.notice = "Highlight a D-05 Sound to play it."
            return
        try:
            import rtmidi
        except ImportError:
            self.notice = "D-05 MIDI unavailable · Install python-rtmidi in the app's Python environment."
            self.a4_audition_status = "Analog Four MIDI unavailable · Install python-rtmidi."
            return
        route = self.preview_route
        via_a4 = route in (A4_SILENT, A4_MIDI_OUT)
        try:
            output = rtmidi.MidiOut()
            ports = tuple(output.get_ports())
        except (rtmidi.RtMidiError, OSError) as exc:
            self.notice = f"{route} MIDI unavailable · {exc}"
            if route == DUAL_PREVIEW:
                self.send_a4_audition(rtmidi, patch)
            return
        if via_a4:
            matches = tuple(index for index, _ in a4_ports(ports))
        else:
            matches = tuple(i for i, port in enumerate(ports) if re.search(r"\bD[\s-]*05\b", port, re.I))
        if not matches:
            if via_a4:
                self.notice = f"{route} · Connect the Analog Four by USB"
            else:
                self.notice = "No D-05 MIDI output found. Connect the D-05 by USB and try again."
                if route == DUAL_PREVIEW:
                    self.send_a4_audition(rtmidi, patch)
            return

        pending = MidiAudition(patch, output, ports, matches, rtmidi, route)
        if len(matches) == 1:
            self.send_preview(pending, 0)
        else:
            self.midi_cursor = 0
            self.midi_pending = pending

    def send_preview(self, pending, choice):
        if pending.route in (A4_SILENT, A4_MIDI_OUT):
            port = pending.ports[pending.matches[choice]]
            self.send_a4_audition(pending.backend, pending.patch, route=pending.route, port=port)
            return
        self.send_audition(pending, choice)
        if pending.route == DUAL_PREVIEW:
            self.send_a4_audition(pending.backend, pending.patch)

    def send_a4_audition(self, backend, patch, *, route=A4_SILENT, port=None):
        via_din = route == A4_MIDI_OUT
        send = preview_midi_out if via_din else load_working_cv
        label = A4_MIDI_OUT if via_din else "Analog Four"
        try:
            name = send(backend, patch.source_bytes, port=port)
        except (backend.RtMidiError, OSError, ValueError) as exc:
            self.a4_audition_status = f"{label} · {exc}"
            return
        result = "A4 accepted the Sound and queued the DIN transfer" if via_din else "Working CV Sound loaded"
        self.a4_audition_status = f"{label} · {result} · {name}"

    def send_audition(self, pending, choice):
        index = pending.matches[choice]
        port = pending.ports[index]
        try:
            if tuple(pending.output.get_ports()) != pending.ports:
                raise OSError("MIDI outputs changed. Reconnect the D-05 and press ] again.")
            encoded = make_dt1(pending.patch.source_bytes)
            pending.output.open_port(index)
            try:
                for start, end, _ in iter_frames(encoded, strict=True):
                    pending.output.send_message(list(encoded[start:end]))
                    # Roland DT1 writes need more than 20 ms after EOX.
                    sleep(0.03)
            finally:
                pending.output.close_port()
        except (pending.backend.RtMidiError, OSError, ValueError) as exc:
            self.notice = f"D-05 Play failed · {exc}"
            return
        self.notice = f"D-05 Sound sent · {pending.patch.name} → {port}"

    def command(self):
        if self.mode == LIVE or not self.file_loaded:
            raise ValueError("Open an .afprj project or NEW FILE before saving.")
        if self.mode == UPDATE:
            args = ["update-project", str(self.project)]
        else:
            args = ["new-library"]
        if not self.edits:
            raise ValueError("Stage a bank with A or move marked Pocket Sounds with B before previewing.")
        for slot, entry in sorted(self.edits.items()):
            if isinstance(entry, Patch):
                args += ["--put", str(slot), str(entry.source), str(entry.ordinal)]
            elif isinstance(entry, StoredSound):
                args += ["--put-record", str(slot), entry.record.hex()]
            else:
                args += ["--delete-slot", str(slot)]
        return args

    def read_project_prompt(self):
        if self.read_slot_edit is None:
            self.read_slot_edit = str(self.saved_pool_number or "")
        self.show_modal("READ A4 · Saved project",
                        [f"Saved project slot (1–128) · {self.read_slot_edit}_",
                         "Enter the slot of the project currently loaded on the A4."])

    def read_a4(self, number):
        try:
            import rtmidi
        except ImportError:
            self.notice = "READ A4 requires python-rtmidi."
            return
        try:
            live = read_saved_pool(rtmidi, number)
        except (rtmidi.RtMidiError, OSError, ValueError) as exc:
            self.notice = f"READ A4 failed · {exc}"
            return
        self.saved_pool_number = number
        self.set_live_state(live)
        self.pool_cursor = 0
        self.ranges.pop(SELECTION, None)
        self.pool_batch_highlight.clear()
        self.destination_chosen = True
        self.pane = SELECTION
        self.notice = f"READ A4 · {live.label} · {len(live.occupied)} / {POOL_CAPACITY} occupied"

    def set_live_state(self, live):
        if self.live_state is None or self.live_state.identity != live.identity:
            self.working_sounds.clear()
        self.live_state = live
        if self.pool_destination is not None and self.pool_destination not in self.eligible_slots():
            self.pool_destination = None

    def select_pool_target(self):
        slot = self.pool_cursor + 1
        if self.mode == LIVE and slot not in self.eligible_slots():
            self.notice = "Choose a free, unprotected Pool slot for Pocket staging."
            return
        if self.mode == LIVE and self.marked:
            if len(self.marked) != 1 or not self.marked.issubset(self.edits):
                self.notice = "Mark one staged Sound to move it to the selected free slot."
                return
            source = next(iter(self.marked))
            self.commit_pool_edit({source: None, slot: self.edits[source]})
            self.marked.clear()
            self.notice = f"Moved staged Sound to Pool {slot:03}."
            return
        self.pool_destination = None if self.pool_destination == slot else slot
        self.notice = (f"Pocket moves start at Pool {slot:03}." if self.pool_destination
                       else "Pocket moves start at the top of the Pool.")

    def preview_live_pool(self, source_slot=None, changed=""):
        source_slot = self.pool_cursor + 1 if source_slot is None else source_slot
        entry = self.edits.get(source_slot)
        if entry is None or self.live_state is None:
            self.notice = "Use READ A4 and highlight one staged Sound to COMMIT."
            return
        live = self.live_state
        target = source_slot
        if source_slot - 1 not in live.free or source_slot in self.working_sounds:
            target = next(iter(self.eligible_slots()), None)
        try:
            record, name = (sound_record(entry.source_bytes) if isinstance(entry, Patch)
                            else (entry.record, entry.name))
            if target is not None:
                sound_message(record, target)
        except (OSError, ValueError) as exc:
            self.notice = f"A4 preview failed · {exc}"
            return
        self.live_pool_preview = SoundTransfer(live, target, record, name)
        self.live_preview_source = source_slot
        lines = [changed] if changed else []
        lines.extend((f"Saved project · {live.label}", f"Sound · {name}",
                      f"Target · Pool {target:03}" if target is not None else "No eligible free slot",
                      "Confirm that this saved project is currently loaded on the A4.",
                      "Working Pool only. Save Project separately on the A4."))
        self.show_modal("COMMIT · Sound Pool preview", lines)

    def commit_live_pool(self):
        preview, source = self.live_pool_preview, self.live_preview_source
        self.live_pool_preview = self.live_preview_source = self.modal = None
        try:
            import rtmidi
        except ImportError:
            self.notice = "COMMIT requires python-rtmidi."
            return
        try:
            live, verified = send_sound(rtmidi, preview.project, preview.slot, preview.record)
        except WorkingSlotOccupied as exc:
            self.working_sounds[preview.slot] = exc.record
            self.preview_live_pool(source, str(exc))
            return
        except (rtmidi.RtMidiError, OSError, ValueError) as exc:
            self.notice = f"A4 COMMIT · {exc}"
            return
        self.set_live_state(live)
        if not verified:
            self.preview_live_pool(source, "Saved project changed. Review the refreshed preview.")
            return
        entry = self.edits[source]
        self.commit_pool_edit({source: None})
        self.marked.discard(source)
        self.ranges.pop(SELECTION, None)
        self.pool_cursor = preview.slot - 1
        self.working_sounds[preview.slot] = preview.record
        if isinstance(entry, Patch):
            self.sound_origins[preview.record] = self.source_name(entry)
        self.notice = f"A4 {live.label} · Pool {preview.slot:03} · {preview.name} · Verified byte for byte"

    def save_sound_syx(self):
        if self.current is None:
            self.notice = "Highlight a D-05 Sound to export."
            return
        try:
            path = self.write_sound_syx(self.current, self.output_dir)
        except (OSError, ValueError) as exc:
            self.notice = f"SAVE SOUND failed · {exc}"
        else:
            self.notice = f"Saved Pool 001 · {path}"

    def write_sound_syx(self, sound, directory, prefix=""):
        record, name = (sound.record, sound.name) if isinstance(sound, StoredSound) else sound_record(sound.source_bytes)
        filename = re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-") or "D05"
        path = directory / f"{prefix}{filename}-Pool001.syx"
        directory.mkdir(parents=True, exist_ok=True)
        write_record(path, sound_message(record, 1), force=False)
        return path

    def save_pocket_syx(self):
        if not self.pocket_marked:
            self.notice = "Mark Sounds in Pocket with Space first."
            return
        sounds = [self.pocket[index] for index in sorted(self.pocket_marked)]
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        destination = self.output_dir / f"Pocket-SYX-{stamp}"
        digits = max(3, len(str(len(sounds))))
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=self.output_dir) as directory:
                staged = Path(directory) / "pocket"
                for position, sound in enumerate(sounds, 1):
                    self.write_sound_syx(sound, staged, f"{position:0{digits}d}-")
                staged.rename(destination)
        except (OSError, ValueError) as exc:
            self.notice = f"Pocket .syx export failed · {exc}"
        else:
            self.notice = f"Saved {len(sounds)} Pocket .syx files · {destination}"

    def preview(self):
        try:
            args = self.command()
            manifest = project_cli([*args, "--preview"])
        except (OSError, ValueError) as exc:
            self.last_plan_key = None
            self.notice = f"Preview failed · {exc}"
            return
        rows = manifest["patches"]
        self.last_plan_key, self.planned_rows, self.plan_error = tuple(args), rows, ""
        custom_count = sum(row["custom_reverb"] is not None for row in rows)
        lines = [
            manifest["input_project"],
            f"Export to {self.output_dir}",
            f"{len(rows) + len(manifest['stored_sounds'])} Sounds · "
            f"{manifest['free_slots_after']} Pool slots free after export",
        ]
        if custom_count:
            lines.append(f"Custom reverb dependencies for {custom_count} of {len(rows)} Sounds. "
                         "Load the matching definitions on the Roland.")
        else:
            lines.append("Custom reverb dependencies: none")
        lines.append("")
        lines.extend(f"Move Pool {source:03} → {target:03}" for source, target in manifest["pool_moves"])
        lines.extend(f"Delete Pool {slot:03}" for slot in manifest["pool_deletes"])
        lines.extend(f"Pool {row['pool_slot']:03}  {row['name']} · stored D-05 Sound"
                     for row in manifest["stored_sounds"])
        for row in rows:
            source = os.path.relpath(row["source"], self.d05_in)
            name = row["exported_name"]
            dependency = row["custom_reverb"]
            label = f"Pool {row['pool_slot']:03}  {name}  ←  {source} #{row['source_patch']}"
            if row.get("overwrites_pool_sound"):
                label += " · overwrites stored Sound"
            if dependency:
                label += f"  ·  RV{dependency['type']}"
            lines.append(label)
            if dependency:
                digest = dependency["definition_sha256"]
                lines.append(f"  Definition SHA-256 {digest}" if digest else "  Definition absent from source")

        self.show_modal("SAVE · .AFPRJ preview", lines, (args, manifest))

    def export(self, args, preview):
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            archive = Path(preview["input_project"]).with_suffix(".afprj").name
            output = self.output_dir / f"{Path(archive).stem}-{stamp}"
            # Publish only if the CLI rebuilt the exact project described in the preview.
            with TemporaryDirectory(dir=self.output_dir) as directory:
                staged = Path(directory) / "bundle"
                result = project_cli([*args, "--output", str(staged)])
                if result != preview:
                    raise ValueError("Inputs changed after preview. Review a fresh preview before exporting.")
                if not (staged / archive).is_file():
                    raise ValueError("The CLI did not produce the expected .afprj. Check the export inputs.")
                project = (staged / "project.bin").read_bytes()
                staged.rename(output)
        except (OSError, ValueError) as exc:
            self.notice = f"Export failed · {exc}"
            return
        for slot, entry in self.edits.items():
            if isinstance(entry, Patch):
                self.sound_origins[pool_record(project, slot - 1)] = self.source_name(entry)
        self.show_modal("Export complete", [str(output / archive),
                                            f"{len(result['patches']) + len(result['stored_sounds'])} Sounds exported to the Sound Pool."])

    def collect_patches(self):
        if self.current is None:
            return
        positions = self.highlighted(SOUNDS) or range(self.patch, self.patch + 1)
        self.ranges.pop(SOUNDS, None)
        matching = set(self.matching_slots)
        new_patches = [self.rows[i] for i in positions
                       if i in matching and self.rows[i] not in self.pocket]
        if new_patches:
            self.pocket.extend(new_patches)
            self.pocket_cursor = len(self.pocket) - len(new_patches)
            self.ranges.pop(POCKET, None)

    def highlighted(self, pane):
        if pane not in self.ranges:
            return self.pool_batch_highlight if pane == SELECTION else ()
        anchor, cursor = self.ranges[pane]
        if pane == SOUNDS:
            left, right = sorted((anchor // BANK_ROWS, cursor // BANK_ROWS))
            top, bottom = sorted((anchor % BANK_ROWS, cursor % BANK_ROWS))
            return tuple(index for index in self.matching_slots
                         if left <= index // BANK_ROWS <= right and top <= index % BANK_ROWS <= bottom)
        low, high = sorted((anchor, cursor))
        return range(low, high + 1)

    def mark_entries(self, marked, cursor):
        positions = self.highlighted(self.pane)
        if positions:
            if marked.issuperset(positions):
                marked.difference_update(positions)
            else:
                marked.update(positions)
        else:
            marked.symmetric_difference_update({cursor})
        self.ranges.pop(self.pane, None)
        if self.pane == SELECTION:
            self.pool_batch_highlight.clear()

    def extend_highlight(self, start, cursor):
        anchor, _ = self.ranges.get(self.pane, (start, start))
        self.ranges[self.pane] = anchor, cursor
        if self.pane == SELECTION:
            self.pool_batch_highlight.clear()

    def navigate(self, key):
        page = max(1, self.page_sizes.get(self.pane, 1))
        shifts = {SHIFT_UP: curses.KEY_UP, SHIFT_DOWN: curses.KEY_DOWN,
                  SHIFT_LEFT: curses.KEY_LEFT, SHIFT_RIGHT: curses.KEY_RIGHT}
        extend = key in shifts
        if key in CSI_ARROWS.values():
            self.ranges.pop(self.pane, None)
            if self.pane == SELECTION:
                self.pool_batch_highlight.clear()
        if self.pane == BROWSER:
            previous = self.browser_cursor
            self.browser_cursor = move_cursor(previous, len(self.browser_positions), key, page)
            if previous != self.browser_cursor:
                self.open_browser_row()
        elif self.pane == FILTER and key == curses.KEY_HOME:
            self.tag_filter = frozenset()
            self.refresh_filter()
        elif self.pane == SOUNDS:
            previous = self.patch
            self.navigate_sound(shifts.get(key, key), extend)
            if extend and self.current is not None:
                self.extend_highlight(previous, self.patch)
                if self.view == "ALL PATCHES":
                    self.browser_cursor = self.sound_start + self.patch
        elif self.pane == POCKET:
            previous = self.pocket_cursor
            key = shifts.get(key, key)
            key = {curses.KEY_LEFT: curses.KEY_UP, curses.KEY_RIGHT: curses.KEY_DOWN}.get(key, key)
            self.pocket_cursor = move_cursor(self.pocket_cursor, len(self.pocket), key, page)
            if extend and self.pocket:
                self.extend_highlight(previous, self.pocket_cursor)
        elif self.pane == DESTINATION and key in (curses.KEY_LEFT, curses.KEY_RIGHT):
            self.switch_destination(-1 if key == curses.KEY_LEFT else 1)
        elif self.pane == PROJECTS:
            self.project_cursor = move_cursor(self.project_cursor, len(self.projects) + 1, key, page)
        elif self.pane == SELECTION:
            previous = self.pool_cursor + 1
            key = shifts.get(key, key)
            key = {curses.KEY_LEFT: curses.KEY_UP, curses.KEY_RIGHT: curses.KEY_DOWN}.get(key, key)
            self.pool_cursor = move_cursor(self.pool_cursor, POOL_CAPACITY, key, page)
            if extend:
                self.extend_highlight(previous, self.pool_cursor + 1)

    def navigate_sound(self, key, extend=False):
        if self.view == "ALL PATCHES" and not extend and self.rows:
            self.scroll_sounds(key)
            return
        matching = self.matching_slots
        if not matching:
            return
        if key == curses.KEY_HOME:
            self.patch = matching[0]
        elif key == curses.KEY_END:
            self.patch = matching[-1]
        elif extend and key in (curses.KEY_UP, curses.KEY_DOWN):
            column, row = divmod(self.patch, BANK_ROWS)
            step = -1 if key == curses.KEY_UP else 1
            edge = -1 if step < 0 else BANK_ROWS
            candidates = (column * BANK_ROWS + offset for offset in range(row + step, edge, step))
            self.patch = next((index for index in candidates if index in matching), self.patch)
        elif key in (curses.KEY_UP, curses.KEY_DOWN):
            self.patch = matching[move_cursor(matching.index(self.patch), len(matching), key, 1)]
        elif key in (curses.KEY_LEFT, curses.KEY_RIGHT):
            step = -BANK_ROWS if key == curses.KEY_LEFT else BANK_ROWS
            end = len(self.rows) if step > 0 else -1
            self.patch = next((i for i in range(self.patch + step, end, step) if i in matching), self.patch)

    def scroll_sounds(self, key):
        count = len(self.filtered_patches)
        cursor = self.browser_cursor
        if key in (curses.KEY_LEFT, curses.KEY_RIGHT):
            step = -BANK_ROWS if key == curses.KEY_LEFT else BANK_ROWS
            if 0 <= cursor + step < count:
                cursor += step
        else:
            cursor = move_cursor(cursor, count, key, BANK_PATCH_COUNT)
        if cursor == self.browser_cursor:
            return

        self.ranges.pop(SOUNDS, None)
        relative = cursor - self.sound_start
        if key == curses.KEY_END:
            self.sound_start = max(0, count - BANK_PATCH_COUNT)
        elif relative < 0:
            self.sound_start = max(0, self.sound_start + relative // BANK_ROWS * BANK_ROWS)
        elif relative >= BANK_PATCH_COUNT:
            self.sound_start += (relative // BANK_ROWS + 1) * BANK_ROWS - BANK_PATCH_COUNT
        self.browser_cursor = cursor
        self.load_sound_window()

    @property
    def input_context(self):
        if self.editing_patch is not None or self.pending_tag_filter is not None:
            return "tag_editor"
        if self.exit_cursor is not None:
            return "tag_exit"
        if self.preview_route_cursor is not None:
            return "preview_route"
        if self.midi_pending is not None:
            return "midi_picker"
        if self.read_slot_edit is not None:
            return "read_slot"
        if self.modal:
            return "modal"
        return "search" if self.pane == SEARCH else "main"

    def handle(self, key):
        return self.apply_action(translate_key(key, self.input_context, PANE_SHORTCUTS))

    def apply_action(self, action):
        name, key = action.name, action.key
        contextual_handlers = {
            "tag_editor": self.handle_tag_editor, "tag_exit": self.handle_tag_exit,
            "midi_picker": self.handle_midi_picker, "read_slot": self.handle_read_slot,
            "modal": self.handle_modal, "search": self.handle_search,
            "preview_route": self.handle_preview_route,
        }
        if name in contextual_handlers:
            return contextual_handlers[name](key) is not False

        self.notice = ""
        self.a4_audition_status = ""
        if name == "quit":
            if not self.review.drafts:
                return False
            self.exit_cursor = 0
            return True
        if name == "tab":
            panes = self.focus_order
            step = 1 if key == "\t" else -1
            self.pane = panes[(panes.index(self.pane) + step) % len(panes)]
        elif name == "focus":
            self.pane = action.pane
            if self.pane == BROWSER:
                self.change_view()
            elif self.pane in (FILTER, PATCH_TAG):
                self.open_tag_picker()
            elif key == "d":
                if self.mode == SYX:
                    self.pane = COMMIT
                elif self.destination_chosen:
                    self.pane = SELECTION
        elif name == "help":
            self.show_modal("Keyboard shortcuts and navigation", KEYBOARD_HELP)
        elif name == "play":
            self.audition_patch()
        elif name == "preview_routes":
            self.preview_route_cursor = PREVIEW_ROUTES.index(self.preview_route)
        elif name == "save_tags":
            self.save_tag_reviews()
        elif name == "confirm" and self.pane in (FILTER, PATCH_TAG):
            self.open_tag_picker()
        elif name == "reload_sources":
            self.reload_sources()
            self.notice = "Source library reloaded."
        elif name == "stage_bank":
            self.stage_bank()
        elif name == "move_sounds" and self.mode == SYX:
            self.save_pocket_syx()
        elif name == "move_sounds" and self.pane == SELECTION:
            self.move_pool_or_pocket()
        elif name == "move_sounds" and self.pane == POCKET:
            self.move_pocket_to_pool()
        elif name == "undo_move" and self.pane in (POCKET, SELECTION):
            if self.can_undo_pocket_move:
                self.undo_pocket_move()
            else:
                self.notice = "No Pocket batch to undo for this Pool."
        elif name == "return_sounds" and self.pane == SELECTION:
            self.edit_marked_pool(move_to_pocket=True)
        elif name == "input_errors" and self.input_errors:
            self.show_modal("Skipped D-05 inputs", self.input_errors)
        elif name == "confirm" and self.pane == COMMIT and self.mode == LIVE:
            self.preview_live_pool()
        elif name == "confirm" and self.pane == COMMIT and self.mode == SYX:
            self.save_sound_syx()
        elif (name == "preview_file" and self.mode in (UPDATE, LIBRARY)) or (name == "confirm" and self.pane == COMMIT):
            self.preview()
        elif name == "confirm" and self.pane == DESTINATION:
            self.destination_chosen = True
            self.pane = {LIVE: READ_A4, SYX: COMMIT}.get(self.mode, SELECTION)
        elif name == "confirm" and self.pane == READ_A4:
            self.read_project_prompt()
        elif name == "confirm" and self.pane == PROJECTS:
            self.load_project()
        elif name == "confirm" and self.pane == SELECTION:
            self.select_pool_target()
        elif name == "confirm" and self.pane == BROWSER:
            if isinstance(self.browser_item, RomGroup):
                self.toggle_rom_group()
            else:
                self.pane = SOUNDS
        elif name == "confirm" and self.pane == POCKET and self.pocket:
            patch = self.pocket[self.pocket_cursor]
            if isinstance(patch, StoredSound):
                self.notice = "This Sound came from an A4 project."
                return True
            if not self.matches(patch):
                self.query, self.tag_filter = "", frozenset()
                self.query_cursor = 0
                self.notice = "Cleared filters to show the Pocket Sound."
            self.rebuild_browser(patch)
            self.pane = SOUNDS
        elif name in ("space", "delete"):
            if self.pane == SELECTION:
                if name == "space":
                    self.mark_entries(self.marked, self.pool_cursor + 1)
                else:
                    self.edit_marked_pool()
            elif self.pane == POCKET and self.pocket:
                if name == "space":
                    self.mark_entries(self.pocket_marked, self.pocket_cursor)
                else:
                    self.remove_from_pocket(self.pocket_marked or {self.pocket_cursor})
            elif self.pane == SOUNDS and name == "space":
                self.collect_patches()
        else:
            self.navigate(key)
        return True

    def handle_preview_route(self, key):
        if key in ENTER:
            self.preview_route = PREVIEW_ROUTES[self.preview_route_cursor]
            self.preview_route_cursor = None
        elif key == "\x1b":
            self.preview_route_cursor = None
        else:
            self.preview_route_cursor = move_cursor(self.preview_route_cursor, len(PREVIEW_ROUTES), key, 4)

    def handle_midi_picker(self, key):
        pending = self.midi_pending
        if key == "\x1b" or key in ENTER:
            self.midi_pending = None
            if key in ENTER:
                self.send_preview(pending, self.midi_cursor)
            else:
                self.a4_audition_status = ""
        else:
            self.midi_cursor = move_cursor(self.midi_cursor, len(pending.matches), key, 10)
        return True

    def handle_read_slot(self, key):
        if key == "\x1b":
            self.read_slot_edit = self.modal = None
        elif key in ENTER and 1 <= int(self.read_slot_edit or "0") <= 128:
            number = int(self.read_slot_edit)
            self.read_slot_edit = self.modal = None
            self.read_a4(number)
        elif key in (curses.KEY_BACKSPACE, curses.KEY_DC, "\x7f", "\b"):
            self.read_slot_edit = self.read_slot_edit[:-1]
            self.read_project_prompt()
        elif isinstance(key, str) and key in "0123456789" and len(self.read_slot_edit) < 3:
            self.read_slot_edit += key
            self.read_project_prompt()
        return True

    def handle_modal(self, key):
        _, _, pending = self.modal
        if self.live_pool_preview is not None and key in ENTER:
            if self.live_pool_preview.slot is not None:
                self.commit_live_pool()
        elif key == "\x1b" or key in ENTER:
            self.modal = None
            if self.live_pool_preview is not None:
                self.live_pool_preview = self.live_preview_source = None
                self.notice = "A4 COMMIT cancelled."
            if key in ENTER and pending:
                self.export(*pending)
        else:
            shifts = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -10, curses.KEY_NPAGE: 10}
            self.modal_offset = max(0, self.modal_offset + shifts.get(key, 0))
        return True

    def handle_search(self, key):
        if key in SHIFTED_ARROWS.values():
            return True
        if key in ENTER or key == "\x1b":
            self.pane = BROWSER
            return True
        if key in (curses.KEY_BACKSPACE, curses.KEY_DC, "\x7f", "\b"):
            if key == curses.KEY_DC:
                self.query = self.query[:self.query_cursor] + self.query[self.query_cursor + 1:]
            elif self.query_cursor:
                self.query = self.query[:self.query_cursor - 1] + self.query[self.query_cursor:]
                self.query_cursor -= 1
        elif key in (curses.KEY_LEFT, curses.KEY_RIGHT, curses.KEY_HOME, curses.KEY_END):
            positions = {curses.KEY_LEFT: max(0, self.query_cursor - 1),
                         curses.KEY_RIGHT: min(len(self.query), self.query_cursor + 1),
                         curses.KEY_HOME: 0, curses.KEY_END: len(self.query)}
            self.query_cursor = positions[key]
            return True
        elif isinstance(key, str) and key.isprintable():
            self.query = self.query[:self.query_cursor] + key + self.query[self.query_cursor:]
            self.query_cursor += len(key)
        else:
            return True
        self.notice = ""
        self.refresh_filter()
        return True

    def open_tag_picker(self):
        self.tag_offset = 0
        if self.pane == FILTER:
            self.pending_tag_filter = set(self.tag_filter)
            self.tag_cursor = 1
        else:
            self.editing_patch = self.current
            self.tag_cursor = 0
            if self.editing_patch is None:
                self.notice = "Highlight a D-05 Sound to edit its tags."
