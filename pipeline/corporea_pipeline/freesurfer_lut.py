"""Read FreeSurfer's colour lookup table: label number to structure name and display colour.

SynthSeg writes label numbers. What each number means is defined by FreeSurfer's own
``FreeSurferColorLUT.txt``, shipped in ``$FREESURFER_HOME``. Rule 2 says a structure name is
a cited lookup, never code, so this module only parses that file. It is read from the local
FreeSurfer install at run time and never copied into the repository: the file is part of
FreeSurfer, under FreeSurfer's licence, and the SHA-256 recorded with every export pins
exactly which version of it named the structures.

File format, one entry per line: ``<label> <name> <R> <G> <B> <A>``, colours 0 to 255.
Lines starting with ``#`` and blank lines are comments. The ``A`` column is not an opacity
for our purposes (FreeSurfer writes 0 for nearly every entry), so it is read and ignored.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Final

__all__ = ["LutEntry", "ColourLut", "LutError", "parse_lut", "base_structure_name"]

_SIDE_PREFIXES: Final[tuple[str, ...]] = ("Left-", "Right-", "ctx-lh-", "ctx-rh-")


class LutError(ValueError):
    """The text is not a FreeSurfer colour lookup table."""


@dataclass(frozen=True)
class LutEntry:
    label: int
    name: str
    rgb: tuple[int, int, int]


@dataclass(frozen=True)
class ColourLut:
    entries: dict[int, LutEntry]
    sha256: str
    source: str

    def __getitem__(self, label: int) -> LutEntry:
        return self.entries[label]

    def __contains__(self, label: object) -> bool:
        return label in self.entries


def parse_lut(text: str, *, source: str) -> ColourLut:
    """Parse the LUT text. ``source`` says where it came from, for provenance."""
    entries: dict[int, LutEntry] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 5:
            raise LutError(f"line {number}: expected '<label> <name> <R> <G> <B> [A]'")
        try:
            label = int(parts[0])
            rgb = (int(parts[2]), int(parts[3]), int(parts[4]))
        except ValueError as exc:
            raise LutError(f"line {number}: label and colour must be integers") from exc
        if not all(0 <= c <= 255 for c in rgb):
            raise LutError(f"line {number}: colour component outside 0..255")
        if label in entries:
            raise LutError(f"line {number}: label {label} defined twice")
        entries[label] = LutEntry(label, parts[1], rgb)
    if not entries:
        raise LutError("no entries found")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return ColourLut(entries=entries, sha256=digest, source=source)


def base_structure_name(name: str) -> str:
    """The structure name with its hemisphere prefix removed: ``Left-Thalamus`` to ``Thalamus``.

    Used only to put the left and right copies of one structure under one legend row. It
    changes no meaning: the prefixes are FreeSurfer's own naming convention, and the side is
    still recorded per label in the export.
    """
    for prefix in _SIDE_PREFIXES:
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name
