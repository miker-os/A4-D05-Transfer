"""Write the Analog Four Transfer archive around a native project image."""

import ctypes
import ctypes.util
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import zipfile
import zlib


BLOCK_SIZE = 32768


def _browser_root():
    bundled = Path(__file__).resolve().parents[3] / "vendor"
    return Path(os.environ.get("A4_BROWSER_ROOT", bundled)).resolve()


def clean_archive():
    path = _browser_root() / "afprj" / "CLEAN.afprj"
    legacy = path.with_name("CLEAH.afprj")
    return legacy if not path.is_file() and legacy.is_file() else path


def _archive_reader():
    sys.path.insert(0, str(_browser_root()))
    try:
        from a4_browser import afprj_archive
    except ModuleNotFoundError as exc:
        if exc.name != "a4_browser":
            raise
        raise ValueError(".afprj support requires the bundled A4_browser reader or A4_BROWSER_ROOT") from exc
    finally:
        sys.path.pop(0)
    return afprj_archive


def read_archive(path):
    return _archive_reader().load_afprj(path, decode_records=False)


def _encode_payload(project, envelope):
    if len(project) != envelope.header.expanded_length:
        raise ValueError("project size differs from AFPRJ reference")
    library = ctypes.util.find_library("lz4")
    if not library:
        raise ValueError("writing .afprj requires the LZ4 shared library")
    lz4 = ctypes.CDLL(library)
    compress = lz4.LZ4_compress_default
    compress.argtypes = (ctypes.c_char_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int)
    compress.restype = ctypes.c_int
    bound = lz4.LZ4_compressBound
    bound.argtypes = (ctypes.c_int,)
    bound.restype = ctypes.c_int
    target = ctypes.create_string_buffer(bound(BLOCK_SIZE))

    body = bytearray()
    for offset in range(0, len(project), BLOCK_SIZE):
        block = project[offset:offset + BLOCK_SIZE]
        size = compress(block, target, len(block), len(target))
        if size <= 0:
            raise ValueError(f"LZ4 failed to compress project block at offset {offset}")
        body.extend(size.to_bytes(4, "big"))
        body.extend(target[:size])
    body.extend(bytes(4))  # Zero-length block ends the stored body.
    crc = zlib.crc32(body, 0xffffffff)
    trailer = crc.to_bytes(4, "big") + len(body).to_bytes(4, "big") + envelope.trailer_bytes[-4:]
    return envelope.header.raw + bytes(body) + trailer


def create_archive(filename, project, reference_path):
    """Return a Transfer archive only after the reference reader verifies its payload."""
    reader = _archive_reader()
    if not reference_path.is_file():
        raise ValueError(f"A4_browser project archive reference missing: {reference_path}")
    reference = reader.load_afprj(reference_path, decode_records=False)
    payload = _encode_payload(project, reference.envelope)
    payload_name = Path(filename).stem
    if (payload_name in ("", ".", "..", "manifest.json") or "\\" in payload_name
            or any(ord(char) < 32 for char in payload_name)):
        payload_name = reference.payload_name
    manifest = {**reference.manifest, "Payload": payload_name}
    manifest_bytes = json.dumps(manifest, indent=2).replace("\n", "\r\n").encode("utf-8")
    with BytesIO() as data:
        with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", manifest_bytes)
            archive.writestr(payload_name, payload)
        blob = data.getvalue()
    decoded = reader.load_afprj_bytes(blob, filename, decode_records=False)
    if decoded.envelope.expanded_bytes != project:
        raise ValueError("AFPRJ reader expansion differs from project.bin")
    return blob
