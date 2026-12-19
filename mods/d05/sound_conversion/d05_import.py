#!/usr/bin/env python3
"""Import D-05/D-50 DT1 patches or 64-patch banks from disk."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import zlib

# Share addressing, SysEx framing and checksum validation with the existing parser.
parser_root = Path(os.environ.get("D05_PARSER_ROOT", Path(__file__).resolve().parents[3] / "vendor"))
sys.path.insert(0, str(parser_root))
from d05_sysex import SysExError, iter_frames, roland_checksum

PATCH_SIZE = 448
BANK_START = 0x8000
BANK_PATCH_COUNT = 64
REVERB_SIZE = 376
REVERB_COUNT = 16
PACKED_BASE = 291
REVERB_INDEX = 384 + 0x1e
NAME_ALPHABET = " ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz1234567890-"
TONE_NAME_SIZE = 10
PATCH_NAME_OFFSET = 6 * 64
PATCH_NAME_SIZE = 18
EXT_STARTS = (54, 54, 48, 54, 54, 48, 40)
NAME_STARTS = (0, 0, TONE_NAME_SIZE, 0, 0, TONE_NAME_SIZE, 0)
RETAINED = tuple(block * 64 + i for block, stop in enumerate(EXT_STARTS)
                 for i in range(NAME_STARTS[block], stop))
EXTENSIONS = tuple(block * 64 + i for block, start in enumerate(EXT_STARTS)
                   for i in range(start, 64))


def pack_patch(patch: bytes) -> bytes:
    if len(patch) != PATCH_SIZE or any(value >= 128 for value in patch):
        raise ValueError("expected a 448-byte patch of 7-bit values")
    packed = sum(patch[offset] << (7 * i) for i, offset in enumerate(RETAINED))
    pairs = bytes(value for i, offset in enumerate(EXTENSIONS) if patch[offset]
                  for value in (i, patch[offset]))
    return packed.to_bytes(PACKED_BASE, "little") + bytes([len(pairs) // 2]) + pairs


def unpack_patch(payload: bytes) -> bytes:
    if not PACKED_BASE + 1 <= len(payload) <= PACKED_BASE + 1 + 2 * len(EXTENSIONS):
        raise ValueError("unexpected Sound payload length")
    count, pairs = payload[PACKED_BASE], payload[PACKED_BASE + 1:]
    if len(pairs) != 2 * count or payload[PACKED_BASE - 1] & 0xf0:
        raise ValueError("invalid Sound payload padding or extension count")
    packed = int.from_bytes(payload[:PACKED_BASE], "little")
    patch = bytearray(PATCH_SIZE)
    for i, offset in enumerate(RETAINED):
        patch[offset] = (packed >> (7 * i)) & 127
    previous = -1
    for index, value in zip(pairs[::2], pairs[1::2]):
        if not previous < index < len(EXTENSIONS) or not 0 < value < 128:
            raise ValueError("invalid or unsorted Sound extension pair")
        patch[EXTENSIONS[index]] = value
        previous = index
    return bytes(patch)


def patch_name(patch: bytes) -> str:
    return "".join(NAME_ALPHABET[byte] if byte < len(NAME_ALPHABET) else "?"
                   for byte in patch[PATCH_NAME_OFFSET:PATCH_NAME_OFFSET + PATCH_NAME_SIZE]).rstrip(" ")


def patch_sound_key(patch: bytes) -> bytes:
    """Compare decoded Roland patches without the two tone names and patch name."""
    upper_common, lower_common = 2 * 64, 5 * 64
    return (patch[:upper_common]
            + patch[upper_common + TONE_NAME_SIZE:lower_common]
            + patch[lower_common + TONE_NAME_SIZE:PATCH_NAME_OFFSET]
            + patch[PATCH_NAME_OFFSET + PATCH_NAME_SIZE:])


def read_patches(raw: bytes, *, strict=False) -> tuple[list[bytes], list[bytes], int]:
    frames = [message for _, _, message in iter_frames(raw, strict=strict)]
    if not frames or any(frame.command != 0x12 or len(frame.data) > 256 for frame in frames):
        raise SysExError("expected only DT1 writes with one to 256 data bytes each")
    if len({frame.device_id for frame in frames}) != 1:
        raise SysExError("mixed Roland device IDs")
    frames.sort(key=lambda frame: frame.address_value)
    start = frames[0].address_value
    addressed = bytearray()
    for frame in frames:
        if frame.address_value != start + len(addressed):
            raise SysExError("DT1 data contains a gap or an overlap")
        addressed.extend(frame.data)
    length = len(addressed)
    bank_patch_bytes = PATCH_SIZE * BANK_PATCH_COUNT
    if length == PATCH_SIZE and (
        start == 0 or (BANK_START <= start < BANK_START + bank_patch_bytes
                       and (start - BANK_START) % PATCH_SIZE == 0)
    ):
        return [bytes(addressed)], [], start
    if start != BANK_START or length not in (
        bank_patch_bytes, bank_patch_bytes + REVERB_COUNT * REVERB_SIZE
    ):
        raise SysExError("expected a complete single patch or a 64-patch memory bank")
    patches = [bytes(addressed[i:i + PATCH_SIZE])
               for i in range(0, bank_patch_bytes, PATCH_SIZE)]
    reverbs = [bytes(addressed[i:i + REVERB_SIZE])
               for i in range(bank_patch_bytes, length, REVERB_SIZE)]
    if any(byte > 15 for reverb in reverbs for byte in reverb):
        raise SysExError("reverb block contains a non-nibble value")
    return patches, reverbs, start


def make_dt1(patch: bytes) -> bytes:
    frames = []
    for address in range(0, PATCH_SIZE, 256):
        body = bytes((0, address >> 7, address & 127)) + patch[address:address + 256]
        frames.append(b"\xf0\x41\x00\x14\x12" + body + bytes((roland_checksum(body), 0xf7)))
    return b"".join(frames)


def pool_record(payload: bytes, slot: int) -> bytes:
    return (b"D05S" + bytes((2, slot - 1)) + len(payload).to_bytes(2, "big")
            + zlib.crc32(payload).to_bytes(4, "big") + payload)


def describe(patch: bytes, reverbs: list[bytes], payload: bytes, ordinal: int) -> dict:
    reverb_type = patch[REVERB_INDEX] + 1
    custom = None
    if 17 <= reverb_type <= 32:
        digest = hashlib.sha256(reverbs[reverb_type - 17]).hexdigest() if reverbs else None
        custom = {"type": reverb_type, "definition_sha256": digest}
    return {
        "patch": ordinal,
        "name": patch_name(patch),
        "packed_bytes": len(payload),
        "extension_bytes": payload[PACKED_BASE],
        "reverb_type": reverb_type,
        "custom_reverb": custom,
    }


def init_header(patch: bytes) -> str:
    rows = ["    " + ", ".join(f"0x{value:02x}" for value in patch[i:i + 16]) + ","
            for i in range(0, len(patch), 16)]
    return "\n".join([
        "/* Generated by d05_import.py from d05_sysex/INIT.syx. */",
        "#ifndef D05_INIT_H", "#define D05_INIT_H", "",
        '#include "d05_map.h"', "",
        "static const uint8_t d05_init_patch[D05_PATCH_SIZE] = {",
        *rows, "};", "", "#endif", "",
    ])


def import_sources(args: argparse.Namespace) -> list[dict]:
    loaded = [(source, *read_patches(source.read_bytes())) for source in args.source]
    if args.init_header and (len(loaded) != 1 or len(loaded[0][1]) != 1 or loaded[0][3]):
        raise ValueError("--init-header requires a single temporary-area patch")
    if args.patch is not None and (len(loaded) != 1 or not 1 <= args.patch <= len(loaded[0][1])):
        raise ValueError("--patch requires one input and a patch number in its range")
    if args.pool_slot is not None and (
        args.output_dir is None or len(loaded) != 1 or (args.patch is None and len(loaded[0][1]) != 1)
    ):
        raise ValueError("--pool-slot requires one selected patch and --output-dir")

    if args.output_dir:
        if len({source.stem for source in args.source}) != len(args.source):
            raise ValueError("input names must be distinct when writing patch files")
        args.output_dir.mkdir(parents=True, exist_ok=True)

    report = []
    for source, patches, reverbs, start in loaded:
        records = []
        for ordinal, patch in enumerate(patches, start=1):
            if args.patch is not None and ordinal != args.patch:
                continue
            payload = pack_patch(patch)
            decoded = unpack_patch(payload)
            # Validate the full patch, allowing only the agreed name omissions.
            expected = bytearray(patch)
            expected[128:138] = expected[320:330] = bytes(10)
            if decoded != expected:
                raise ValueError(f"{source} patch {ordinal} failed the Sound round trip")
            records.append(describe(patch, reverbs, payload, ordinal))
            if args.output_dir:
                base = f"{source.stem}-{ordinal:02d}"
                (args.output_dir / f"{base}.packed").write_bytes(payload)
                (args.output_dir / f"{base}.bin").write_bytes(decoded)
                (args.output_dir / f"{base}.syx").write_bytes(make_dt1(decoded))
                if args.pool_slot is not None:
                    (args.output_dir / f"{base}.d05").write_bytes(pool_record(payload, args.pool_slot))
        report.append({"source": str(source), "dt1_start": start,
                       "bank_reverb_definitions": len(reverbs), "patches": records})

    if args.init_header:
        args.init_header.write_text(init_header(loaded[0][1][0]))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="+")
    parser.add_argument("--patch", type=int, metavar="NUMBER", help="select one patch from one input")
    parser.add_argument("--output-dir", type=Path, help="write packed, decoded and temporary DT1 files")
    parser.add_argument("--pool-slot", type=int, choices=(1, 2), help="also write one framed pool record")
    parser.add_argument("--init-header", type=Path, help="generate the full firmware INIT patch header")
    args = parser.parse_args()
    try:
        report = import_sources(args)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
