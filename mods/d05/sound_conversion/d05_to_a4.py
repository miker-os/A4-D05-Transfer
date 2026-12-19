#!/usr/bin/env python3
"""Convert one Roland D-05/D-50 DT1 patch to a typed A4 CV Sound record."""

import argparse
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import zlib

from .d05_import import EXTENSIONS, NAME_ALPHABET, REVERB_INDEX, patch_name, read_patches


# Per-block field ranges from d05_codec.c's compact codec.
COMPACT_FIELDS = ((0, 54), (0, 54), (10, 48), (0, 54), (0, 54), (10, 48), (18, 37))
COMPACT_OFFSETS = tuple(block * 64 + offset
                        for block, (start, end) in enumerate(COMPACT_FIELDS)
                        for offset in range(start, end))


def sound_record(patch: bytes) -> tuple[bytes, str]:
    name = "".join(NAME_ALPHABET[code] if code < len(NAME_ALPHABET) else " "
                   for code in patch[384:399]).upper().rstrip(" ") or "D05"
    bits = sum(patch[offset] << (7 * i) for i, offset in enumerate(COMPACT_OFFSETS))
    payload = bits.to_bytes(273, "little")
    record = (bytes.fromhex("beefbaba0000000600000000") + name.encode("ascii").ljust(16, b"\0")
              + payload + b"D05!" + zlib.crc32(payload).to_bytes(4, "big") + bytes(37)
              + bytes.fromhex("babeface"))
    return record, name


def write_record(output: Path, record: bytes, force: bool) -> None:
    # Publish a complete record and let the filesystem enforce no-clobber.
    with NamedTemporaryFile(dir=output.parent, delete=False) as temporary:
        pending = Path(temporary.name)
        try:
            temporary.write(record)
            temporary.close()
            if force:
                pending.replace(output)
            else:
                os.link(pending, output)
        except FileExistsError as exc:
            raise ValueError(f"{output} already exists. Use --force to overwrite it.") from exc
        finally:
            pending.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Roland DT1 .syx file")
    parser.add_argument("--patch", type=int, metavar="N", help="1-based patch number, required for a bank")
    parser.add_argument("-o", "--output", type=Path, required=True, help="output Sound record")
    parser.add_argument("--force", action="store_true", help="overwrite an existing output")
    args = parser.parse_args()
    try:
        patches, reverbs, _ = read_patches(args.source.read_bytes())
        ordinal = args.patch
        if ordinal is None and len(patches) == 1:
            ordinal = 1
        if ordinal is None or not 1 <= ordinal <= len(patches):
            raise ValueError(f"select a patch with --patch N (1–{len(patches)})")
        patch = patches[ordinal - 1]
        record, name = sound_record(patch)
        write_record(args.output, record, args.force)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    source_name = patch_name(patch)
    print(f"Source patch {ordinal}: {source_name!r}")
    print(f"A4 Sound name: {name!r}")
    if source_name != name:
        print("Roland patch name is rebuilt from the A4 Sound name on recall.")
    print("Omitted: upper and lower tone names, reset to spaces on recall.")
    changed_extensions = sum(bool(patch[offset]) for offset in EXTENSIONS)
    print(f"Reset on recall: Extension bytes to zero ({changed_extensions} nonzero in source).")
    print(f"Reset on recall: TXCH to BASE, RXCH and TXPC to OFF "
          f"(source raw values {patch[421]}, {patch[422]}, {patch[423]}).")
    reverb_type = patch[REVERB_INDEX] + 1
    if 17 <= reverb_type <= 32:
        print(f"Custom reverb {reverb_type}: the Sound retains the type. "
              "Recall depends on the corresponding definition on the Roland.")
        if reverbs:
            digest = hashlib.sha256(reverbs[reverb_type - 17]).hexdigest()
            print(f"Definition omitted from the Sound (bank definition SHA-256 {digest}).")
        else:
            print("The input contains no definition.")
    else:
        print("Custom reverb dependency: none.")


if __name__ == "__main__":
    main()
