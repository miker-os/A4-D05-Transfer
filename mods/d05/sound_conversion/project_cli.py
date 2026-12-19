#!/usr/bin/env python3
"""Update a version-23 Analog Four project or build a Pool-only D-05 library."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from .afprj_export import clean_archive, create_archive, read_archive
from .build_bank_project import conversion_details, write_bundle
from .build_two_patch_project import (
    KIT_SIZE, POOL_CAPACITY, SAVED_KITS, build_project,
    kit_reference, pool_references, pool_slot_occupied, selected_kit,
)
from .d05_import import BANK_PATCH_COUNT, read_patches
from .d05_to_a4 import sound_record


def read_project(path):
    if path.suffix.lower() == ".afprj":
        return read_archive(path).envelope.expanded_bytes
    return path.read_bytes()


def read_source(path):
    data = path.read_bytes()
    try:
        patches, reverbs, _ = read_patches(data, strict=True)
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    return patches, reverbs, sha256(data).hexdigest()


def parse_picks(values):
    for path, number in values:
        try:
            ordinal = int(number)
        except ValueError as exc:
            raise ValueError(f"{path}: expected an integer patch number, got {number!r}") from exc
        yield Path(path).resolve(), ordinal


def convert_project(mode, path, *, picks=(), bank=None, link_kit=None, puts=(), moves=(), deletes=(), stored=()):
    """Return a fully validated native project and its JSON preview."""
    path = path.absolute()
    template = read_project(path)
    active = selected_kit(template)
    free = [i for i in range(POOL_CAPACITY) if not pool_slot_occupied(template, i)]
    if mode == "new-library" and len(free) != POOL_CAPACITY:
        raise ValueError("a library template must have an empty Sound Pool")

    sources = {}
    if bank is not None:
        bank = bank.resolve()
        sources[bank] = read_source(bank)
        if len(sources[bank][0]) != BANK_PATCH_COUNT:
            raise ValueError(f"{bank}: --bank requires a complete 64-patch bank")
        picks = [(bank, i) for i in range(1, BANK_PATCH_COUNT + 1)]
    explicit = bool(puts or moves or deletes or stored)
    if explicit and (picks or bank is not None):
        raise ValueError("Use explicit Pool edits or automatic allocation, not both")
    if not picks and not explicit:
        raise ValueError("select at least one patch")
    if len(picks) > len(free):
        raise ValueError(f"Sound Pool has {len(free)} free slots; {len(picks)} Sounds requested")
    if not explicit:
        protected = pool_references(template)
        slots = [slot for slot in free if slot + 1 not in protected][:len(picks)]
        if len(slots) != len(picks):
            raise ValueError("Insufficient unreferenced free Pool slots")
    else:
        slots = [slot - 1 for slot, _, _ in puts]
        picks = [(source, ordinal) for _, source, ordinal in puts]

    kit_link = None
    assignment = None
    if link_kit is not None:
        kit, selection = link_kit
        if not 1 <= kit <= 128 or not 1 <= selection <= len(slots):
            raise ValueError(f"--link-kit requires a Kit in 1–128 and a selection row in 1–{len(slots)}")
        kit_link = (kit - 1, slots[selection - 1])

    records = []
    rows = []
    for row, ((source, ordinal), slot) in enumerate(zip(picks, slots), 1):
        if source not in sources:
            sources[source] = read_source(source)
        patches, reverbs, source_hash = sources[source]
        if not 1 <= ordinal <= len(patches):
            raise ValueError(f"{source}: patch {ordinal} is outside 1–{len(patches)}")
        patch = patches[ordinal - 1]
        record, name = sound_record(patch)
        original, custom, warnings = conversion_details(patch, name, reverbs)
        records.append(record)
        rows.append({
            "selection": row, "source": str(source), "source_sha256": source_hash,
            "source_patch": ordinal, "original_name": original, "exported_name": name,
            "pool_slot": slot + 1, "sound_sha256": sha256(record).hexdigest(),
            "custom_reverb": custom, "warnings": warnings,
        })

    stored_rows = []
    for slot, record in stored:
        slots.append(slot - 1)
        records.append(record)
        name = record[12:28].split(b"\0", 1)[0].decode("ascii", "replace")
        stored_rows.append({"pool_slot": slot, "name": name, "sound_sha256": sha256(record).hexdigest()})

    project = build_project(template, records, with_kits=False, pool_slots=slots, kit_link=kit_link,
                            overwrite=explicit, pool_moves=[(a - 1, b - 1) for a, b in moves],
                            pool_deletes=[slot - 1 for slot in deletes])
    for row, slot in zip(rows, slots):
        if pool_slot_occupied(template, slot):
            row["overwrites_pool_sound"] = True
    if kit_link is not None:
        start = SAVED_KITS + kit_link[0] * KIT_SIZE
        reference = kit_reference(template, start)
        assignment = {
            "kit_slot": kit, "kit_name": template[start + 4:start + 20].split(b"\0", 1)[0].decode("ascii", "replace"),
            "track": "CV", "selection": selection, "pool_slot": kit_link[1] + 1,
            "updates_working_kit": kit_link[0] == active,
            "previous_pool_slot": reference[5] + 1 if reference[:5] == b"D05K\x02" and reference[5] < 128 else None,
        }
    return project, {
        "schema_version": 1, "mode": mode, "input_project": str(path),
        "input_project_sha256": sha256(template).hexdigest(), "project_sha256": sha256(project).hexdigest(),
        "pool_capacity": POOL_CAPACITY, "free_slots_before": len(free), "free_slots_after": sum(not pool_slot_occupied(project, i) for i in range(POOL_CAPACITY)),
        "kit_assignment": assignment, "patches": rows,
        "stored_sounds": stored_rows,
        "pool_moves": [list(move) for move in moves], "pool_deletes": list(deletes),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    update = commands.add_parser("update-project", help="add Sounds to an existing project")
    update.add_argument("project", type=Path, help="version-23 .afprj or expanded project.bin")
    update.add_argument("--link-kit", nargs=2, type=int, metavar=("KIT", "SELECTION"),
                        help="link an existing saved Kit's CV track to a 1-based selection row")
    library = commands.add_parser("new-library", help="build a Pool-only library")
    library.add_argument("--template", type=Path, default=clean_archive(),
                         help="empty-Pool .afprj or expanded project.bin (default: bundled CLEAN.afprj)")
    for command in (update, library):
        command.add_argument("--put", nargs=3, action="append", metavar=("SLOT", "SOURCE", "PATCH"))
        command.add_argument("--put-record", nargs=2, action="append", metavar=("SLOT", "HEX"))
        command.add_argument("--move", nargs=2, type=int, action="append", metavar=("FROM", "TO"))
        command.add_argument("--delete-slot", type=int, action="append")
        selection = command.add_mutually_exclusive_group()
        selection.add_argument("--pick", nargs=2, action="append", metavar=("SOURCE", "PATCH"),
                               help="select a 1-based patch from a .syx file; repeat in desired order")
        if command is library:
            selection.add_argument("--bank", type=Path, help="select all 64 patches from one .syx bank")
        result = command.add_mutually_exclusive_group(required=True)
        result.add_argument("--preview", action="store_true", help="print the JSON manifest without writing files")
        result.add_argument("-o", "--output", type=Path, help="write project.bin, manifest.json and .afprj to a new directory")
    args = parser.parse_args()
    try:
        is_update = args.mode == "update-project"
        source = args.project if is_update else args.template
        project, manifest = convert_project(
            args.mode, source,
            picks=list(parse_picks(args.pick or ())), bank=getattr(args, "bank", None),
            link_kit=getattr(args, "link_kit", None),
            puts=[(int(slot), Path(path).resolve(), int(number)) for slot, path, number in args.put or ()],
            moves=args.move or (), deletes=args.delete_slot or (),
            stored=[(int(slot), bytes.fromhex(record)) for slot, record in args.put_record or ()],
        )
        if args.output is not None:
            archive_name = f"{source.stem}.afprj" if is_update else "CLEAN.afprj"
            reference = source if source.suffix.lower() == ".afprj" else clean_archive()
            archive = create_archive(archive_name, project, reference)
            write_bundle(args.output, project, manifest, archive=(archive_name, archive))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
