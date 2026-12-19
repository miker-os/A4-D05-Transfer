"""Read and compare local Bobby Blues-style D-50 patch lists."""

from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path


DEFAULT_CATALOGUE = Path(__file__).with_name("roland_d50_aggregated_patches.csv")
COLUMNS = ("Manufacturer / Author", "Soundbank", "Patch Position", "Patch Name")
POSITION = re.compile(r"([A-Z]+)-([1-8])([1-8])")
SLOTS = 64
SOURCE = "https://bobbyblues.recup.ch/roland_d-50/d-50_soundbanks.html"
FACTORY = "https://bobbyblues.recup.ch/roland_d-50/soundbanks/PN-D50-00.html"
CAPTURE = "https://bobbyblues.recup.ch/roland_d-50/soundbanks/MIDImouse_Capture2.html"


def name_key(name):
    return " ".join(name.casefold().split())


def identifier_key(name):
    return "".join(char for char in name.casefold() if char.isalnum())


def position_label(slot):
    return f"{slot // 8 + 1}{slot % 8 + 1}"


@dataclass
class Entry:
    author: str
    title: str
    bank_id: str
    section: str
    slots: dict[int, str]
    issue: str | None

    def label(self):
        return {
            "author": self.author, "soundbank": self.title,
            "bank_id": self.bank_id or None, "section": self.section or None,
        }

    def aliases(self):
        aliases = {self.title, f"{self.author} {self.title}", self.bank_id}
        code = re.match(r'^"*([A-Za-z][A-Za-z0-9-]*\d[A-Za-z0-9-]*)(?:\s|"|$)', self.title)
        if code:
            aliases.add(code[1])
        if self.section:
            aliases.add(f"{self.title} {self.section}")
        return {identifier_key(alias) for alias in aliases if identifier_key(alias)}


class Catalogue:
    def __init__(self, path):
        groups = defaultdict(list)
        row_count = 0
        with path.open(encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file, strict=True)
            if not set(COLUMNS).issubset(reader.fieldnames or ()):
                raise ValueError(f"{path}: expected CSV columns {', '.join(COLUMNS)}")
            for row in reader:
                row_count += 1
                if None in row or any(row[column] is None for column in COLUMNS):
                    raise ValueError(f"{path}: invalid CSV row ending at line {reader.line_num}")
                author, title, position, name = (row[column].strip() for column in COLUMNS)
                if not author or not title:
                    raise ValueError(f"{path}: missing bank identity at line {reader.line_num}")
                groups[author, title, (row.get("Bank ID") or "").strip()].append((position, name))
        if not groups:
            raise ValueError(f"{path}: catalogue is empty")

        self.entries = []
        self.aliases = defaultdict(set)
        other_positions = 0
        for (author, title, bank_id), rows in groups.items():
            sections = defaultdict(list)
            for position, name in rows:
                match = POSITION.fullmatch(position.upper())
                if match is None:
                    other_positions += 1
                    continue
                section, group, number = match.groups()
                sections[section].append(((int(group) - 1) * 8 + int(number) - 1, name_key(name)))
            for section, pairs in (sections or {"": []}).items():
                slots = dict(pairs)
                issue = None
                if len(slots) != len(pairs):
                    issue = "repeated positions without distinct bank identifiers"
                    slots = {}
                elif len(slots) != SLOTS or not all(slots.values()):
                    issue = "missing positions or patch names"
                elif len(set(slots.values())) < 2:
                    issue = "fewer than two distinct patch names"
                entry = Entry(author, title, bank_id, section, slots, issue)
                for alias in entry.aliases():
                    self.aliases[alias].add(len(self.entries))
                self.entries.append(entry)

        self.metadata = {
            "path": str(path),
            "rows": row_count,
            "listings": len(groups),
            "eligible_banks": sum(entry.issue is None for entry in self.entries),
            "ignored_non_patch_position_rows": other_positions,
            "ineligible_banks": [
                {**entry.label(), "reason": entry.issue, "usable_positions": len(entry.slots)}
                for entry in self.entries if entry.issue
            ],
            "limits": [
                "Confirmation is relative to this local CSV and its ordered patch names.",
                "The catalogue contains names and positions, so it cannot verify patch parameters or reverb bytes.",
                "Only separately identified sets of 64 named positions can confirm a bank.",
            ],
        }
        if path == DEFAULT_CATALOGUE.resolve():
            self.metadata["source_audit"] = {
                "commercial_index": SOURCE,
                "factory_preload": FACTORY,
                "partial_listing_example": CAPTURE,
                "findings": [
                    "PN-D50-00 agrees with all 64 published patch positions and names; "
                    "its 32 numbered reverb names are separate from the patch positions.",
                    "Capture! soundbank 2 has 41 named patches on the site and 45 CSV rows, "
                    "including empty-grid text parsed as patch names.",
                    "The ManyMIDI listings have 1,064 and 1,200 CSV rows with repeated "
                    "positions, while the site lists 1,037 and 1,157 patches in separate banks.",
                    "This CSV is a spot-checked aggregation with unverified coverage of the live catalogue.",
                ],
            }

    def hints(self, parts):
        return {part: self.aliases[identifier_key(part)] for part in parts
                if identifier_key(part) in self.aliases}

    def match(self, names, hints):
        observed = tuple(name_key(name) for name in names)
        counts = Counter(observed)
        counts.pop("", None)
        exact = set()
        candidates = []
        hinted = set().union(*hints) if hints else set()
        compatible = set.intersection(*hints) if hints else set()
        for index, entry in enumerate(self.entries):
            matching = [
                slot for slot, expected in entry.slots.items()
                if expected and expected == observed[slot]
            ]
            if entry.issue is None and len(matching) == SLOTS:
                exact.add(index)
            overlap = sum((counts & Counter(name for name in entry.slots.values() if name)).values())
            if index in hinted or len(matching) >= 2 or overlap >= 2:
                candidates.append((index, matching, overlap))

        confirmed = None
        if hints and not compatible:
            status = "ambiguous_match"
            reason = "Recognized bank identifiers conflict."
        else:
            remaining = exact & compatible if hints else exact
            if len(remaining) == 1:
                status = "confirmed"
                confirmed = remaining.pop()
                reason = "All 64 names match by position"
                reason += " and agree with the recognized bank identifier." if hints else "."
            elif len(remaining) > 1:
                status = "ambiguous_match"
                reason = "Multiple catalogue entries have the same ordered names."
            elif hinted or candidates:
                status = "catalogue_mismatch"
                reason = "No eligible ordered patch list agrees with the available evidence."
            else:
                status = "no_catalogue_match"
                reason = "No bank identifier or multiple patch-name matches were found."

        candidates.sort(key=lambda item: (-len(item[1]), -item[2], item[0]))
        priority = exact | hinted
        nearby = [item for item in candidates if item[0] not in priority]
        selected = [item for item in candidates if item[0] in priority] + nearby[:5]
        return {
            "status": status, "reason": reason,
            "confirmed_entry": self.entries[confirmed].label() if confirmed is not None else None,
            "candidates": [self.evidence(index, matching, overlap, observed, hinted)
                           for index, matching, overlap in selected],
            "omitted_candidate_count": max(0, len(nearby) - 5),
        }

    def evidence(self, index, matching, overlap, observed, hinted):
        entry = self.entries[index]
        return {
            **entry.label(), "identifier_match": index in hinted,
            "catalogue_limit": entry.issue, "matched_position_count": len(matching),
            "name_overlap_count": overlap,
            "matched_positions": [position_label(slot) for slot in sorted(matching)],
            "mismatches": [
                {"position": position_label(slot), "expected": expected, "observed": observed[slot]}
                for slot, expected in sorted(entry.slots.items()) if expected != observed[slot]
            ],
        }
