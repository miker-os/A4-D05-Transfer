"""SysEx envelope + Elektron 7-bit codec for the Analog Four.

Message layout (all verified on OS 1.56 dumps):
  F0 00 20 3C | dev(06=A4) | 00 | type | ver(01 01) | index | <7-bit body> | chk_hi chk_lo | len_hi len_lo | F7
  checksum = sum(body bytes) & 0x3FFF, stored as two 7-bit bytes
  length   = len(body) + 5  (== total message length - 10), stored as two 7-bit bytes
Body = groups of 8 bytes: 1 MSB byte + 7 data bytes. MSB byte bit (7-p) is bit 7 of data byte p (p=1..7).
"""
from __future__ import annotations

MFR = b'\x00\x20\x3c'
TYPE_KIT, TYPE_SOUND, TYPE_PATTERN, TYPE_SONG, TYPE_GLOBAL, TYPE_UNK57 = 0x52, 0x53, 0x54, 0x55, 0x56, 0x57
# Type meanings are inferred from counts/sizes (kit/sound confirmed by content; the others are NOT confirmed).

def dec7(body: bytes) -> bytes:
    out = bytearray()
    for g in range(0, len(body), 8):
        grp = body[g:g + 8]
        m = grp[0]
        for p, v in enumerate(grp[1:], 1):
            out.append(v | (((m >> (7 - p)) & 1) << 7))
    return bytes(out)

def enc7(data: bytes) -> bytes:
    out = bytearray()
    for g in range(0, len(data), 7):
        grp = data[g:g + 7]
        m = 0
        for p, v in enumerate(grp, 1):
            m |= (v >> 7) << (7 - p)
        out.append(m)
        out.extend(v & 0x7f for v in grp)
    return bytes(out)

def split_messages(blob: bytes) -> list[bytes]:
    out, i = [], 0
    while i < len(blob):
        if blob[i] != 0xF0:
            raise ValueError(f'expected F0 at {i}')
        j = blob.index(0xF7, i)
        out.append(blob[i:j + 1])
        i = j + 1
    return out

class Message:
    """One Elektron SysEx object with its decoded (8-bit) payload."""
    def __init__(self, typ: int, index: int, payload: bytes, dev: int = 6, ver: bytes = b'\x01\x01', flag: int = 0):
        self.typ, self.index, self.payload = typ, index, bytearray(payload)
        self.dev, self.ver, self.flag = dev, bytes(ver), flag

    @classmethod
    def from_bytes(cls, m: bytes) -> 'Message':
        if m[0] != 0xF0 or m[-1] != 0xF7 or m[1:4] != MFR:
            raise ValueError('not an Elektron SysEx message')
        body = m[10:-5]
        if sum(body) & 0x3FFF != ((m[-5] << 7) | m[-4]):
            raise ValueError('bad checksum')
        if ((m[-3] << 7) | m[-2]) != len(m) - 10:
            raise ValueError('bad length field')
        return cls(m[6], m[9], dec7(body), dev=m[4], ver=m[7:9], flag=m[5])

    def to_bytes(self) -> bytes:
        body = enc7(bytes(self.payload))
        s, n = sum(body) & 0x3FFF, len(body) + 5
        return (b'\xf0' + MFR + bytes([self.dev, self.flag, self.typ]) + self.ver + bytes([self.index]) + body
                + bytes([s >> 7, s & 0x7F, n >> 7, n & 0x7F, 0xF7]))
