#!/usr/bin/env python3
"""Convert one complete Roland DT1 bank into a native Analog Four MKI project."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .build_two_patch_project import build_project
from .d05_import import BANK_PATCH_COUNT, EXTENSIONS, REVERB_COUNT, REVERB_INDEX, patch_name, read_patches
from .d05_to_a4 import sound_record


def conversion_details(patch, name, reverbs):
    original = patch_name(patch)
    warnings = [
        "Upper and lower tone names are reset to spaces on recall.",
        f"Extension bytes are reset to zero on recall ({sum(bool(patch[i]) for i in EXTENSIONS)} nonzero in source).",
        "TXCH, RXCH and TXPC are reset to BASE, OFF and OFF on recall "
        f"(source raw values {patch[421]}, {patch[422]}, {patch[423]}).",
    ]
    if original != name:
        warnings.append("The Roland patch name is rebuilt from the exported A4 Sound name on recall.")
    reverb_type = patch[REVERB_INDEX] + 1
    custom = None
    if 17 <= reverb_type <= 32:
        digest = sha256(reverbs[reverb_type - 17]).hexdigest() if reverbs else None
        custom = {"type": reverb_type, "definition_sha256": digest}
        warnings.append(f"Custom reverb {reverb_type} requires the matching definition on the Roland. "
                        "The project retains the type number and omits the definition.")
    return original, custom, warnings


def convert(bank, template, *, with_kits):
    patches, reverbs, _ = read_patches(bank, strict=True)
    if len(patches) != BANK_PATCH_COUNT or len(reverbs) != REVERB_COUNT:
        raise ValueError("expected one complete 64-patch bank with all 16 custom reverb blocks")

    records = []
    mapping = []
    for index, patch in enumerate(patches, 1):
        record, name = sound_record(patch)
        records.append(record)
        original, custom, warnings = conversion_details(patch, name, reverbs)
        mapping.append({
            "source_patch": index, "original_name": original, "exported_name": name,
            "pool_slot": index, "kit_slot": index if with_kits else None,
            "sound_sha256": sha256(record).hexdigest(),
            "custom_reverb": custom, "warnings": warnings,
        })
    project = build_project(template, records, with_kits=with_kits)
    manifest = {
        "schema_version": 1,
        "mode": "pool-and-kits" if with_kits else "pool-only",
        "bank_sha256": sha256(bank).hexdigest(),
        "template_sha256": sha256(template).hexdigest(),
        "project_sha256": sha256(project).hexdigest(),
        "patches": mapping,
    }
    return project, manifest


def write_bundle(output, project, manifest, *, archive=None):
    if output.exists() or output.is_symlink():
        raise ValueError(f"output directory already exists: {output}")
    # Publish the project and its manifest together after all validation.
    with TemporaryDirectory(dir=output.parent) as temp:
        bundle = Path(temp) / "bundle"
        bundle.mkdir()
        (bundle / "project.bin").write_bytes(project)
        (bundle / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        if archive is not None:
            name, contents = archive
            (bundle / name).write_bytes(contents)
        bundle.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bank", type=Path, help="complete 64-patch Roland DT1 .syx")
    parser.add_argument("template", type=Path, help="expanded version-23 project template")
    parser.add_argument("-o", "--output", required=True, type=Path,
                        help="new directory for project.bin and manifest.json")
    parser.add_argument("--with-kits", action="store_true", help="generate Kits 1–64 linked to the matching Pool slots")
    args = parser.parse_args()
    output = args.output
    try:
        if output.exists() or output.is_symlink():
            raise ValueError(f"output directory already exists: {output}")
        project, manifest = convert(args.bank.read_bytes(), args.template.read_bytes(),
                                    with_kits=args.with_kits)
        write_bundle(output, project, manifest)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(output / "project.bin")
    print(output / "manifest.json")


if __name__ == "__main__":
    main()
