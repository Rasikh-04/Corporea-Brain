# ADR-011 — Step 1 builds the 3D model in the patient's own space first

**Status:** Accepted by the team; supervisor's reading of the request still to be confirmed
**Date:** 2026-11-29
**Owner:** Step 1 lead
**Reviewers:** pending
**Blocks:** The order of Step 1 work, and whether stage 7 (template registration) is on its
critical path

## Context

The supervisor asked that the system take any scan type except X-ray and "project it onto the
3D model in coloured form". That sentence has two readings, and they lead to different work:

- **A, patient-native.** Build the 3D model from the patient's own scan. Region labels come
  from a contrast-agnostic segmenter (SynthSeg) run in the patient's space, and the lesion
  sits where it is in that same scan.
- **B, standard brain.** Show every patient on one fixed template brain, like the BrainTwin
  atlas, by registering the scan to the template and carrying the lesion across.

The Step 1 guide (2026-10-20, p. 7) notes that SynthSeg gives named regions in the patient's
own space, so a first coloured model needs no atlas registration. ADR-006 (canonical space
and atlas) is open and blocks stages 7, 8 and 10, which B depends on and A does not.

## Options considered

| Option | Pros | Cons | Cost |
|---|---|---|---|
| A, patient-native first | The patient's real anatomy; lesion position exact to the scan; not blocked by ADR-006; stage 5 (`mesh.py`) already built for it | Every model differs, so patients are not directly comparable by eye; region names depend on SynthSeg's accuracy, notably weaker on CT | SynthStrip and SynthSeg runs, a colour table |
| B, standard brain first | One shape for every patient, easy comparison; reuses the BrainTwin atlas meshes | Lesion position approximated by registration; a large lesion distorts the warp unless masked out; blocked on ADR-006 | Deformable registration with lesion masking, plus ADR-006 |
| Both at once | Covers either reading | Two pipelines before either works end to end | Roughly the sum of the above |

## Decision

Step 1 builds the coloured 3D model in the patient's own space first (option A): skull strip,
SynthSeg regions and the lesion mask in native space, then `mesh.py` to GLB. Registration to a
standard template (option B) is not abandoned. It remains the route to consistent region
attribution across patients for R2 and is built after A works end to end, once ADR-006 closes.

## Consequences

**Accepted costs.** Models of different patients are not directly comparable by eye.
Region labels on CT are approximate (the Step 1 guide says so for SynthSeg on CT), and that
caveat is shown, not hidden.
**What this closes.** Which reading Step 1 builds first. Reopening needs the supervisor to
say the request meant B, or a measured reason A cannot work.
**What this enables.** A real coloured brain from any MRI or CT without waiting on ADR-006,
and a demonstration for the supervisor as soon as SynthSeg runs.

## Evidence

No measurement yet; this is a scheduling decision. It rests on the Step 1 guide's shortcut
(p. 7), on ADR-006 being open, and on stage 5 already existing for native-space label maps.
It is honestly a preference about order, not a result.

## Revisit trigger

The supervisor confirms the request meant a standard brain, or SynthSeg's QC scores on the
team's scans show native-space labels are unusable.
