"""Bounded, read-only AFPRJ ZIP transport; payload decoding lives elsewhere."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import stat
import struct
import zipfile

from .afprj_payload import (Limits, PayloadEnvelope, ExpandedRecordSlice,
                            decode_afprj_envelope, decode_afprj_records)


class ArchiveError(ValueError):
    """The archive structure or manifest cannot safely identify one payload."""


@dataclass(frozen=True)
class ArchiveProject:
    path: Path | None
    manifest: dict
    manifest_bytes: bytes
    payload_name: str
    payload_bytes: bytes
    payload_sha256: str
    envelope: PayloadEnvelope
    records: ExpandedRecordSlice | None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ArchiveError(f"duplicate manifest key {key!r}")
        result[key] = value
    return result


def _reject_constant(value):
    raise ArchiveError(f"invalid JSON constant {value}")


def _safe_name(name: str) -> bool:
    return bool(name and name not in (".", "..") and "/" not in name
                and "\\" not in name and "\x00" not in name
                and not any(ord(ch) < 32 for ch in name))


def _read_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo, maximum: int) -> bytes:
    if info.file_size > maximum:
        raise ArchiveError(f"{info.filename} exceeds {maximum} uncompressed bytes")
    with archive.open(info) as source:
        data = source.read(maximum + 1)
        if len(data) > maximum or source.read(1):
            raise ArchiveError(f"{info.filename} exceeds {maximum} uncompressed bytes")
    if len(data) != info.file_size:
        raise ArchiveError(f"{info.filename} size differs from ZIP directory")
    return data


def load_afprj(path: Path, *, limits: Limits = Limits(),
               max_archive_bytes: int = 32 * 1024 * 1024,
               max_entries: int = 8, decode_records: bool = True) -> ArchiveProject:
    """Read exactly one manifest and its named payload, with no disk extraction."""
    path = Path(path).resolve()
    if path.suffix.lower() != ".afprj":
        raise ArchiveError("choose a .afprj archive")
    if path.stat().st_size > max_archive_bytes:
        raise ArchiveError("archive exceeds size limit")
    return load_afprj_bytes(path.read_bytes(), path.name, path=path, limits=limits,
                            max_archive_bytes=max_archive_bytes, max_entries=max_entries,
                            decode_records=decode_records)


def load_afprj_bytes(blob: bytes, filename: str, *, path: Path | None = None,
                     limits: Limits = Limits(), max_archive_bytes: int = 32 * 1024 * 1024,
                     max_entries: int = 8, decode_records: bool = True) -> ArchiveProject:
    """Decode bounded picker bytes; the display filename never reaches the filesystem."""
    if not filename.lower().endswith(".afprj"):
        raise ArchiveError("choose a .afprj archive")
    if not isinstance(blob, bytes) or len(blob) > max_archive_bytes:
        raise ArchiveError("archive exceeds size limit or is not bytes")
    try:
        with BytesIO(blob) as source:
            size = source.seek(0, 2)
            if size < 22:
                raise ArchiveError("truncated ZIP end record")
            source.seek(size - 22)
            end = source.read(22)
            if end[:4] != b"PK\x05\x06" or end[20:] != b"\x00\x00":
                raise ArchiveError("ZIP comment, trailing bytes, or end record is unsupported")
            disk, central_disk, disk_count, total_count, central_size, central_offset = struct.unpack_from("<HHHHII", end, 4)
            if disk or central_disk or disk_count != total_count or total_count > max_entries:
                raise ArchiveError("multi-disk ZIP or excessive entry count")
            if central_offset + central_size != size - 22:
                raise ArchiveError("ZIP central directory boundary mismatch")
            source.seek(0)
            if source.read(4) != b"PK\x03\x04":
                raise ArchiveError("archive must begin with a ZIP local header")
            with zipfile.ZipFile(source) as archive:
                infos = archive.infolist()
                if archive.start_dir != central_offset or len(infos) != total_count:
                    raise ArchiveError("ZIP directory offsets or counts disagree")
                if not 1 <= len(infos) <= max_entries:
                    raise ArchiveError("archive entry count exceeds limit or is empty")
                if len(infos) != 2:
                    raise ArchiveError("expected exactly manifest.json and its payload")
                names = [info.filename for info in infos]
                if len(set(names)) != len(names) or "manifest.json" not in names:
                    raise ArchiveError("duplicate member or missing manifest.json")
                member_end = 0
                for info in sorted(infos, key=lambda item: item.header_offset):
                    if not _safe_name(info.filename) or info.is_dir():
                        raise ArchiveError(f"unsafe member name {info.filename!r}")
                    if info.flag_bits & (1 | 8 | 0x40) or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                        raise ArchiveError(f"unsupported ZIP member {info.filename!r}")
                    mode = info.external_attr >> 16
                    if mode and stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                        raise ArchiveError(f"non-regular ZIP member {info.filename!r}")
                    if info.file_size > limits.max_payload_bytes + limits.max_manifest_bytes:
                        raise ArchiveError(f"oversized ZIP member {info.filename!r}")
                    # Reject central/local name disagreement and overlapping local headers.
                    if info.header_offset != member_end:
                        raise ArchiveError("ZIP local members have a gap or overlap")
                    source.seek(info.header_offset)
                    header = source.read(30)
                    if len(header) != 30 or header[:4] != b"PK\x03\x04":
                        raise ArchiveError("invalid ZIP local header")
                    name_len, extra_len = struct.unpack_from("<HH", header, 26)
                    local_flags, local_method = struct.unpack_from("<HH", header, 6)
                    local_crc, local_compressed, local_size = struct.unpack_from("<III", header, 14)
                    if (local_flags != info.flag_bits or local_method != info.compress_type
                            or local_crc != info.CRC or local_compressed != info.compress_size
                            or local_size != info.file_size):
                        raise ArchiveError("ZIP local and central metadata differ")
                    local_name = source.read(name_len)
                    if local_name.decode("utf-8" if info.flag_bits & 0x800 else "cp437") != info.filename:
                        raise ArchiveError("ZIP local and central names differ")
                    member_end = info.header_offset + 30 + name_len + extra_len + info.compress_size
                    if member_end > archive.start_dir:
                        raise ArchiveError("ZIP member overlaps central directory")
                if member_end != archive.start_dir:
                    raise ArchiveError("ZIP local data does not reach central directory")
                manifest_info = archive.getinfo("manifest.json")
                manifest_bytes = _read_member(archive, manifest_info, limits.max_manifest_bytes)
                try:
                    manifest = json.loads(manifest_bytes.decode("utf-8"),
                                          object_pairs_hook=_unique_object,
                                          parse_constant=_reject_constant)
                except (UnicodeError, ValueError, RecursionError) as exc:
                    raise ArchiveError(f"invalid manifest JSON: {exc}") from exc
                if not isinstance(manifest, dict):
                    raise ArchiveError("manifest JSON must be an object")
                payload_name = manifest.get("Payload")
                if not isinstance(payload_name, str) or not _safe_name(payload_name) or payload_name == "manifest.json":
                    raise ArchiveError("manifest Payload must name one safe member")
                if set(names) != {"manifest.json", payload_name}:
                    raise ArchiveError("manifest Payload does not match the payload member")
                payload = _read_member(archive, archive.getinfo(payload_name), limits.max_payload_bytes)
    except (zipfile.BadZipFile, EOFError, OSError, UnicodeError, struct.error) as exc:
        raise ArchiveError(f"invalid ZIP archive: {exc}") from exc
    envelope = decode_afprj_envelope(payload, limits=limits)
    records = decode_afprj_records(envelope.expanded_bytes) if decode_records else None
    return ArchiveProject(path, manifest, manifest_bytes, payload_name, payload,
                          sha256(payload).hexdigest(), envelope, records)
