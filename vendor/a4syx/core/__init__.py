"""Envelope + 7-bit codec shared by every object type (sound, kit, pattern, ...)."""
from .codec import Message, dec7, enc7, split_messages, MFR, TYPE_KIT, TYPE_SOUND, TYPE_PATTERN, TYPE_SONG, TYPE_GLOBAL, TYPE_UNK57
