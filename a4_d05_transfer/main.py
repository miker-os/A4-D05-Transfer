#!/usr/bin/env python3
"""Browse Roland D-05 patches and export Analog Four projects from a terminal."""

import argparse
import curses
import json
import locale
from pathlib import Path
import sys

from a4_d05_transfer import APP_NAME, APP_VERSION
from a4_d05_transfer.keyboard import Keyboard
from a4_d05_transfer.rendering import Renderer
from a4_d05_transfer.workflow import ROOT, Workflow


def load_logo_art():
    directory = Path(__file__).with_name("logos")
    return (
        json.loads((directory / "terminal-header.json").read_text(encoding="utf-8")),
        json.loads((directory / "terminal-header-plain.json").read_text(encoding="utf-8")),
    )


def run(screen, d05_in, a4_in, output_dir, tag_index=None, tag_reviews=None):
    workflow = Workflow(d05_in, a4_in, output_dir, tag_index, tag_reviews)
    keyboard = Keyboard(screen)
    renderer = Renderer(screen, workflow, *load_logo_art())
    screen.keypad(True)
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    renderer.initialize_colors()

    while True:
        workflow.update_plan()
        renderer.draw()
        if not workflow.handle(keyboard.read_key()):
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    parser.add_argument("--d05-in", type=Path, default=ROOT / "D05_IN", help="folder containing Roland .syx files")
    parser.add_argument("--a4-in", type=Path, default=ROOT / "A4_IN", help="folder containing Analog Four .afprj files")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "build" / "terminal-exports",
                        help="parent folder for exported project bundles")
    parser.add_argument("--tag-index", type=Path, help="candidate tag index JSON")
    parser.add_argument("--tag-reviews", type=Path, help="local verified tag reviews JSON")
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("launch the converter in an interactive terminal")
    if locale.nl_langinfo(locale.CODESET).lower().replace("-", "") != "utf8":
        for encoding in ("C.UTF-8", "en_US.UTF-8"):
            try:
                locale.setlocale(locale.LC_CTYPE, encoding)
                break
            except locale.Error:
                continue
        else:
            parser.error("launch with a UTF-8 locale to display the terminal interface")
    curses.wrapper(
        run, args.d05_in.resolve(), args.a4_in.resolve(), args.output_dir.resolve(),
        args.tag_index, args.tag_reviews,
    )


if __name__ == "__main__":
    main()
