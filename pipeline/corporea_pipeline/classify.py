"""Stage 0: decide what a series is, from its metadata, with the evidence shown.

``docs/06-IMAGING_PIPELINE.md`` stage 0, and the Step 1 guide p. 3: decide the modality from
metadata, never from a file name; start with plain rules over ``Modality``, ``ImageType``,
``ScanningSequence``, ``RepetitionTime``, ``EchoTime``, ``InversionTime``,
``SeriesDescription`` and ``ContrastBolusAgent``, and add a learned classifier only where the
rules demonstrably fail (that addition needs an ADR).

The three safety rules from ``docs/05-DATA_MODEL.md``, and where each is enforced:

1. **The guess is always displayed, never applied silently.** ``Classification`` always
   carries a confidence and the evidence it rests on, and ``UNKNOWN`` is a real answer.
2. **The user can always correct it.** ``Classification.corrected`` returns a new record with
   ``method="manual"`` and ``corrected_by_user=True``; the original is never edited in place.
3. **Every assignment is logged with method and confidence**, so accuracy can be measured.

The series description is read and never kept
---------------------------------------------
``SeriesDescription`` is free text typed at the scanner, and it is a known place for patient
names to appear (``docs/06`` stage 2 failure modes). It is the only text this module reads.
Evidence strings name *which keyword list* matched, from the fixed lists below, never the
text that matched it, so no evidence string can carry PHI. A test seeds a patient name into
the description and asserts it never reaches the output.

The numeric thresholds are provisional
--------------------------------------
They are the Step 1 guide's "typical starting point (tune on your own scans)": short TR and
short TE for T1, long TR and long TE for T2, long inversion time with long TE for FLAIR. They
are MR physics conventions, not clinical facts, but the exact boundaries are ours and are
expected to move once the labelled evaluation set exists. Each is one named constant.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Final

__all__ = [
    "Sequence",
    "AcquisitionTags",
    "Classification",
    "classify",
    "T1_MAX_TR_MS",
    "T1_MAX_TE_MS",
    "T2_MIN_TR_MS",
    "T2_MIN_TE_MS",
    "FLAIR_MIN_TI_MS",
    "FLAIR_MIN_TE_MS",
    "IR_GRADIENT_ECHO_MAX_TE_MS",
]

log = logging.getLogger(__name__)

# Provisional. See the module docstring. Milliseconds, as DICOM stores them.
T1_MAX_TR_MS: Final[float] = 1000.0
T1_MAX_TE_MS: Final[float] = 30.0
T2_MIN_TR_MS: Final[float] = 1500.0
T2_MIN_TE_MS: Final[float] = 60.0
FLAIR_MIN_TI_MS: Final[float] = 1500.0
FLAIR_MIN_TE_MS: Final[float] = 60.0
# An inversion-prepared gradient echo (MPRAGE and its vendor equivalents) has a long TR and
# an inversion time, and is still T1-weighted. Its echo time is very short, which is what
# separates it from FLAIR. Without this, the most common research T1 would read as unknown.
IR_GRADIENT_ECHO_MAX_TE_MS: Final[float] = 15.0

# Confidence by kind of evidence. Ordinal, not calibrated probabilities: they rank how much
# an answer rests on, and the labelled set is what will say whether the ranking is right.
_BOTH_AGREE: Final[float] = 0.9
_TAGS_ONLY: Final[float] = 0.75
_DESCRIPTION_AND_IMAGE_TYPE: Final[float] = 0.6
_DESCRIPTION_ONLY: Final[float] = 0.5
_DISAGREE: Final[float] = 0.4
_MODALITY_TAG: Final[float] = 0.95

_PROJECTION_MODALITIES: Final[frozenset[str]] = frozenset({"CR", "DX", "MG", "RF", "XA", "IO"})


class Sequence(StrEnum):
    """What a series is. ``docs/05``'s vocabulary, plus PET and 2D projection.

    PET and PROJECTION_2D are added for Step 1, which treats PET as an overlay and plain
    X-ray as 2D only. They are pipeline outputs; adding them to the record schema is a data
    model change and goes through review.
    """

    T1 = "T1"
    T1CE = "T1CE"
    T2 = "T2"
    FLAIR = "FLAIR"
    DWI = "DWI"
    ADC = "ADC"
    SWI = "SWI"
    CT = "CT"
    PET = "PET"
    PROJECTION_2D = "PROJECTION_2D"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class AcquisitionTags:
    """The tags classification reads. ``description`` is read here and never stored."""

    modality: str | None = None
    image_type: tuple[str, ...] = ()
    scanning_sequence: tuple[str, ...] = ()
    repetition_time_ms: float | None = None
    echo_time_ms: float | None = None
    inversion_time_ms: float | None = None
    contrast_agent: bool | None = None
    description: str | None = None


@dataclass(frozen=True)
class Classification:
    """A guess with its confidence and the evidence for it. Never applied silently."""

    sequence: Sequence
    confidence: float
    method: str  # "rule" or "manual"
    evidence: tuple[str, ...]
    corrected_by_user: bool = False

    def corrected(self, sequence: Sequence) -> Classification:
        """The user's correction, as a new record. The original guess is not edited."""
        log.info("classification corrected by user: %s -> %s", self.sequence, sequence)
        return replace(
            self,
            sequence=sequence,
            confidence=1.0,
            method="manual",
            evidence=(*self.evidence, f"corrected by user from {self.sequence.value}"),
            corrected_by_user=True,
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "sequence": self.sequence.value,
            "confidence": self.confidence,
            "method": self.method,
            "evidence": list(self.evidence),
            "corrected_by_user": self.corrected_by_user,
        }


# Description keyword lists. Checked in this order, most specific first, because "DWI ADC"
# and "T1 FLAIR" both occur in real series descriptions.
_KEYWORDS: Final[tuple[tuple[Sequence, re.Pattern[str]], ...]] = (
    (Sequence.ADC, re.compile(r"(?<![a-z])adc(?![a-z])|apparent")),
    (Sequence.DWI, re.compile(r"dwi|diffusion|(?<![a-z])trace(?![a-z])|ep2d_diff")),
    (Sequence.SWI, re.compile(r"swi|swan|susceptib")),
    (Sequence.FLAIR, re.compile(r"flair|dark.?fluid")),
    (Sequence.T2, re.compile(r"(?<![a-z0-9])t2(?![0-9])")),
    (Sequence.T1, re.compile(r"(?<![a-z0-9])t1(?![0-9])|mprage|spgr|bravo|tfl3d")),
)
_POST_CONTRAST: Final[re.Pattern[str]] = re.compile(
    r"(?<![a-z])post(?![a-z])|\+c(?![a-z])|(?<![a-z])c\+|gado|(?<![a-z])gd(?![a-z])|contrast"
)


def classify(tags: AcquisitionTags) -> Classification:
    """Classify one series. Pure function of the tags; logs the outcome, not the inputs."""
    result = _classify(tags)
    log.info(
        "series classified %s, confidence %.2f, method %s",
        result.sequence.value,
        result.confidence,
        result.method,
    )
    return result


def _classify(tags: AcquisitionTags) -> Classification:
    modality = (tags.modality or "").strip().upper()
    if modality == "CT":
        return Classification(Sequence.CT, _MODALITY_TAG, "rule", ("Modality tag is CT",))
    if modality == "PT":
        return Classification(Sequence.PET, _MODALITY_TAG, "rule", ("Modality tag is PT",))
    if modality in _PROJECTION_MODALITIES:
        return Classification(
            Sequence.PROJECTION_2D,
            _MODALITY_TAG,
            "rule",
            (f"Modality tag is {modality}, a projection radiograph: 2D only",),
        )
    if modality not in ("MR", ""):
        return Classification(
            Sequence.UNKNOWN, 0.0, "rule", (f"Modality tag {modality} is not handled",)
        )

    image_type = {value.strip().upper() for value in tags.image_type}
    description = (tags.description or "").lower()
    described = _from_description(description)

    if "ADC" in image_type:
        return Classification(
            Sequence.ADC, _DESCRIPTION_AND_IMAGE_TYPE, "rule", ("ImageType contains ADC",)
        )
    if image_type & {"DIFFUSION", "TRACE"}:
        return Classification(
            Sequence.DWI, _DESCRIPTION_AND_IMAGE_TYPE, "rule", ("ImageType marks diffusion",)
        )
    if described in (Sequence.ADC, Sequence.DWI, Sequence.SWI):
        # Acquisition timing cannot tell these apart from T2-like series; the description
        # and ImageType are the only evidence, so the confidence says so.
        return Classification(
            described,
            _DESCRIPTION_ONLY,
            "rule",
            (f"SeriesDescription matched the {described.value} keyword list",),
        )

    timed, timing_evidence = _from_timing(tags)
    evidence: list[str] = []
    sequence: Sequence
    confidence: float
    if timed is not None and described is not None:
        if timed is described:
            sequence, confidence = timed, _BOTH_AGREE
            evidence += [
                timing_evidence,
                f"SeriesDescription matched the {described.value} keyword list",
            ]
        else:
            sequence, confidence = timed, _DISAGREE
            evidence += [
                timing_evidence,
                f"SeriesDescription matched the {described.value} keyword list instead; "
                "timing taken, confidence lowered",
            ]
    elif timed is not None:
        sequence, confidence = timed, _TAGS_ONLY
        evidence.append(timing_evidence)
    elif described is not None:
        sequence, confidence = described, _DESCRIPTION_ONLY
        evidence.append(
            f"SeriesDescription matched the {described.value} keyword list; no usable timing"
        )
    else:
        return Classification(
            Sequence.UNKNOWN,
            0.0,
            "rule",
            ("no timing tags matched a rule and the description matched no keyword list",),
        )

    if sequence is Sequence.T1:
        if tags.contrast_agent:
            sequence = Sequence.T1CE
            evidence.append("ContrastBolusAgent is present")
        elif _POST_CONTRAST.search(description):
            sequence = Sequence.T1CE
            confidence = min(confidence, _DESCRIPTION_ONLY)
            evidence.append(
                "SeriesDescription matched the post-contrast keyword list; no contrast tag"
            )
    return Classification(sequence, confidence, "rule", tuple(evidence))


def _from_description(description: str) -> Sequence | None:
    for sequence, pattern in _KEYWORDS:
        if pattern.search(description):
            return sequence
    return None


def _from_timing(tags: AcquisitionTags) -> tuple[Sequence | None, str]:
    tr, te, ti = tags.repetition_time_ms, tags.echo_time_ms, tags.inversion_time_ms
    if te is None:
        return None, ""
    if ti is not None and ti > 0:
        if ti >= FLAIR_MIN_TI_MS and te >= FLAIR_MIN_TE_MS:
            return Sequence.FLAIR, (
                f"inversion time {ti:g} ms >= {FLAIR_MIN_TI_MS:g} and echo time {te:g} ms "
                f">= {FLAIR_MIN_TE_MS:g}"
            )
        if te < IR_GRADIENT_ECHO_MAX_TE_MS:
            return Sequence.T1, (
                f"inversion-prepared with echo time {te:g} ms < {IR_GRADIENT_ECHO_MAX_TE_MS:g} "
                "(MPRAGE-type T1)"
            )
    if tr is None:
        return None, ""
    if tr < T1_MAX_TR_MS and te < T1_MAX_TE_MS:
        return Sequence.T1, (
            f"repetition time {tr:g} ms < {T1_MAX_TR_MS:g} and echo time {te:g} ms "
            f"< {T1_MAX_TE_MS:g}"
        )
    if tr >= T2_MIN_TR_MS and te >= T2_MIN_TE_MS:
        return Sequence.T2, (
            f"repetition time {tr:g} ms >= {T2_MIN_TR_MS:g} and echo time {te:g} ms "
            f">= {T2_MIN_TE_MS:g}"
        )
    return None, ""
