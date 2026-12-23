"""Preview a typed D-05 Sound through the A4 mod over USB."""

import re
from contextlib import ExitStack, contextmanager
from secrets import randbelow
from time import monotonic, sleep

from .d05_to_a4 import sound_record


PREFIX = b"\xf0\x7dD05\x01"
LOAD, ACK, PREVIEW_DIN = 1, 2, 3
STATUS = {1: "Firmware rejected the Sound · Invalid request or typed Sound",
          2: "Load a Kit on the Analog Four · Kit unavailable or Project/Kit changed",
          3: "Analog Four transfer busy"}


def frame(command, token, body):
    payload = bytes((command, token >> 7, token & 127)) + body
    return PREFIX + payload + bytes((-(PREFIX[-1] + sum(payload)) & 127, 0xf7))


def pack_record(record):
    packed = bytearray()
    for offset in range(0, len(record), 7):
        group = record[offset:offset + 7]
        packed.append(sum((value >> 7) << i for i, value in enumerate(group)))
        packed.extend(value & 127 for value in group)
    return bytes(packed)


def encode_sound(record, token, *, command=LOAD):
    return frame(command, token, pack_record(record))


def reply_body(message, command, token):
    header = PREFIX + bytes((command, token >> 7, token & 127))
    if len(message) < len(header) + 2 or not message.startswith(header) or message[-1] != 0xf7:
        return None
    if any(value >= 128 for value in message[5:-1]) or sum(message[5:-1]) & 127:
        return None
    return message[len(header):-2]


def ack_status(message, token):
    body = reply_body(message, ACK, token)
    return body[0] if body is not None and len(body) == 1 else None


def a4_ports(ports):
    return [(index, name) for index, name in enumerate(ports)
            if re.fullmatch(r"(?:Elektron\s+)?Analog Four(?: MK(?:I|II|1|2))?", name, re.I)]


def a4_port(midi, selected=None):
    matches = a4_ports(midi.get_ports())
    if selected is not None:
        matches = [(index, name) for index, name in matches if name == selected]
        if not matches:
            raise OSError(f"Selected Analog Four USB port is unavailable · {selected}")
    if not matches:
        raise OSError("Connect the Analog Four by USB")
    if len(matches) != 1:
        raise OSError("Multiple Analog Four ports found. Connect one")
    return matches[0]


@contextmanager
def open_a4_usb(backend, selected=None):
    output, source = backend.MidiOut(), backend.MidiIn()
    out_port, out_name = a4_port(output, selected)
    in_port, in_name = a4_port(source, selected)
    if out_name != in_name:
        raise OSError("Analog Four USB input and output names differ")
    with ExitStack() as ports:
        source.ignore_types(sysex=False)
        source.open_port(in_port)
        ports.callback(source.close_port)
        output.open_port(out_port)
        ports.callback(output.close_port)
        yield output, source


def load_working_cv(backend, patch, timeout=1.0, *, port=None):
    return send_preview(backend, patch, LOAD, timeout, port)


def preview_midi_out(backend, patch, timeout=1.0, *, port=None):
    return send_preview(backend, patch, PREVIEW_DIN, timeout, port)


def send_preview(backend, patch, command, timeout, port):
    record, sound_name = sound_record(patch)
    token = randbelow(1 << 14)
    with open_a4_usb(backend, port) as (output, source):
        output.send_message(list(encode_sound(record, token, command=command)))

        deadline = monotonic() + timeout
        while monotonic() < deadline:
            event = source.get_message()
            if event is None:
                sleep(0.005)
                continue
            status = ack_status(bytes(event[0]), token)
            if status == 0:
                return sound_name
            if status is not None:
                raise OSError(STATUS.get(status, f"Unexpected firmware status {status}"))
    if command == PREVIEW_DIN:
        raise OSError("Preview could not be confirmed · Check A4 USB MIDI. Newer firmware may be required.")
    raise OSError("No reply. Check firmware support and the Analog Four USB MIDI settings")
