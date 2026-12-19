"""Read-only envelope decoding and D0 observations of extracted AFPRJ bytes.

Offsets are half-open. Signature occurrences are landmarks, not parsed records.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import zlib
from types import MappingProxyType
from typing import Any, Mapping


HEADER = bytes.fromhex("ac 11 d3 03")
FOOTER = bytes.fromhex("aa a1 da aa")
CANDIDATE_SIGNATURES = (
    ("beefbaba", bytes.fromhex("be ef ba ba")),
    ("babeface", bytes.fromhex("ba be fa ce")),
)


class PayloadError(ValueError):
    """An extracted payload cannot be inspected or validated."""


class EnvelopeError(PayloadError):
    """Strict failure with a zero-based offset in the original payload."""

    def __init__(self, offset: int, reason: str):
        self.offset = offset
        self.reason = reason
        super().__init__(f"offset {offset} (0x{offset:x}): {reason}")


class RecordError(PayloadError):
    """A firmware-positioned expanded record is truncated or has a bad tag."""

    def __init__(self, offset: int, reason: str):
        self.offset = offset
        self.reason = reason
        super().__init__(f"expanded offset {offset} (0x{offset:x}): {reason}")


@dataclass(frozen=True)
class Limits:
    max_payload_bytes: int = 16 * 1024 * 1024
    max_manifest_bytes: int = 64 * 1024
    max_expanded_bytes: int = 16 * 1024 * 1024
    max_blocks: int = 4096

    def __post_init__(self) -> None:
        if self.max_expanded_bytes < 0 or self.max_blocks < 1:
            raise ValueError("expanded limit must be nonnegative and block limit positive")
        if self.max_payload_bytes < 8 or self.max_manifest_bytes < 1:
            raise ValueError("limits must allow an 8-byte payload and manifest bytes")


@dataclass(frozen=True, order=True)
class Span:
    start: int
    end: int
    label: str

    def __post_init__(self) -> None:
        if self.start < 0 or self.end <= self.start:
            raise ValueError("span must be nonempty and nonnegative")


@dataclass(frozen=True)
class PayloadObservation:
    payload_bytes: bytes
    payload_sha256: str
    size: int
    header_signature: bytes | None
    footer_signature: bytes | None
    provisional_spans: tuple[Span, ...]
    unknown_spans: tuple[Span, ...]
    diagnostics: tuple[str, ...]
    manifest_bytes: bytes | None
    manifest_sha256: str | None
    manifest: Mapping[str, Any] | None
    envelope: PayloadEnvelope | None = None


def _immutable_json(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _immutable_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_immutable_json(item) for item in value)
    return value


def _reject_non_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _copy_bytes(value: bytes, name: str, maximum: int) -> bytes:
    if not isinstance(value, bytes):
        raise TypeError(f"{name} must be bytes")
    if len(value) > maximum:
        raise PayloadError(f"{name} exceeds {maximum} bytes")
    return bytes(memoryview(value))


def decode_afprj_payload(
    payload: bytes, *, manifest: bytes | None = None, limits: Limits = Limits(),
    validate_envelope: bool = False
) -> PayloadObservation:
    """Retain D0 observations; opt into strict M5 parsing with validate_envelope.

    Signature observations alone do not establish envelope validity. For strict
    decoding without manifest/landmark inspection use decode_afprj_envelope.
    """
    blob = _copy_bytes(payload, "payload", limits.max_payload_bytes)
    envelope = decode_afprj_envelope(blob, limits=limits) if validate_envelope else None
    size = len(blob)
    if size < 8:
        raise PayloadError("payload is empty or shorter than 8 framing bytes")

    manifest_bytes = None
    manifest_hash = None
    metadata = None
    if manifest is not None:
        manifest_bytes = _copy_bytes(manifest, "manifest", limits.max_manifest_bytes)
        manifest_hash = sha256(manifest_bytes).hexdigest()
        try:
            parsed = json.loads(manifest_bytes, parse_constant=_reject_non_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
            raise PayloadError("manifest is not valid UTF-8 JSON") from exc
        if not isinstance(parsed, dict):
            raise PayloadError("manifest JSON must be an object")
        metadata = _immutable_json(parsed)

    header = HEADER if blob.startswith(HEADER) else None
    footer = FOOTER if blob.endswith(FOOTER) else None
    diagnostics = []
    spans = []
    if header is None:
        diagnostics.append(f"unfamiliar header signature: {blob[:4].hex()}")
    if footer is None:
        diagnostics.append(f"unfamiliar footer signature: {blob[-4:].hex()}")
    if header is not None and footer is None:
        raise PayloadError("known payload header has no observed footer; payload may be truncated")

    # Only a fully observed outer frame supports searching for internal landmarks.
    if header is not None and footer is not None:
        spans.append(Span(0, 4, "observed_header_signature"))
        for label, signature in CANDIDATE_SIGNATURES:
            start = 4
            while True:
                offset = blob.find(signature, start, size - 4)
                if offset < 0:
                    break
                spans.append(Span(offset, offset + 4, f"candidate_signature_{label}"))
                start = offset + 1
        spans.append(Span(size - 4, size, "observed_footer_signature"))
        spans.sort()
        if any(left.end > right.start for left, right in zip(spans, spans[1:])):
            raise PayloadError("overlapping signature observations")

    unknown = []
    cursor = 0
    for span in spans:
        if cursor < span.start:
            unknown.append(Span(cursor, span.start, "unknown"))
        cursor = span.end
    if cursor < size:
        unknown.append(Span(cursor, size, "unknown"))

    return PayloadObservation(
        blob, sha256(blob).hexdigest(), size, header, footer,
        tuple(spans), tuple(unknown), tuple(diagnostics),
        manifest_bytes, manifest_hash, metadata, envelope,
    )


@dataclass(frozen=True)
class EnvelopeHeader:
    raw: bytes
    selector: int
    revision: int
    discriminator: int
    opaque_9_25: bytes
    expanded_length: int
    compression: int
    opaque_30: int


@dataclass(frozen=True)
class CompressionBlock:
    length_offset: int
    compressed_span: Span
    expanded_span: Span


@dataclass(frozen=True)
class PayloadEnvelope:
    payload_bytes: bytes
    header: EnvelopeHeader
    blocks: tuple[CompressionBlock, ...]
    terminator_offset: int
    trailer_offset: int
    trailer_bytes: bytes
    stored_body_length: int
    crc32: int
    expanded_bytes: bytes
    byte_spans: tuple[Span, ...]


CURRENT_KIT_START = 0x1989C6
WORKING_PATTERN_START = 24
PATTERN_RECORD_SIZE = 12_974
SAVED_PATTERNS_START = WORKING_PATTERN_START + PATTERN_RECORD_SIZE
SAVED_PATTERN_COUNT = 128
PATTERN_RECORDS_END = SAVED_PATTERNS_START + SAVED_PATTERN_COUNT * PATTERN_RECORD_SIZE
PROJECT_TERMINAL_OFFSET = 0x1F72D2
PROJECT_MIN_SIZE = PROJECT_TERMINAL_OFFSET + 4
PROJECT_LEVEL_RECORD_START = 0x1F4DD0
PROJECT_LEVEL_RECORD_SIZE = 366
REPEATED_PROJECT_RECORDS_START = PROJECT_LEVEL_RECORD_START + PROJECT_LEVEL_RECORD_SIZE
REPEATED_PROJECT_RECORD_SIZE = 2277
REPEATED_PROJECT_RECORD_COUNT = 4
REPEATED_PROJECT_RECORDS_END = (REPEATED_PROJECT_RECORDS_START
                                + REPEATED_PROJECT_RECORD_SIZE * REPEATED_PROJECT_RECORD_COUNT)
CURRENT_KIT_SIZE = 2410
SELECTED_KIT_INDEX_OFFSET = CURRENT_KIT_START + CURRENT_KIT_SIZE
SAVED_KITS_START = SELECTED_KIT_INDEX_OFFSET + 4
SAVED_KIT_COUNT = 128
SAVED_KIT_STRIDE = 2410
VOICE_COUNT = 4
VOICE_START_IN_KIT = 32
VOICE_STRIDE = 350
VOICE_TAG_OFFSET = 4
PWM_SPEED_OFFSET_IN_VOICE = 0x38
KIT_TAG4_OFFSET = 1432
KIT_TAG5_OFFSET = 1692
KIT_ENTRIES_OFFSET = 1944
KIT_ENTRY_SIZE = 38
KIT_ENTRY_COUNT = 12
KIT_FINAL_OFFSET = 2400
POOL_SOUND_BANK_START = 0x1E9ECC
POOL_SOUND_RECORDS_START = POOL_SOUND_BANK_START + 4
POOL_SOUND_RECORD_COUNT = 128
POOL_SOUND_RECORD_STRIDE = VOICE_STRIDE
POOL_SOUND_BANK_END = POOL_SOUND_RECORDS_START + POOL_SOUND_RECORD_COUNT * POOL_SOUND_RECORD_STRIDE
WORKING_SONG_START = 0x1E4834
SAVED_SONGS_START = 0x1E4D4C
SONG_RECORD_SIZE = 1304
SAVED_SONG_COUNT = 16
SONG_RECORDS_END = SAVED_SONGS_START + SAVED_SONG_COUNT * SONG_RECORD_SIZE


@dataclass(frozen=True)
class RawRecordSpan:
    """A named byte range whose bytes are always retained verbatim."""

    span: Span
    raw: bytes


@dataclass(frozen=True)
class RawTextField(RawRecordSpan):
    display_text: str | None


@dataclass(frozen=True)
class RawWord(RawRecordSpan):
    value: int


@dataclass(frozen=True)
class RawKitEntry:
    index: int
    span: Span
    raw: bytes
    label: RawTextField
    opaque_payload: RawRecordSpan


@dataclass(frozen=True)
class RawVoiceRecord:
    index: int
    span: Span
    raw: bytes
    tag: int
    tag_raw: RawRecordSpan
    writer_prefix: RawRecordSpan
    source_word: RawRecordSpan
    name: RawTextField
    parameter_block: RawRecordSpan
    remaining_blocks: tuple[RawRecordSpan, ...]
    writer_suffix: RawRecordSpan


@dataclass(frozen=True)
class RawKitRecord:
    kind: str
    index: int | None
    span: Span
    raw: bytes
    tag: int
    tag_raw: RawRecordSpan
    voices: tuple[RawVoiceRecord, ...]
    name: RawTextField
    header_words: tuple[RawRecordSpan, ...]
    tag4_section: RawRecordSpan
    tag5_section: RawRecordSpan
    entries: tuple[RawKitEntry, ...]
    final_kit_bytes: RawRecordSpan


@dataclass(frozen=True)
class RawPoolSoundRecord:
    """One indexed pool entry, retaining the same raw grammar as a kit voice."""

    index: int
    span: Span
    raw: bytes
    voice: RawVoiceRecord


@dataclass(frozen=True)
class RawPoolSoundBank:
    span: Span
    raw: bytes
    outer_tag: RawRecordSpan
    records: tuple[RawPoolSoundRecord, ...]


@dataclass(frozen=True)
class RawSongRecord:
    """One complete song record with its observed raw positions split out."""

    kind: str
    index: int | None
    span: Span
    raw: bytes
    tag: int
    tag_raw: RawRecordSpan
    name: RawTextField
    row_descriptors: tuple[RawRecordSpan, ...]
    entries: tuple[RawRecordSpan, ...]
    final_words: tuple[RawRecordSpan, RawRecordSpan]


@dataclass(frozen=True)
class RawSongRecords:
    working: RawSongRecord
    saved: tuple[RawSongRecord, ...]


@dataclass(frozen=True)
class RawPatternRecord:
    """One complete pattern record with only its top-level raw spans exposed."""

    kind: str
    index: int | None
    span: Span
    raw: bytes
    tag: int
    tag_raw: RawRecordSpan
    blocks: tuple[RawRecordSpan, ...]
    units: tuple[RawRecordSpan, ...]
    name: RawTextField


@dataclass(frozen=True)
class RawPatternRecords:
    working: RawPatternRecord
    saved: tuple[RawPatternRecord, ...]


@dataclass(frozen=True)
class RawProjectLevelRecord:
    """One complete project-level record; its non-tag bytes remain opaque."""

    span: Span
    raw: bytes
    tag: int
    tag_raw: RawRecordSpan
    opaque: RawRecordSpan


@dataclass(frozen=True)
class RawRepeatedProjectRecord:
    """One indexed repeated record with its copied name retained as raw bytes."""

    index: int
    span: Span
    raw: bytes
    tag: int
    tag_raw: RawRecordSpan
    opaque_prefix: RawRecordSpan
    name: RawTextField
    opaque_suffix: RawRecordSpan


@dataclass(frozen=True)
class RawRepeatedProjectRecords:
    records: tuple[RawRepeatedProjectRecord, ...]


@dataclass(frozen=True)
class RawProjectTail:
    project_level: RawProjectLevelRecord
    repeated: RawRepeatedProjectRecords


def _display_nul_ascii(raw: bytes) -> str | None:
    """Decode only the observed NUL-terminated ASCII, zero-padded form."""
    if 0 not in raw:
        return None
    nul = raw.index(0)
    if any(value >= 0x80 for value in raw[:nul]) or any(raw[nul:]):
        return None
    return raw[:nul].decode("ascii")


def _record_span(blob: bytes, absolute_start: int,
                 start: int, end: int, label: str) -> RawRecordSpan:
    return RawRecordSpan(Span(absolute_start + start, absolute_start + end, label),
                         blob[absolute_start + start:absolute_start + end])


def _text_span(blob: bytes, absolute_start: int, start: int, end: int,
               label: str) -> RawTextField:
    raw = blob[absolute_start + start:absolute_start + end]
    return RawTextField(Span(absolute_start + start, absolute_start + end, label),
                        raw, _display_nul_ascii(raw))


@dataclass(frozen=True)
class ExpandedRecordSlice:
    """Firmware-positioned record slice; undecoded bytes remain available raw."""

    expanded_bytes: bytes
    current_working_kit: RawKitRecord
    selected_index_span: Span
    selected_index_raw: bytes
    selected_index: int
    saved_kits: tuple[RawKitRecord, ...]
    pool_sound_bank: RawPoolSoundBank
    songs: RawSongRecords
    current_voice_1_pwm_speed_raw: bytes
    coverage_spans: tuple[Span, ...]
    unknown_spans: tuple[Span, ...]
    patterns: RawPatternRecords
    project_tail: RawProjectTail


def decode_afprj_records(expanded_bytes: bytes) -> ExpandedRecordSlice:
    """Expose read-only record grammars at firmware-derived offsets.

    Kit/voice writer constants are reported as bytes and deliberately are not
    validation conditions: the inspected firmware reader checked tags 11, 4,
    5 and 6, but did not check the voice constants. Unassigned bytes stay raw.
    """
    if not isinstance(expanded_bytes, bytes):
        raise TypeError("expanded_bytes must be bytes")
    blob = bytes(memoryview(expanded_bytes))
    if len(blob) < PATTERN_RECORDS_END:
        raise RecordError(len(blob), f"truncated pattern section; need at least {PATTERN_RECORDS_END} expanded bytes")
    saved_end = SAVED_KITS_START + SAVED_KIT_COUNT * SAVED_KIT_STRIDE
    if len(blob) < saved_end:
        raise RecordError(len(blob), f"truncated kit section; need at least {saved_end} expanded bytes")
    if len(blob) < POOL_SOUND_BANK_END:
        raise RecordError(len(blob), f"truncated pool-sound bank; need at least {POOL_SOUND_BANK_END} expanded bytes")
    if len(blob) < PROJECT_MIN_SIZE:
        raise RecordError(len(blob), f"truncated project terminal; need at least {PROJECT_MIN_SIZE} expanded bytes")

    known: list[tuple[int, int, str]] = []
    for start, expected, label in (
        (0, 0xBEEFBABA, "project_header"),
        (4, 23, "project_version"),
        (PROJECT_TERMINAL_OFFSET, 0xBABEFACE, "project_terminal"),
    ):
        value = int.from_bytes(blob[start:start + 4], "big")
        if value != expected:
            raise RecordError(start, f"{label} is {value}, expected {expected}")
        known.append((start, start + 4, label))

    def read_pattern(start: int, kind: str, index: int | None) -> RawPatternRecord:
        tag = int.from_bytes(blob[start:start + 4], "big")
        if tag != 9:
            raise RecordError(start, f"{kind} tag is {tag}, expected 9")
        tag_raw = _record_span(blob, start, 0, 4, f"{kind}_tag_9_be32")
        blocks = tuple(_record_span(blob, start, 4 + i * 751, 4 + (i + 1) * 751,
                                    f"{kind}_block_{i}_raw_751") for i in range(6))
        units = tuple(_record_span(blob, start, 4510 + i * 66, 4510 + (i + 1) * 66,
                                   f"{kind}_unit_{i}_raw_66") for i in range(128))
        name = _text_span(blob, start, 12958, PATTERN_RECORD_SIZE, f"{kind}_name_raw_16")
        for part in (tag_raw, *blocks, *units, name):
            known.append((part.span.start, part.span.end, part.span.label))
        return RawPatternRecord(
            kind, index, Span(start, start + PATTERN_RECORD_SIZE, kind),
            blob[start:start + PATTERN_RECORD_SIZE], tag, tag_raw, blocks, units, name,
        )

    working_pattern = read_pattern(WORKING_PATTERN_START, "working_pattern", None)
    saved_patterns = tuple(read_pattern(SAVED_PATTERNS_START + i * PATTERN_RECORD_SIZE,
                                        "saved_pattern", i) for i in range(SAVED_PATTERN_COUNT))
    patterns = RawPatternRecords(working_pattern, saved_patterns)

    def read_project_level_record() -> RawProjectLevelRecord:
        start = PROJECT_LEVEL_RECORD_START
        end = start + PROJECT_LEVEL_RECORD_SIZE
        tag = int.from_bytes(blob[start:start + 4], "big")
        if tag != 6:
            raise RecordError(start, f"project-level record tag is {tag}, expected 6")
        tag_raw = _record_span(blob, start, 0, 4, "project_level_tag_6_be32")
        opaque = _record_span(blob, start, 4, PROJECT_LEVEL_RECORD_SIZE,
                              "project_level_record_opaque_bytes")
        known.extend(((start, start + 4, tag_raw.span.label),
                      (opaque.span.start, opaque.span.end, opaque.span.label)))
        return RawProjectLevelRecord(Span(start, end, "project_level_record"),
                                     blob[start:end], tag, tag_raw, opaque)

    def read_repeated_project_record(index: int) -> RawRepeatedProjectRecord:
        start = REPEATED_PROJECT_RECORDS_START + index * REPEATED_PROJECT_RECORD_SIZE
        tag = int.from_bytes(blob[start:start + 4], "big")
        if tag != 11:
            raise RecordError(start, f"repeated project record {index} tag is {tag}, expected 11")
        tag_raw = _record_span(blob, start, 0, 4, "repeated_project_tag_11_be32")
        opaque_prefix = _record_span(blob, start, 4, 2257,
                                     "repeated_project_record_opaque_prefix")
        name = _text_span(blob, start, 2257, 2273, "repeated_project_name_raw_16")
        opaque_suffix = _record_span(blob, start, 2273, REPEATED_PROJECT_RECORD_SIZE,
                                     "repeated_project_record_opaque_suffix")
        for part in (tag_raw, opaque_prefix, name, opaque_suffix):
            known.append((part.span.start, part.span.end, part.span.label))
        end = start + REPEATED_PROJECT_RECORD_SIZE
        return RawRepeatedProjectRecord(index, Span(start, end, f"repeated_project_record_{index}"),
                                        blob[start:end], tag, tag_raw, opaque_prefix, name,
                                        opaque_suffix)

    project_level = read_project_level_record()
    repeated_project_records = tuple(read_repeated_project_record(i)
                                     for i in range(REPEATED_PROJECT_RECORD_COUNT))
    project_tail = RawProjectTail(project_level, RawRepeatedProjectRecords(repeated_project_records))

    def read_voice(voice_start: int, voice_index: int, kind: str) -> RawVoiceRecord:
        tag_offset = voice_start + VOICE_TAG_OFFSET
        voice_tag = int.from_bytes(blob[tag_offset:tag_offset + 4], "big")
        if voice_tag != 6:
            raise RecordError(tag_offset, f"{kind} voice {voice_index} tag is {voice_tag}, expected 6")
        known.append((tag_offset, tag_offset + 4, "voice_tag_6"))
        voice_abs = voice_start
        return RawVoiceRecord(
            voice_index, Span(voice_start, voice_start + VOICE_STRIDE, f"{kind}_voice_{voice_index}"),
            blob[voice_start:voice_start + VOICE_STRIDE], voice_tag,
            _record_span(blob, voice_abs, 4, 8, "voice_tag_6_be32"),
            _record_span(blob, voice_abs, 0, 4, "voice_writer_prefix_observed"),
            _record_span(blob, voice_abs, 8, 12, "voice_source_word_opaque"),
            _text_span(blob, voice_abs, 12, 28, "voice_name_raw_16"),
            _record_span(blob, voice_abs, 28, 236, "voice_parameter_block_raw_208"),
            (
                _record_span(blob, voice_abs, 236, 241, "voice_five_bytes_opaque"),
                _record_span(blob, voice_abs, 241, 244, "voice_gap_opaque_3"),
                _record_span(blob, voice_abs, 244, 266, "voice_nested_block_opaque_22"),
                _record_span(blob, voice_abs, 266, 346, "voice_entries_opaque_80"),
            ),
            _record_span(blob, voice_abs, 346, 350, "voice_writer_suffix_observed"),
        )

    def read_kit(start: int, kind: str, index: int | None) -> RawKitRecord:
        end = start + CURRENT_KIT_SIZE
        tag = int.from_bytes(blob[start:start + 4], "big")
        if tag != 11:
            raise RecordError(start, f"{kind} tag is {tag}, expected 11")
        known.append((start, start + 4, "kit_tag_11"))

        for section_offset, expected, label in (
            (KIT_TAG4_OFFSET, 4, "tag-4 section"),
            (KIT_TAG5_OFFSET, 5, "tag-5 section"),
        ):
            absolute = start + section_offset
            section_tag = int.from_bytes(blob[absolute:absolute + 4], "big")
            if section_tag != expected:
                raise RecordError(absolute, f"{kind} {label} tag is {section_tag}, expected {expected}")
            known.append((absolute, absolute + 4, f"section_tag_{expected}"))

        voices = []
        for voice_index in range(VOICE_COUNT):
            voice_start = start + VOICE_START_IN_KIT + voice_index * VOICE_STRIDE
            voices.append(read_voice(voice_start, voice_index + 1, kind))

        entries = []
        for entry_index in range(KIT_ENTRY_COUNT):
            entry_offset = KIT_ENTRIES_OFFSET + entry_index * KIT_ENTRY_SIZE
            entry_start = start + entry_offset
            entry_end = entry_start + KIT_ENTRY_SIZE
            entries.append(RawKitEntry(
                entry_index + 1,
                Span(entry_start, entry_end, f"{kind}_entry_{entry_index + 1}"),
                blob[entry_start:entry_end],
                _text_span(blob, start, entry_offset, entry_offset + 16,
                           f"{kind}_entry_{entry_index + 1}_label_raw_16"),
                _record_span(blob, start, entry_offset + 16, entry_offset + KIT_ENTRY_SIZE,
                             f"{kind}_entry_{entry_index + 1}_opaque_payload_22"),
            ))

        header_words = tuple(
            RawWord(
                Span(start + offset, start + offset + 2, f"{kind}_header_word_{i + 1}_be16_opaque"),
                blob[start + offset:start + offset + 2],
                int.from_bytes(blob[start + offset:start + offset + 2], "big"),
            )
            for i, offset in enumerate(range(20, 32, 2))
        )
        return RawKitRecord(
            kind, index, Span(start, end, kind), blob[start:end], tag,
            _record_span(blob, start, 0, 4, f"{kind}_tag_11_be32"), tuple(voices),
            _text_span(blob, start, 4, 20, f"{kind}_name_raw_16"),
            header_words,
            _record_span(blob, start, KIT_TAG4_OFFSET, KIT_TAG5_OFFSET, f"{kind}_tag4_section_raw_260"),
            _record_span(blob, start, KIT_TAG5_OFFSET, KIT_ENTRIES_OFFSET, f"{kind}_tag5_section_raw_252"),
            tuple(entries),
            _record_span(blob, start, KIT_FINAL_OFFSET, CURRENT_KIT_SIZE, f"{kind}_final_kit_bytes_raw_10"),
        )

    current = read_kit(CURRENT_KIT_START, "current_working_kit", None)
    index_raw = blob[SELECTED_KIT_INDEX_OFFSET:SAVED_KITS_START]
    selected_index = int.from_bytes(index_raw, "big")
    if selected_index >= SAVED_KIT_COUNT:
        raise RecordError(SELECTED_KIT_INDEX_OFFSET, f"selected kit index {selected_index} is outside 0..127")
    known.append((SELECTED_KIT_INDEX_OFFSET, SAVED_KITS_START, "selected_kit_index_word"))
    saved = tuple(read_kit(SAVED_KITS_START + i * SAVED_KIT_STRIDE, "saved_kit", i)
                   for i in range(SAVED_KIT_COUNT))
    outer_tag = _record_span(blob, POOL_SOUND_BANK_START, 0, 4, "pool_sound_outer_tag_observed")
    known.append((POOL_SOUND_BANK_START, POOL_SOUND_RECORDS_START, "pool_sound_outer_tag_observed"))
    pool_records = []
    for pool_index in range(POOL_SOUND_RECORD_COUNT):
        record_start = POOL_SOUND_RECORDS_START + pool_index * POOL_SOUND_RECORD_STRIDE
        record_end = record_start + POOL_SOUND_RECORD_STRIDE
        voice = read_voice(record_start, pool_index, "pool_sound")
        pool_records.append(RawPoolSoundRecord(
            pool_index, Span(record_start, record_end, f"pool_sound_{pool_index}"),
            blob[record_start:record_end], voice,
        ))
    pool_bank = RawPoolSoundBank(
        Span(POOL_SOUND_BANK_START, POOL_SOUND_BANK_END, "pool_sound_bank"),
        blob[POOL_SOUND_BANK_START:POOL_SOUND_BANK_END],
        outer_tag, tuple(pool_records),
    )

    def read_song(start: int, kind: str, index: int | None) -> RawSongRecord:
        tag = int.from_bytes(blob[start:start + 4], "big")
        if tag != 1:
            raise RecordError(start, f"{kind} tag is {tag}, expected 1")
        known.append((start, start + 4, f"{kind}_tag_1"))
        known.append((start + 4, start + 20, f"{kind}_name_raw_16"))
        rows = tuple(_record_span(blob, start, 20 + i * 4, 24 + i * 4,
                                  f"{kind}_row_descriptor_{i}_raw_4") for i in range(64))
        entries = tuple(_record_span(blob, start, 276 + i * 4, 280 + i * 4,
                                     f"{kind}_entry_position_{i}_raw_4") for i in range(256))
        for part in (*rows, *entries):
            known.append((part.span.start, part.span.end, part.span.label))
        known.extend(((start + 1300, start + 1302, f"{kind}_final_word_0_raw"),
                      (start + 1302, start + 1304, f"{kind}_final_word_1_raw")))
        return RawSongRecord(
            kind, index, Span(start, start + SONG_RECORD_SIZE, kind),
            blob[start:start + SONG_RECORD_SIZE], tag,
            _record_span(blob, start, 0, 4, f"{kind}_tag_1_be32"),
            _text_span(blob, start, 4, 20, f"{kind}_name_raw_16"), rows, entries,
            (_record_span(blob, start, 1300, 1302, f"{kind}_final_word_0_raw"),
             _record_span(blob, start, 1302, 1304, f"{kind}_final_word_1_raw")),
        )

    working_song = read_song(WORKING_SONG_START, "working_song", None)
    saved_songs = tuple(read_song(SAVED_SONGS_START + i * SONG_RECORD_SIZE, "saved_song", i)
                        for i in range(SAVED_SONG_COUNT))
    songs = RawSongRecords(working_song, saved_songs)
    pwm_start = CURRENT_KIT_START + VOICE_START_IN_KIT + PWM_SPEED_OFFSET_IN_VOICE
    known.append((pwm_start, pwm_start + 2, "current_voice_1_osc1_pwm_speed_raw_word"))

    known.sort()
    coverage: list[Span] = []
    unknown: list[Span] = []
    cursor = 0
    for start, end, label in known:
        if cursor < start:
            span = Span(cursor, start, "opaque_unknown")
            coverage.append(span)
            unknown.append(span)
        if start < cursor:
            raise RecordError(start, "firmware-derived coverage positions overlap")
        coverage.append(Span(start, end, label))
        cursor = end
    if cursor < len(blob):
        span = Span(cursor, len(blob), "opaque_unknown")
        coverage.append(span)
        unknown.append(span)

    return ExpandedRecordSlice(
        blob, current, Span(SELECTED_KIT_INDEX_OFFSET, SAVED_KITS_START, "selected_kit_index_word"),
        index_raw, selected_index, saved, pool_bank, songs,
        blob[pwm_start:pwm_start + 2], tuple(coverage), tuple(unknown), patterns,
        project_tail,
    )


def _expand_lz4(blob: bytes, start: int, end: int, out: bytearray,
                expanded_limit: int) -> None:
    """Raw LZ4 block with up to 65535 bytes of preceding output as dictionary."""
    cursor = start
    block_start = len(out)

    def extension(length: int) -> int:
        nonlocal cursor
        while True:
            if cursor >= end:
                raise EnvelopeError(cursor, "truncated LZ4 length extension")
            value = blob[cursor]
            cursor += 1
            length += value
            if value != 255:
                return length

    def bound(length: int, offset: int) -> None:
        if len(out) - block_start + length > 32768:
            raise EnvelopeError(offset, "LZ4 block expands beyond 32768 bytes")
        if len(out) + length > expanded_limit:
            raise EnvelopeError(offset, "LZ4 output exceeds declared expanded length")

    while cursor < end:
        token_offset = cursor
        token = blob[cursor]
        cursor += 1
        literals = token >> 4
        if literals == 15:
            literals = extension(literals)
        if cursor + literals > end:
            raise EnvelopeError(cursor, f"truncated LZ4 literals: need {literals}, have {end - cursor}")
        bound(literals, token_offset)
        out.extend(blob[cursor:cursor + literals])
        cursor += literals
        if cursor == end:
            return
        if cursor + 2 > end:
            raise EnvelopeError(cursor, "truncated LZ4 match distance")
        distance_offset = cursor
        distance = int.from_bytes(blob[cursor:cursor + 2], "little")
        cursor += 2
        if distance == 0 or distance > len(out):
            raise EnvelopeError(distance_offset, f"invalid LZ4 distance {distance}; available history {min(len(out), 65535)}")
        length = (token & 15) + 4
        if token & 15 == 15:
            length = extension(length)
        bound(length, token_offset)
        # Bytewise copy deliberately supports overlapping matches and references
        # crossing the current block boundary.
        for _ in range(length):
            out.append(out[-distance])
        if cursor == end:
            raise EnvelopeError(cursor, "LZ4 block ends with match; missing final literal sequence")


def decode_afprj_envelope(payload: bytes, *, limits: Limits = Limits()) -> PayloadEnvelope:
    """Validate the M4 compressed envelope; never interpret expanded records.

    Supports selector 2, revision 1, discriminators 1/2 and compression 1.
    Other header bytes are preserved without semantic validation. No ZIP or
    transport processing occurs here. All failures carry payload offsets.
    """
    if not isinstance(payload, bytes):
        raise TypeError("payload must be bytes")
    if len(payload) > limits.max_payload_bytes:
        raise EnvelopeError(0, f"payload exceeds {limits.max_payload_bytes} bytes")
    blob = bytes(memoryview(payload))
    if len(blob) < 31:
        raise EnvelopeError(len(blob), "truncated 31-byte header")
    if blob[:4] != HEADER:
        raise EnvelopeError(0, f"unsupported signature {blob[:4].hex()}")
    header = EnvelopeHeader(blob[:31], blob[4], int.from_bytes(blob[5:7], "big"),
                            int.from_bytes(blob[7:9], "big"), blob[9:25],
                            int.from_bytes(blob[25:29], "big"), blob[29], blob[30])
    for offset, value, allowed, label in (
        (4, header.selector, (2,), "selector"),
        (5, header.revision, (1,), "revision"),
        (7, header.discriminator, (1, 2), "discriminator"),
        (29, header.compression, (1,), "compression mode"),
    ):
        if value not in allowed:
            raise EnvelopeError(offset, f"unsupported {label} {value}")
    if header.expanded_length > limits.max_expanded_bytes:
        raise EnvelopeError(25, f"expanded length {header.expanded_length} exceeds limit {limits.max_expanded_bytes}")
    cursor = 31
    out = bytearray()
    blocks = []
    spans = [Span(0, 31, "header")]
    while True:
        if cursor + 4 > len(blob):
            raise EnvelopeError(cursor, "truncated BE32 block length or missing zero terminator")
        length_offset = cursor
        length = int.from_bytes(blob[cursor:cursor + 4], "big")
        cursor += 4
        if length == 0:
            terminator = length_offset
            spans.append(Span(length_offset, cursor, "zero_terminator"))
            break
        if len(blocks) >= limits.max_blocks:
            raise EnvelopeError(length_offset, f"block count exceeds limit {limits.max_blocks}")
        # LZ4_compressBound(32768), matching the firmware scratch capacity.
        if length > 32912:
            raise EnvelopeError(length_offset, f"compressed length {length} exceeds block bound 32912")
        if cursor + length > len(blob):
            raise EnvelopeError(length_offset, f"truncated compressed block: length {length}, available {len(blob) - cursor}")
        expanded_start = len(out)
        _expand_lz4(blob, cursor, cursor + length, out, header.expanded_length)
        if len(out) == expanded_start:
            raise EnvelopeError(cursor, "nonempty compressed block has empty expansion")
        compressed = Span(cursor, cursor + length, "compressed_block")
        blocks.append(CompressionBlock(length_offset, compressed,
                                       Span(expanded_start, len(out), "opaque_expanded_block")))
        spans.extend((Span(length_offset, cursor, "BE32_compressed_length"), compressed))
        cursor += length
    trailer_offset = cursor
    if len(blob) - cursor < 12:
        raise EnvelopeError(len(blob), f"truncated 12-byte trailer at {cursor}: have {len(blob) - cursor}")
    if len(blob) - cursor > 12:
        raise EnvelopeError(cursor + 12, f"unexpected {len(blob) - cursor - 12} bytes after trailer")
    if blob[cursor + 8:cursor + 12] != FOOTER:
        raise EnvelopeError(cursor + 8, "invalid trailer signature")
    body_length = int.from_bytes(blob[cursor + 4:cursor + 8], "big")
    if body_length != cursor - 31:
        raise EnvelopeError(cursor + 4, f"stored-body length {body_length} != observed {cursor - 31}")
    crc = int.from_bytes(blob[cursor:cursor + 4], "big")
    expected_crc = zlib.crc32(blob[31:cursor], 0xffffffff)
    if crc != expected_crc:
        raise EnvelopeError(cursor, f"CRC {crc:08x} != computed {expected_crc:08x} (seed ffffffff)")
    if len(out) != header.expanded_length:
        raise EnvelopeError(25, f"expanded length {header.expanded_length} != observed {len(out)}")
    spans.extend((Span(cursor, cursor + 4, "stored_body_crc32"),
                  Span(cursor + 4, cursor + 8, "stored_body_length"),
                  Span(cursor + 8, cursor + 12, "trailer_signature")))
    return PayloadEnvelope(blob, header, tuple(blocks), terminator, trailer_offset,
                           blob[cursor:], body_length, crc, bytes(out), tuple(spans))
