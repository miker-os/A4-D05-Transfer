"""Decode curses and terminal keyboard input."""

import ctypes
from dataclasses import dataclass
import curses
import os
import re
import sys

SHIFT_UP, SHIFT_DOWN = "shift-up", "shift-down"
SHIFT_LEFT, SHIFT_RIGHT = "shift-left", "shift-right"
CSI_ARROWS = {"A": curses.KEY_UP, "B": curses.KEY_DOWN,
              "C": curses.KEY_RIGHT, "D": curses.KEY_LEFT}
CSI_SHIFT_ARROWS = dict(zip(CSI_ARROWS, (SHIFT_UP, SHIFT_DOWN, SHIFT_RIGHT, SHIFT_LEFT)))
SHIFTED_ARROWS = dict(zip(CSI_ARROWS.values(), CSI_SHIFT_ARROWS.values()))
ENTER = ("\n", "\r", curses.KEY_ENTER)


TAB = ("\t", curses.KEY_BTAB)
DELETE = (curses.KEY_DC, curses.KEY_BACKSPACE, "\x7f", "\b")
SHORTCUT_ACTIONS = {
    "?": "help", "]": "play", "r": "preview_routes",
    curses.KEY_F2: "save_tags", curses.KEY_F5: "reload_sources",
    "a": "stage_bank", "b": "move_sounds", "u": "undo_move", "w": "return_sounds",
    "i": "input_errors", "e": "preview_file", "q": "quit", " ": "space",
}


@dataclass(frozen=True)
class KeyAction:
    name: str
    key: str | int
    pane: int | None = None


def translate_key(key, context, pane_shortcuts):
    """Route contextual input before interpreting global shortcuts."""
    if context != "main" and (context != "search" or key not in TAB):
        return KeyAction(context, key)
    if isinstance(key, str):
        key = key.lower()
    if key in pane_shortcuts:
        return KeyAction("focus", key, pane_shortcuts[key])
    if key in TAB:
        return KeyAction("tab", key)
    if key in ENTER:
        return KeyAction("confirm", key)
    if key in DELETE:
        return KeyAction("delete", key)
    return KeyAction(SHORTCUT_ACTIONS.get(key, "navigate"), key)


def native_shift_reader():
    """Inspect local macOS modifiers when a terminal sends a plain arrow code."""
    if sys.platform != "darwin" or os.environ.get("SSH_CONNECTION"):
        return None
    try:
        framework = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        flags = framework.CGEventSourceFlagsState
    except (OSError, AttributeError):
        return None
    flags.argtypes = [ctypes.c_int32]
    flags.restype = ctypes.c_uint64
    # Combined login session state, kCGEventFlagMaskShift.
    return lambda: bool(flags(0) & 0x00020000)


def decode_keyboard_event(sequence):
    """Normalize escape-encoded key presses. Ignore key releases."""
    match = re.fullmatch(r"([0-9:]*)?(?:;([0-9]+)(?::([123]))?)?(?:;([0-9:]+))?([u~ABCDHFZQR])", sequence)
    if not match:
        return None
    code, modifiers, event, associated_text, final = match.groups()
    modifiers = (int(modifiers or "1") - 1) & 0x3f
    code = int((code or "0").split(":")[0] or "0")
    shifted = bool(modifiers & 1)
    if event == "3":
        return None
    if final in CSI_ARROWS:
        return CSI_SHIFT_ARROWS[final] if modifiers == 1 else CSI_ARROWS[final] if not modifiers else None
    if final == "R":
        return curses.KEY_F3 if code in (0, 1) and associated_text is None else None
    if final in "HFZQ":
        return {"H": curses.KEY_HOME, "F": curses.KEY_END, "Z": curses.KEY_BTAB,
                "Q": curses.KEY_F2}[final]
    if final == "~":
        if code == 27 and associated_text and associated_text.isascii() and associated_text.isdecimal():
            # xterm modifyOtherKeys sends CSI 27;modifier;codepoint~.
            code, associated_text = int(associated_text), None
        else:
            return {1: curses.KEY_HOME, 3: curses.KEY_DC, 4: curses.KEY_END,
                    5: curses.KEY_PPAGE, 6: curses.KEY_NPAGE, 7: curses.KEY_HOME, 8: curses.KEY_END,
                    12: curses.KEY_F2, 13: curses.KEY_F3, 15: curses.KEY_F5}.get(code)
    if code == 32 and modifiers == 1:
        return " " if event != "2" else None
    if code == 9:
        return curses.KEY_BTAB if shifted else "\t"
    if code in (13, 27, 127):
        return {13: "\r", 27: "\x1b", 127: curses.KEY_BACKSPACE}[code]
    if modifiers & ~1:
        return None
    if associated_text:
        return "".join(chr(int(value)) for value in associated_text.split(":"))
    if 32 <= code < 0x110000 and not 57344 <= code <= 63743:
        value = chr(code)
        return value.upper() if shifted else value
    return None


class Keyboard:
    def __init__(self, screen):
        self.screen = screen
        self.pending_keys = []
        self.read_native_shift = native_shift_reader()

    def read_csi(self):
        """Read the bytes after Escape, stopping at the first CSI final byte."""
        sequence = []
        self.screen.timeout(25)
        try:
            for _ in range(96):
                part = self.screen.get_wch()
                sequence.append(part)
                if not isinstance(part, str):
                    break
                if len(sequence) == 1:
                    if part != "[":
                        break
                elif "@" <= part <= "~":
                    return "".join(sequence[1:]), sequence
        except curses.error:
            pass
        finally:
            self.screen.timeout(-1)
        return None, sequence

    def read_terminal_key(self):
        if self.pending_keys:
            return self.pending_keys.pop(0)
        key = self.screen.get_wch()
        if isinstance(key, int):
            if key in (curses.KEY_SR, curses.KEY_SF):
                return SHIFT_UP if key == curses.KEY_SR else SHIFT_DOWN
            shifts = {b"kUP": SHIFT_UP, b"kDN": SHIFT_DOWN,
                      b"kLFT": SHIFT_LEFT, b"kRIT": SHIFT_RIGHT,
                      b"KEY_SLEFT": SHIFT_LEFT, b"KEY_SRIGHT": SHIFT_RIGHT}
            return shifts.get(curses.keyname(key), key)
        if key != "\x1b":
            return key
        report, rest = self.read_csi()
        if report is not None:
            return decode_keyboard_event(report)
        self.pending_keys.extend(rest)
        return key

    def read_key(self):
        while True:
            key = self.read_terminal_key()
            if key is not None:
                # Terminal.app may forward Shift+Up/Down as ordinary arrows.
                # Preserve explicit terminal modifiers and repair only plain arrows.
                if (key in SHIFTED_ARROWS and self.read_native_shift
                        and self.read_native_shift()):
                    return SHIFTED_ARROWS[key]
                return key

