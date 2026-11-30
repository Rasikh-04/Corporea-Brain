"""What each value in a dataset's lesion mask means, where that meaning comes from, and its colour.

A lesion mask is an integer volume; the integers mean whatever the dataset's documentation
says. This registry is the one place that mapping lives, and every entry carries the source
it was read from. Where no source has been read, the name says ``NEEDS_SOURCE`` (rule 2): a
blank someone fills in is correct, a plausible guess is not.

Colours are display choices, not clinical facts. One finding category always gets the same
colour, in every case and in both viewer modes, so a doctor learns it once. They are kept
saturated and away from the grey and white of brain tissue so a finding stands out against
the anatomy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = ["FindingCategory", "DATASET_FINDINGS", "UnknownMaskValueError", "categories_for"]


@dataclass(frozen=True)
class FindingCategory:
    key: str
    name: str
    rgb: tuple[int, int, int]
    source: str


class UnknownMaskValueError(ValueError):
    """The mask holds a value the registry has no meaning for. It is never silently dropped."""


_CT_ICH_SOURCE: Final[str] = (
    "PhysioNet CT-ICH v1.3.1, Read_me.txt: 'The radiologists also delineated the ICH regions "
    "in each slice.' Measured over all 75 masks (2026-11-30): the 36 non-empty masks store "
    "int16 -32768/32767 with a scale that reads back as 0 and 254.99999994, so the outline "
    "value is 255 after rounding. (A first survey truncated it to 254; rounding is correct.)"
)

_BRATS_SOURCE: Final[str] = (
    "NEEDS_SOURCE: de Verdier et al. 2024 (arXiv:2405.18368) name four sub-regions (ET, SNFH, "
    "NETC, RC) but do not state which integer is which. Confirm against the BraTS 2024 data "
    "description before naming these."
)

DATASET_FINDINGS: Final[dict[str, dict[int, FindingCategory]]] = {
    "ct-ich": {
        255: FindingCategory(
            key="intracranial-haemorrhage",
            name="Intracranial haemorrhage (radiologist outline)",
            rgb=(230, 25, 45),
            source=_CT_ICH_SOURCE,
        ),
    },
    "brats-gli-2024": {
        value: FindingCategory(
            key=f"brats-label-{value}",
            name=f"Tumour sub-region, label {value} (name NEEDS_SOURCE)",
            rgb=rgb,
            source=_BRATS_SOURCE,
        )
        for value, rgb in (
            (1, (230, 25, 45)),
            (2, (60, 180, 75)),
            (3, (255, 225, 25)),
            (4, (0, 130, 200)),
        )
    },
}


def categories_for(dataset: str, values_present: set[int]) -> dict[int, FindingCategory]:
    """The categories for every non-zero value present, or an error naming the unknown ones."""
    if dataset not in DATASET_FINDINGS:
        raise UnknownMaskValueError(
            f"no finding registry for dataset {dataset!r}; known: {sorted(DATASET_FINDINGS)}"
        )
    table = DATASET_FINDINGS[dataset]
    unknown = sorted(v for v in values_present if v != 0 and v not in table)
    if unknown:
        raise UnknownMaskValueError(
            f"mask values {unknown} have no meaning recorded for {dataset!r}. Add them to the "
            "registry with a source rather than dropping them (rule 4)."
        )
    return {v: table[v] for v in sorted(values_present) if v != 0}
