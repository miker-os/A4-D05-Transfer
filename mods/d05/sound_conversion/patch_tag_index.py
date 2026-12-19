"""Build and query a CSV-derived D-05 patch tag index without source bank dumps."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from .d05_import import PATCH_SIZE, patch_name, read_patches


FIELDS = (
    "name", "key_mode", "structure_up", "structure_lo", "pcm_share",
    "tva_attack", "tva_release", "tva_sustain", "tvf_cutoff",
    "tvf_resonance", "tvf_env_depth", "pulse_width", "pitch_semitone_offset",
    "saw_share", "pcm_glass", "pcm_choir", "pcm_breath_noise",
    "pcm_bell", "pcm_mallet", "pcm_wind", "pcm_brass", "pcm_strings",
    "pcm_plucked", "pcm_acoustic_bass", "pcm_piano", "pcm_organ",
    "pcm_epiano_clav", "pcm_percussion",
)
KEY_MODES = {
    0: "Whole", 1: "Dual", 2: "Split", 3: "Separate", 4: "Whole-S",
    5: "Dual-S", 6: "Split-US", 7: "Split-LS", 8: "Separate-S",
}
PCM_1 = {2, 3, 5, 6}
PCM_2 = {4, 5, 6}
WAVES = {}
for _class, _numbers in {
    "mallet": (1, 2, 3, 4), "percussion": (5, 7, 11, 86),
    "plucked": (8, 9, 20, 23, 24, 25, 26, 47, 59, 85),
    "bell": (12, 13, 69), "glass": (68, 73, 84),
    "acoustic_bass": (15, 22, 27, 28, 29, 30, 55, 56, 57),
    "piano": (16, 17, 18, 19), "epiano_clav": (51, 52, 53, 54),
    "organ": (21, 48, 49, 50),
    "wind": (31, 32, 33, 34, 35, 37, 38, 63, 64, 74),
    "brass": (39, 40, 41, 42),
    "strings": (43, 44, 45, 46, 60, 61, 92, 96),
    "choir": (65, 66, 67, 71, 75),
    "breath_noise": (70, 76, 78, 80, 95), "digital": (72,),
}.items():
    WAVES.update({number: _class for number in _numbers})


def patch_fields(patch: bytes) -> dict[str, str]:
    """Reproduce the CSV's rounded fields from one decoded 448-byte patch."""
    if len(patch) != PATCH_SIZE:
        raise ValueError("expected a 448-byte patch")
    blocks = [patch[i:i + 64] for i in range(0, PATCH_SIZE, 64)]
    mode = blocks[6][18]
    parts = []
    for tone, (first, second, common) in enumerate(
        ((blocks[0], blocks[1], blocks[2]), (blocks[3], blocks[4], blocks[5]))
    ):
        if tone and mode in (0, 4):
            continue
        structure, mute = common[10], common[46]
        for partial, bit, pcm_structures in (
            (first, 1, PCM_1), (second, 2, PCM_2)
        ):
            if mute <= 3 and mute != 3 and not mute & bit:
                continue
            if partial[35] == 0:
                continue
            is_pcm = structure in pcm_structures and partial[7] <= 99
            sound_class = WAVES.get(partial[7] + 1, "other_pcm") if is_pcm else "synth"
            parts.append((partial, partial[35], sound_class))
    if not parts:
        parts = [(blocks[0], 1, "synth")]
    total = sum(weight for _, weight, _ in parts)

    def mean(offset: int) -> float:
        return sum(partial[offset] * weight for partial, weight, _ in parts) / total

    shares = defaultdict(float)
    for _, weight, sound_class in parts:
        shares[sound_class] += weight / total
    result = {
        "name": patch_name(patch),
        "key_mode": KEY_MODES.get(mode, "invalid"),
        "structure_up": str(blocks[2][10] + 1),
        "structure_lo": str(blocks[5][10] + 1),
        "pcm_share": str(round(1 - shares["synth"], 2)),
        "saw_share": str(round(mean(6), 2)),
        "pitch_semitone_offset": str(round(mean(0) + blocks[6][22] - 24, 1)),
    }
    for field, offset in (
        ("tva_attack", 39), ("tva_release", 43), ("tva_sustain", 47),
        ("tvf_cutoff", 13), ("tvf_resonance", 14), ("tvf_env_depth", 18),
        ("pulse_width", 8),
    ):
        result[field] = str(round(mean(offset), 1))
    for sound_class in (
        "glass", "choir", "breath_noise", "bell", "mallet", "wind",
        "brass", "strings", "plucked", "acoustic_bass", "piano",
        "organ", "epiano_clav", "percussion",
    ):
        result[f"pcm_{sound_class}"] = str(round(shares[sound_class], 2))
    return result


def fingerprint(fields: dict[str, str]) -> str:
    payload = json.dumps([fields[field] for field in FIELDS], ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def build_index(csv_path: Path) -> dict:
    entries = defaultdict(list)
    with csv_path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        required = set(FIELDS) | {"bank_dump", "slot", "a4_common_tags", "d05_specific_tags", "natural_source"}
        if not required <= set(reader.fieldnames or ()):
            raise ValueError(f"missing CSV columns: {sorted(required - set(reader.fieldnames or ()))}")
        for row in reader:
            entries[fingerprint(row)].append({
                "bank_dump": int(row["bank_dump"]), "slot": int(row["slot"]),
                "a4_common_tags": row["a4_common_tags"],
                "d05_specific_tags": row["d05_specific_tags"],
                "natural_source": row["natural_source"],
            })
    return {"schema": 1, "fields": FIELDS,
            "source_sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
            "entries": dict(entries)}


def match(index: dict, patch: bytes) -> tuple[str, list[dict]]:
    candidates = index["entries"].get(fingerprint(patch_fields(patch)), [])
    if not candidates:
        return "unmatched", []
    tag_sets = {(row["a4_common_tags"], row["d05_specific_tags"], row["natural_source"])
                for row in candidates}
    return ("matched" if len(tag_sets) == 1 else "conflict"), candidates


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--check", type=Path, help="directory of local .syx files to measure coverage")
    args = parser.parse_args()
    index = build_index(args.csv)
    args.output.write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")) + "\n")
    summary = {"csv_rows": sum(map(len, index["entries"].values())),
               "fingerprints": len(index["entries"]),
               "colliding_fingerprints": sum(len(v) > 1 for v in index["entries"].values()),
               "conflicting_fingerprints": sum(len({(r["a4_common_tags"], r["d05_specific_tags"], r["natural_source"])
                                                   for r in v}) > 1 for v in index["entries"].values())}
    if args.check:
        counts = defaultdict(int)
        for source in args.check.rglob("*.syx"):
            try:
                patches, _, _ = read_patches(source.read_bytes(), strict=True)
            except (OSError, ValueError):
                counts["unreadable_files"] += 1
                continue
            for patch in patches:
                status, _ = match(index, patch)
                counts[status] += 1
        summary["local_check"] = dict(counts)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
