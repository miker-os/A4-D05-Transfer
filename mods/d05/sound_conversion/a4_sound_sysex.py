"""Elektron indexed Sound messages and read-only Transfer project downloads."""

from dataclasses import dataclass
from hashlib import sha256
import os
from secrets import randbelow
import struct
import sys
from time import monotonic, sleep
import zlib
from pathlib import Path

from .a4_audition import open_a4_usb
from .afprj_export import _archive_reader
from .build_two_patch_project import pool_record, pool_references, pool_slot_occupied, valid_typed_sound

TRANSFER = b"\xf0\x00\x20\x3c\x10\x00"
STOCK = b"\xf0\x00\x20\x3c\x06\x00"


def codec():
    root = Path(os.environ.get("A4_SYSEX_ROOT", Path(__file__).resolve().parents[3] / "vendor"))
    sys.path.insert(0, str(root))
    try:
        from a4syx.core import codec as elektron
        return elektron
    except ImportError as exc:
        raise OSError("A4 SysEx requires the bundled A4 SysEx codec or A4_SYSEX_ROOT") from exc
    finally:
        sys.path.pop(0)


def sound_message(record, slot):
    if not 1 <= slot <= 128 or not valid_typed_sound(record):
        raise ValueError("Expected a typed 350-byte D-05 Sound and Pool slot 1–128")
    return codec().Message(0x53, slot - 1, record).to_bytes()


def reply(source, match, timeout=3):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        event = source.get_message()
        if event is None:
            sleep(0.005)
        else:
            message = match(bytes(event[0]))
            if message is not None:
                return message
    raise OSError("No matching reply from the A4")


def read_sound(output, source, slot):
    elektron = codec()
    output.send_message(list(elektron.Message(0x63, slot - 1, b"").to_bytes()))

    def match(raw):
        if len(raw) != 415 or not raw.startswith(STOCK + b"\x53\x01\x01") or raw[9] != slot - 1:
            return None
        message = elektron.Message.from_bytes(raw)
        if message.to_bytes() != raw:
            raise ValueError("A4 Sound reply has noncanonical bytes")
        return bytes(message.payload)

    return reply(source, match)


@dataclass(frozen=True)
class SavedPool:
    number: int
    name: str
    digest: str
    records: tuple[bytes, ...]
    occupied: frozenset[int]
    protected: frozenset[int]

    @property
    def label(self):
        return f"{self.number:03} {self.name}"

    @property
    def identity(self):
        return self.number, self.digest

    @property
    def free(self):
        return frozenset(range(128)) - self.occupied - self.protected


def inspect_project(project, number):
    references = pool_references(project)
    name = project[8:24].split(b"\0", 1)[0].decode("ascii", "replace").strip()
    return SavedPool(number, name, sha256(project).hexdigest(),
                     tuple(pool_record(project, i) for i in range(128)),
                     frozenset(i for i in range(128) if pool_slot_occupied(project, i)),
                     frozenset(slot - 1 for slot in references))


def download_project(output, source, number):
    """Use Transfer's indexed saved-project read-open, read-block and close calls."""
    elektron = codec()
    sequence = randbelow(65536)

    def exchange(command, body):
        nonlocal sequence
        sequence = (sequence + 1) & 65535
        token = sequence.to_bytes(2, "big")
        request = token + bytes((0, 0, command)) + body
        output.send_message(list(TRANSFER + elektron.enc7(request) + b"\xf7"))

        def match(raw):
            if not raw.startswith(TRANSFER) or not raw.endswith(b"\xf7"):
                return None
            data = elektron.dec7(raw[len(TRANSFER):-1])
            if len(data) < 6 or data[2:4] != token or data[4] != command | 128:
                return None
            if data[5] != 1 or TRANSFER + elektron.enc7(data) + b"\xf7" != raw:
                raise OSError(f"A4 rejected project read command {command:02X}")
            return data

        return reply(source, match)

    opened = exchange(0x54, f"/projects/{number}\0".encode("ascii") + struct.pack(">IB", 2048, 1))
    if len(opened) != 15 or opened[10:14] != struct.pack(">I", 2048):
        raise OSError("Unexpected A4 project read-open reply")
    handle = opened[6:10]
    payload = bytearray()
    try:
        for block in range(4097):
            data = exchange(0x55, handle + struct.pack(">I", block))
            if len(data) < 27 or data[6:10] != handle:
                raise OSError("Invalid A4 project block handle")
            chunk = data[27:]
            index, count, checksum = (int.from_bytes(data[i:i + 4], "big") for i in (10, 23, 19))
            if ((block and index != block) or count != len(chunk) or count > 2048
                    or zlib.crc32(chunk, 0xffffffff) != checksum or data[18] not in (0, 1)
                    or (block == 0 and chunk) or (block and not chunk)):
                raise OSError("Invalid A4 project block")
            payload.extend(chunk)
            if block and data[18] == 1:
                break
        else:
            raise OSError("A4 project exceeds the read limit")
    except (OSError, ValueError):
        try:
            exchange(0x56, handle)
        except (OSError, ValueError):
            pass
        raise
    closed = exchange(0x56, handle)
    if len(closed) != 14 or closed[6:10] != handle or int.from_bytes(closed[10:14], "big") != len(payload):
        raise OSError("A4 project read-close size mismatch")
    reader = _archive_reader()
    return reader.decode_afprj_envelope(bytes(payload)).expanded_bytes


def read_saved_pool(backend, number):
    with open_a4_usb(backend) as (output, source):
        return inspect_project(download_project(output, source, number), number)


class WorkingSlotOccupied(OSError):
    def __init__(self, slot, record):
        super().__init__(f"Working Pool {slot:03} is occupied. No Sound sent.")
        self.record = record


def send_sound(backend, project, slot, record):
    with open_a4_usb(backend) as (output, source):
        current = inspect_project(download_project(output, source, project.number), project.number)
        if current.identity != project.identity or slot - 1 not in current.free:
            return current, False
        before = read_sound(output, source, slot)
        if any(before[12:28]) or before[301:305] == b"D05!":
            raise WorkingSlotOccupied(slot, before)
        output.send_message(list(sound_message(record, slot)))
        try:
            stored = read_sound(output, source, slot)
        except (backend.RtMidiError, OSError, ValueError) as exc:
            raise OSError(f"Pool {slot:03} write unverified · {exc}") from exc
        if stored != record:
            raise OSError(f"Pool {slot:03} write unverified · Readback bytes differ")
        return current, True
