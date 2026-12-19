"""Local tag reviews and catalogue candidates for the terminal converter."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import patch_tag_index


A4 = "A4 Common"
D05 = "D-05 Specific"
FIELDS = {A4: "a4_common_tags", D05: "d05_specific_tags"}
ALIASES = {"Sound Fx": "Sound FX", "Hihat": "Hi-Hat"}
D05_TAGS = ("Arp/Seq", "Bell/Mallet", "Breath/Air", "Choir", "Ethnic", "Glassy",
            "Natural", "Organ", "Pluck", "Split", "Wind")


def candidate_tags(row):
    return frozenset((category, ALIASES.get(tag, tag))
                     for category, field in FIELDS.items()
                     for tag in row[field].split("|") if tag)


class TagReview:
    def __init__(self, index_path, save_path, a4_tags):
        self.save_path = save_path
        self.saved = {}
        self.drafts = {}
        self.index = None
        self.index_error = ""
        self.saved_error = ""
        self.cache = {}
        self.categories = {A4: list(a4_tags), D05: list(D05_TAGS)}
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
            if index["schema"] != 1 or tuple(index["fields"]) != patch_tag_index.FIELDS:
                raise ValueError("unsupported tag index schema")
            tags = {tag for rows in index["entries"].values() for row in rows
                    for tag in candidate_tags(row)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            self.index_error = f"Tag index error · {exc}"
        else:
            self.index = index
            for category, tag in sorted(tags):
                if tag not in self.categories[category]:
                    self.categories[category].append(tag)

        try:
            saved = json.loads(save_path.read_text(encoding="utf-8"))
            if saved["schema"] != 1:
                raise ValueError("unsupported review file schema")
            self.saved = {key: self.decode_tags(row) for key, row in saved["patches"].items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            self.saved_error = f"Saved tag error · {exc}"

    def decode_tags(self, row):
        tags = set()
        for category in FIELDS:
            names = row[category]
            if not isinstance(names, list) or not all(isinstance(name, str) and name for name in names):
                raise ValueError(f"invalid tags for {category}")
            tags.update((category, name) for name in names)
            for name in names:
                if name not in self.categories[category]:
                    self.categories[category].append(name)
        return frozenset(tags)

    def candidates(self, patch):
        if self.index is None:
            return ("Index error" if self.index_error else "Unmatched"), frozenset()
        if patch.review_id not in self.cache:
            try:
                status, rows = patch_tag_index.match(self.index, patch.source_bytes)
                result = {
                    "matched": ("Candidate", candidate_tags(rows[0]) if rows else frozenset()),
                    "conflict": (f"Conflict ({len(rows)} matches)", frozenset()),
                    "unmatched": ("Unmatched", frozenset()),
                }[status]
            except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
                result = f"Tag match error · {exc}", frozenset()
            self.cache[patch.review_id] = result
        return self.cache[patch.review_id]

    def tags(self, patch):
        if patch.review_id in self.drafts:
            return self.drafts[patch.review_id]
        if patch.review_id in self.saved:
            return self.saved[patch.review_id]
        return self.candidates(patch)[1]

    def status(self, patch):
        status, _ = self.candidates(patch)
        if patch.review_id in self.drafts:
            return f"Draft · {status}"
        if patch.review_id in self.saved:
            return f"Verified · {'Matched' if status == 'Candidate' else status}"
        return status

    def toggle(self, patch, tag):
        tags = self.tags(patch) ^ {tag}
        original = self.saved.get(patch.review_id)
        if original is None:
            original = self.candidates(patch)[1]
        if tags == original:
            self.drafts.pop(patch.review_id, None)
        else:
            self.drafts[patch.review_id] = tags

    def save(self, patch=None):
        updates = self.drafts.copy() if patch is None else {patch.review_id: self.tags(patch)}
        if not updates:
            return 0
        if self.saved_error:
            raise OSError(self.saved_error)
        combined = {**self.saved, **updates}
        data = {"schema": 1, "patches": {
            key: {category: sorted(name for group, name in tags if group == category)
                  for category in FIELDS} for key, tags in combined.items()
        }}
        pending = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.save_path.parent,
                                    prefix=f".{self.save_path.name}.", delete=False) as file:
                pending = Path(file.name)
                json.dump(data, file, ensure_ascii=False, indent=2, sort_keys=True)
                file.write("\n")
            pending.replace(self.save_path)
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)
        self.saved = combined
        for key in updates:
            self.drafts.pop(key, None)
        return len(updates)
