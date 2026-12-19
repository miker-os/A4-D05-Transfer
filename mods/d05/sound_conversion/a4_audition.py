"""Send a typed D-05 Sound to the A4 mod's volatile CV audition command."""

import re
from contextlib import ExitStack, contextmanager
from secrets import randbelow
from time import monotonic, sleep

from .d05_to_a4 import sound_record


PREFIX = b"\xf0\x7dD05\x01"
LOAD, ACK = 1, 2
STATUS = {1: "Firmware rejected the Sound", 2: "Load a Kit on the Analog Four",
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


def encode_sound(record, token):
    return frame(LOAD, token, pack_record(record))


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


def a4_port(midi):
    matches = [(index, name) for index, name in enumerate(midi.get_ports())
               if re.fullmatch(r"(?:Elektron\s+)?Analog Four(?: MK(?:I|II|1|2))?", name, re.I)]
    if not matches:
        raise OSError("Connect the Analog Four by USB")
    if len(matches) != 1:
        raise OSError("Multiple Analog Four ports found. Connect one")
    return matches[0]


@contextmanager
def open_a4_usb(backend):
    output, source = backend.MidiOut(), backend.MidiIn()
    out_port, out_name = a4_port(output)
    in_port, in_name = a4_port(source)
    if out_name != in_name:
        raise OSError("Analog Four USB input and output names differ")
    with ExitStack() as ports:
        source.ignore_types(sysex=False)
        source.open_port(in_port)
        ports.callback(source.close_port)
        output.open_port(out_port)
        ports.callback(output.close_port)
        yield output, source


def load_working_cv(backend, patch, timeout=1.0):
    record, sound_name = sound_record(patch)
    token = randbelow(1 << 14)
    with open_a4_usb(backend) as (output, source):
        output.send_message(list(encode_sound(record, token)))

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
    raise OSError("No reply. Check firmware support and the Analog Four USB MIDI settings")
