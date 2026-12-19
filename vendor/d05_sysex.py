"""Parse Roland D-05 / D-50 compatible System Exclusive messages.

Protocol: Roland D-05 Parameter Guide, MIDI Implementation, section 3.
https://static.roland.com/assets/media/pdf/D-05_ParameterGuide_eng02_W.pdf
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path


COMMANDS = {
    0x11: "RQ1", 0x12: "DT1", 0x40: "WSD", 0x41: "RQD",
    0x42: "DAT", 0x43: "ACK", 0x45: "EOD", 0x4E: "ERR", 0x4F: "RJC",
}
REQUESTS = {0x11, 0x40, 0x41}
DATA = {0x12, 0x42}
CONTROLS = {0x43, 0x45, 0x4E, 0x4F}
PATCH_SIZE = 448
BANK_START = 2 << 14
CHARACTERS = " ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz1234567890-"


def patch_name(raw):
    return "".join(CHARACTERS[value] if value < len(CHARACTERS) else "?"
                   for value in raw[384:402]).rstrip()


class SysExError(ValueError):
    """Malformed or unsupported D-05 SysEx message."""


class UnsupportedSysEx(SysExError):
    """SysEx outside the supported Roland protocol."""


def roland_checksum(values: bytes) -> int:
    """Checksum that makes the low seven bits of the sum zero."""
    return (-sum(values)) & 0x7F


def base128_value(data: bytes) -> int:
    value = 0
    for byte in data:
        if byte > 0x7F:
            raise SysExError("address/size contains a status byte")
        value = (value << 7) | byte
    return value


@dataclass(frozen=True)
class Message:
    device_id: int
    command: int
    address: tuple[int, int, int] | None = None
    size: tuple[int, int, int] | None = None
    data: bytes = b""
    checksum: int | None = None

    @property
    def name(self) -> str:
        return COMMANDS[self.command]

    @property
    def address_value(self) -> int | None:
        return base128_value(bytes(self.address)) if self.address else None

    @property
    def size_value(self) -> int | None:
        return base128_value(bytes(self.size)) if self.size else None

    def to_dict(self) -> dict:
        result = asdict(self)
        result.update(name=self.name, address_value=self.address_value,
                      size_value=self.size_value, data=self.data.hex(" ").upper())
        return result


def parse_message(raw: bytes | bytearray) -> Message:
    """Parse one complete F0...F7 message, rejecting invalid checksums."""
    raw = bytes(raw)
    if len(raw) < 6 or raw[0] != 0xF0 or raw[-1] != 0xF7:
        raise SysExError("expected a complete F0...F7 SysEx message")
    if any(byte > 0x7F for byte in raw[1:-1]):
        raise SysExError("status byte inside SysEx body")
    if raw[1] != 0x41 or raw[3] != 0x14:
        raise UnsupportedSysEx("not a Roland D-05/D-50 compatible message")
    device, command = raw[2], raw[4]
    if device > 0x1F:
        raise SysExError("device ID outside documented 00-1F range")
    if command not in COMMANDS:
        raise UnsupportedSysEx(f"unknown D-05 command {command:02X}")
    body = raw[5:-1]
    if command in CONTROLS:
        if body:
            raise SysExError(f"{COMMANDS[command]} must have no body")
        return Message(device, command)
    if len(body) < 5:
        raise SysExError("addressed message is too short")
    address = tuple(body[:3])
    payload, checksum = body[3:-1], body[-1]
    if command in REQUESTS:
        if len(payload) != 3:
            raise SysExError(f"{COMMANDS[command]} requires a three-byte size")
        size = tuple(payload)
        data = b""
    else:
        if not payload:
            raise SysExError(f"{COMMANDS[command]} requires data")
        size = None
        data = payload
    expected = roland_checksum(body[:-1])
    if checksum != expected:
        raise SysExError(f"checksum {checksum:02X}, expected {expected:02X}")
    return Message(device, command, address, size, data, checksum)


def iter_frames(raw: bytes | bytearray, *, strict=False):
    """Yield byte offsets and parsed messages from a raw MIDI stream."""
    frame = None
    for offset, byte in enumerate(raw):
        if byte == 0xF0:
            if frame is not None:
                raise SysExError(f"nested F0 at offset {offset}")
            start = offset
            frame = bytearray([byte])
        elif frame is not None:
            if byte >= 0xF8:  # realtime may appear between SysEx data bytes
                continue
            frame.append(byte)
            if byte == 0xF7:
                yield start, offset + 1, parse_message(frame)
                frame = None
            elif byte > 0x7F:
                raise SysExError(f"status byte inside SysEx at offset {offset}")
        elif strict and byte < 0xF8:
            raise SysExError(f"unexpected byte outside SysEx at offset {offset}")
    if frame is not None:
        raise SysExError("unterminated SysEx message")


def parse_stream(raw: bytes | bytearray) -> list[Message]:
    """Parse concatenated SysEx; ignore other MIDI bytes and realtime status."""
    return [message for _, _, message in iter_frames(raw)]


def parse_hex(text: str) -> list[Message]:
    """Parse hexadecimal bytes separated by whitespace, commas, or colons."""
    tokens = re.split(r"[\s,:]+", text.strip())
    try:
        raw = bytes(int(token.removeprefix("0x"), 16) for token in tokens if token)
    except ValueError as exc:
        raise SysExError("invalid hexadecimal byte") from exc
    return parse_stream(raw)


def main() -> None:
    parser = argparse.ArgumentParser(description="Decode Roland D-05 SysEx")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", type=Path, help="binary .syx file")
    source.add_argument("--hex", help="space-separated hexadecimal MIDI bytes")
    args = parser.parse_args()
    try:
        messages = parse_stream(args.file.read_bytes()) if args.file else parse_hex(args.hex)
    except (SysExError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps([message.to_dict() for message in messages], indent=2))


if __name__ == "__main__":
    main()
