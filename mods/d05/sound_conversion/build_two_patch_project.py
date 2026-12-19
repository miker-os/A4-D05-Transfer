#!/usr/bin/env python3
"""Place two Stage 1 D-05 Sounds in an empty OS 1.56 project template."""
import argparse
from pathlib import Path
import zlib

from .d05_to_a4 import write_record

PROJECT_SIZE = 0x1F72D6
POOL_START = 0x1E9ED0
SOUND_SIZE = 350
POOL_CAPACITY = 128
WORKING_KIT = 0x1989C6
SAVED_KITS = 0x199334
KIT_SIZE = 2410
KIT_REF = slice(1697, 1709, 2)
SOUND_HEADER = bytes.fromhex("beefbaba00000006")
TRAILER = bytes.fromhex("babeface")
KIT_VERSION = bytes.fromhex("0000000b")


def pool_record(project, index):
    start = POOL_START + index * SOUND_SIZE
    return project[start:start + SOUND_SIZE]


def kit_reference(project, start):
    return project[start:start + KIT_SIZE][KIT_REF]


def selected_kit(template):
    """Validate the expanded project header and return its working Kit index."""
    selected = int.from_bytes(template[WORKING_KIT + KIT_SIZE:SAVED_KITS], "big")
    if (len(template) != PROJECT_SIZE or template[:8] != bytes.fromhex("beefbaba00000017")
            or template[-4:] != TRAILER or selected >= POOL_CAPACITY
            or template[WORKING_KIT:WORKING_KIT + 4] != KIT_VERSION):
        raise ValueError("use a compatible version-23 expanded project")
    return selected


def valid_typed_sound(record):
    return (len(record) == SOUND_SIZE and record[:8] == SOUND_HEADER and bool(record[12])
            and record[301:305] == b"D05!" and record[-4:] == TRAILER
            and zlib.crc32(record[28:301]) == int.from_bytes(record[305:309], "big"))


def pool_slot_occupied(project, index):
    record = pool_record(project, index)
    if record[:8] != SOUND_HEADER or record[-4:] != TRAILER:
        raise ValueError(f"Pool slot {index + 1} has an incompatible Sound record")
    return any(record[12:28]) or record[301:305] == b"D05!"


def pool_references(project):
    """Return one-based Pool slots and their users in a version-23 project."""
    selected_kit(project)
    users = {}
    kits = [(SAVED_KITS + i * KIT_SIZE, f"Kit {i + 1:03}") for i in range(128)]
    for start, label in [*kits, (WORKING_KIT, "working Kit")]:
        ref = kit_reference(project, start)
        if ref[:5] == b"D05K\x02" and ref[5] < POOL_CAPACITY:
            name = project[start + 4:start + 20].split(b"\0", 1)[0].decode("ascii", "replace")
            users.setdefault(ref[5] + 1, []).append(f"{label} {name} (CV)")
    # Version 23 stores four synth-track sound-lock tables, including inactive steps.
    pattern_start, pattern_size = 24, 12974
    for index in (*range(128), -1):
        start = pattern_start + (index + 1) * pattern_size
        label = "working pattern" if index == -1 else f"Pattern {chr(65 + index // 16)}{index % 16 + 1:02}"
        if project[start:start + 4] != b"\0\0\0\x09":
            raise ValueError(f"{label} has an incompatible pattern record")
        for track in range(4):
            locks = start + 4 + track * 751 + 459
            for slot in sorted(set(project[locks:locks + 64])):
                if slot < POOL_CAPACITY:
                    users.setdefault(slot + 1, []).append(f"{label} (Track {track + 1} Sound Lock)")
    return users


def require_editable_slots(references, slots):
    blocked = [f"Pool {slot:03} is used by {', '.join(references[slot])}"
               for slot in sorted(set(slots) & references.keys())]
    if blocked:
        raise ValueError("\n".join(blocked))


def build_project(template, records, *, with_kits, pool_slots=None, kit_link=None,
                  pool_moves=(), pool_deletes=(), overwrite=False):
    """Write typed Sounds and optional Kit links using zero-based indices.

    The default places records consecutively. A kit_link is a pair of existing
    Kit and target Pool indices. Generated Kits retain the legacy layout.
    """
    count = len(records)
    if count > POOL_CAPACITY or not (count or pool_moves or pool_deletes):
        raise ValueError("the project requires between 1 and 128 Sounds")
    selected = selected_kit(template)

    if with_kits and (pool_slots is not None or kit_link is not None):
        raise ValueError("generated Kits require consecutive Pool slots and no existing Kit link")
    slots = list(range(count) if pool_slots is None else pool_slots)
    if (len(slots) != count or len(set(slots)) != count
            or any(not 0 <= slot < POOL_CAPACITY for slot in slots)):
        raise ValueError("each Sound requires a distinct Pool slot in 1–128")
    sources = [source for source, _ in pool_moves]
    destinations = [target for _, target in pool_moves]
    writes = slots + destinations + list(pool_deletes)
    affected = writes + sources
    if (any(not 0 <= slot < POOL_CAPACITY for slot in affected)
            or len(set(writes)) != len(writes) or len(set(sources)) != len(sources)
            or any(source == target for source, target in pool_moves)):
        raise ValueError("Pool edits require distinct sources and distinct write targets in 1–128")
    if with_kits and (pool_moves or pool_deletes or overwrite):
        raise ValueError("Pool edits cannot be combined with generated Kits")
    require_editable_slots(pool_references(template), (slot + 1 for slot in affected))
    if any(not pool_slot_occupied(template, slot) for slot in sources):
        raise ValueError("Move sources must contain stored Sounds")
    for index, (slot, record) in enumerate(zip(slots, records)):
        if not overwrite and pool_slot_occupied(template, slot):
            raise ValueError(f"Pool slot {slot + 1} is occupied")
        if not valid_typed_sound(record):
            raise ValueError(f"Sound {index + 1} is not a valid typed record")

    kit_template = template[SAVED_KITS:SAVED_KITS + KIT_SIZE]
    if with_kits:
        if (selected != 0 or template[WORKING_KIT:WORKING_KIT + KIT_SIZE] != kit_template
                or not kit_template[4] or kit_reference(kit_template, 0).startswith(b"D05K")):
            raise ValueError("Kit mode requires a named, unlinked Kit 1 selected with no unsaved changes")
        for index in range(count):
            start = SAVED_KITS + index * KIT_SIZE
            kit = template[start:start + KIT_SIZE]
            if kit[:4] != KIT_VERSION:
                raise ValueError(f"Kit slot {index + 1} has an incompatible record")
            if index and (any(kit[4:20]) or kit_reference(kit, 0).startswith(b"D05K")):
                raise ValueError(f"Kit slot {index + 1} is occupied")

    if kit_link is not None:
        kit_index, pool_index = kit_link
        if not 0 <= kit_index < 128 or pool_index not in slots:
            raise ValueError("link an existing Kit in 1–128 to one of the added Sounds")
        kit_start = SAVED_KITS + kit_index * KIT_SIZE
        if (template[kit_start:kit_start + 4] != KIT_VERSION
                or not template[kit_start + 4]):
            raise ValueError(f"Kit slot {kit_index + 1} does not contain a compatible saved Kit")

    project = bytearray(template)
    cleared = (set(sources) | set(pool_deletes)) - set(destinations) - set(slots)
    if cleared:
        empty = next((pool_record(template, i) for i in range(POOL_CAPACITY)
                      if not pool_slot_occupied(template, i)), None)
        if empty is None:
            from .afprj_export import clean_archive, read_archive
            empty = pool_record(read_archive(clean_archive()).envelope.expanded_bytes, 0)
        for slot in cleared:
            start = POOL_START + slot * SOUND_SIZE
            project[start:start + SOUND_SIZE] = empty
    for source, slot in pool_moves:
        start = POOL_START + slot * SOUND_SIZE
        project[start:start + SOUND_SIZE] = pool_record(template, source)
    for index, record in zip(slots, records):
        start = POOL_START + index * SOUND_SIZE
        project[start:start + SOUND_SIZE] = record
        if with_kits:
            kit = bytearray(kit_template)
            kit[4:20] = f"D05 KIT {index + 1}".encode("ascii").ljust(16, b"\0")
            kit[KIT_REF] = b"D05K\x02" + bytes((index,))
            start = SAVED_KITS + index * KIT_SIZE
            project[start:start + KIT_SIZE] = kit
            if index == 0:
                project[WORKING_KIT:WORKING_KIT + KIT_SIZE] = kit
    if kit_link is not None:
        reference = b"D05K\x02" + bytes((pool_index,))
        starts = (kit_start, WORKING_KIT) if kit_index == selected else (kit_start,)
        for start in starts:
            project[start + KIT_REF.start:start + KIT_REF.stop:KIT_REF.step] = reference
    return bytes(project)


def make_project(template, records):
    """Retain the two-patch baseline entry point."""
    if len(records) != 2 or records[0][28:301] == records[1][28:301]:
        raise ValueError("two distinct D-05 Sound payloads are required")
    project = build_project(template, records, with_kits=True)
    if any(pool_record(template, index)[12] for index in range(2, 128)):
        raise ValueError("use a template with an empty Sound Pool")
    return project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template", type=Path, help="expanded binary project template")
    parser.add_argument("sounds", nargs=2, type=Path, metavar="SOUND")
    parser.add_argument("-o", "--output", required=True, type=Path)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        project = make_project(args.template.read_bytes(), [p.read_bytes() for p in args.sounds])
        write_record(args.output, project, args.force)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
