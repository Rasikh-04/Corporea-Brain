"""Stage 0 sequence classification: rules over tags, evidence shown, description never kept.

The timing cases use textbook-typical values, not values from any one scanner: a spin-echo T1
(TR 500, TE 15), a turbo spin-echo T2 (TR 4000, TE 100), a FLAIR (TR 9000, TE 120, TI 2500)
and an MPRAGE (TR 2300, TE 3, TI 900). The thresholds they exercise are provisional and named
in ``classify.py``.
"""

from __future__ import annotations

import pytest
from corporea_pipeline.classify import AcquisitionTags, Sequence, classify
from corporea_pipeline.phi import SEEDED_STUDY, assert_no_phi

T1_SE = {"repetition_time_ms": 500.0, "echo_time_ms": 15.0}
T2_TSE = {"repetition_time_ms": 4000.0, "echo_time_ms": 100.0}
FLAIR = {"repetition_time_ms": 9000.0, "echo_time_ms": 120.0, "inversion_time_ms": 2500.0}
MPRAGE = {"repetition_time_ms": 2300.0, "echo_time_ms": 3.0, "inversion_time_ms": 900.0}


@pytest.mark.parametrize(
    ("timing", "expected"),
    [(T1_SE, Sequence.T1), (T2_TSE, Sequence.T2), (FLAIR, Sequence.FLAIR), (MPRAGE, Sequence.T1)],
)
def test_timing_rules(timing: dict[str, float], expected: Sequence) -> None:
    result = classify(AcquisitionTags(modality="MR", **timing))
    assert result.sequence is expected
    assert result.method == "rule"
    assert result.confidence == pytest.approx(0.75)
    assert result.evidence and "ms" in result.evidence[0]


def test_mprage_is_not_mistaken_for_flair() -> None:
    """Both carry an inversion time. The echo time is what separates them."""
    result = classify(AcquisitionTags(modality="MR", **MPRAGE))
    assert result.sequence is Sequence.T1
    assert "MPRAGE" in result.evidence[0]


def test_agreeing_description_raises_confidence() -> None:
    result = classify(AcquisitionTags(modality="MR", description="AX FLAIR", **FLAIR))
    assert result.sequence is Sequence.FLAIR
    assert result.confidence == pytest.approx(0.9)


def test_disagreeing_description_lowers_confidence_and_says_so() -> None:
    result = classify(AcquisitionTags(modality="MR", description="AX T2", **T1_SE))
    assert result.sequence is Sequence.T1
    assert result.confidence == pytest.approx(0.4)
    assert any("instead" in line for line in result.evidence)


def test_description_alone_is_low_confidence() -> None:
    result = classify(AcquisitionTags(modality="MR", description="sag t2 tse"))
    assert result.sequence is Sequence.T2
    assert result.confidence == pytest.approx(0.5)


def test_contrast_tag_makes_t1_post_contrast() -> None:
    result = classify(AcquisitionTags(modality="MR", contrast_agent=True, **T1_SE))
    assert result.sequence is Sequence.T1CE
    assert result.confidence == pytest.approx(0.75)


def test_post_contrast_from_description_only_is_capped() -> None:
    result = classify(AcquisitionTags(modality="MR", description="AX T1 POST GAD", **T1_SE))
    assert result.sequence is Sequence.T1CE
    assert result.confidence == pytest.approx(0.5)


@pytest.mark.parametrize(
    ("modality", "expected"),
    [("CT", Sequence.CT), ("PT", Sequence.PET), ("CR", Sequence.PROJECTION_2D)],
)
def test_modality_tag_decides_non_mr(modality: str, expected: Sequence) -> None:
    assert classify(AcquisitionTags(modality=modality)).sequence is expected


def test_image_type_adc() -> None:
    result = classify(AcquisitionTags(modality="MR", image_type=("DERIVED", "PRIMARY", "ADC")))
    assert result.sequence is Sequence.ADC


def test_nothing_usable_is_unknown_not_a_guess() -> None:
    result = classify(AcquisitionTags(modality="MR"))
    assert result.sequence is Sequence.UNKNOWN
    assert result.confidence == 0.0


def test_unhandled_modality_is_unknown() -> None:
    assert classify(AcquisitionTags(modality="US")).sequence is Sequence.UNKNOWN


def test_correction_is_recorded_not_overwritten() -> None:
    guess = classify(AcquisitionTags(modality="MR", **T2_TSE))
    fixed = guess.corrected(Sequence.FLAIR)
    assert guess.sequence is Sequence.T2 and not guess.corrected_by_user
    assert fixed.sequence is Sequence.FLAIR
    assert fixed.corrected_by_user and fixed.method == "manual"
    assert "corrected by user from T2" in fixed.evidence[-1]


@pytest.mark.phi
def test_description_text_never_reaches_the_evidence(caplog: pytest.LogCaptureFixture) -> None:
    """The seeded description contains the synthetic patient's surname."""
    caplog.set_level("DEBUG")
    result = classify(
        AcquisitionTags(modality="MR", description=SEEDED_STUDY.series_description, **T1_SE)
    )
    assert result.sequence is Sequence.T1CE  # "POST" in the seeded description
    assert_no_phi(str(result.as_dict()), source="classification")
    assert_no_phi(caplog.text, source="classification log")
