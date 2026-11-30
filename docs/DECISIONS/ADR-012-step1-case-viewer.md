# ADR-012 — A thin offline case viewer for Step 1, fed by one exported case file

**Status:** Proposed (built on `pipe/step1-case-viewer`; team review pending)
**Date:** 2026-11-30
**Owner:** Step 1 lead
**Reviewers:** pending
**Blocks:** How Step 1's coloured model is shown to the supervisor and to clinicians

## Context

The team lead set four requirements for showing a patient's model:

1. Every structure in its own colour, and one kind of finding always in the same colour, so a
   finding is easy to pick out.
2. Sliders that cut the model, horizontally or vertically, so anything inside the brain can
   be seen.
3. A scan-like mode for doctors who prefer the image itself, still in 3D.
4. A simple, uncluttered interface.

The product shell is a custom Slicer application (ADR-003). It is built on the team's Fedora
machine, but not on the Windows machines where Step 1 is being developed and demonstrated, and
stock Slicer's interface is the opposite of requirement 4. ADR-009 already allows a thin
viewer fed by exported files, provided it holds no analysis logic. It assumed that viewer
would be the retired Next.js proof of concept in its own repository.

## Options considered

| Option | Pros | Cons | Cost |
|---|---|---|---|
| Slicer scripted module with a simplified layout | On the product path; Slicer already has slice views and clipping | Needs the custom app (not built on Windows) or stock Slicer's full interface; harder to keep simple | Days, plus a Windows Slicer install |
| Revive the BrainTwin Next.js viewer (ADR-009's original reading) | Existing three.js and Niivue code | Retired codebase, Node build and dev server, a second repository to keep in step with the export format | Days, and ongoing drift |
| **Static three.js viewer in this repository, reading one exported GLB** | No build step, runs offline in any browser, versioned with the exporter it reads, testable headlessly | A second front end exists, so ADR-009's boundary has to be enforced | About two days |

## Decision

Step 1 is shown in a static, offline viewer under `viewer/`, which reads one case file written
by `pipeline/corporea_pipeline/case_export.py`. The viewer obeys ADR-009's boundary: it
renders surfaces, slices and the legend, and every name, colour, volume, area count, caveat
and source it shows is read from the file. It computes no measurement. It lives in this
repository, not BrainTwin's, so the format and its only reader change in the same commit. Slicer
remains where segmentations are inspected and corrected; this viewer is for looking.

## Consequences

**Accepted costs.** A second front end exists. The boundary is enforced in review: any change
that makes `viewer/js` compute a clinical number is rejected. The vendored three.js (0.185.1,
MIT) has to be updated by hand. Cases from restricted datasets are patient-derived (docs/13),
so `scripts/build_case.py` refuses to write them inside the repository or a cloud-synced folder.

**What this closes.** How Step 1 is demonstrated. Reopening needs the custom Slicer application
running on the demonstration machine with an interface clinicians find as simple.

**What this enables.** One file per patient that opens by drag and drop, with no install, and
that also opens as plain meshes in any glTF viewer. Cut faces filled with the structure colours
of that slice. The scan view shows the patient's own image on three movable slices.

## Evidence

The public Slicer MRHead sample ran through SynthStrip, SynthSeg robust and the exporter in
1 min 53 s on the team's Windows laptop (FreeSurfer 8.2.0 in WSL2), giving a 39 MB case. The
phantom case passes the left/right assertion on both the meshes and the display volume, and a
deliberately flipped phantom fails it (`pipeline/tests/test_case_export.py`). The viewer's
geometry has its own tests (`viewer/tests/volume.test.mjs`). The first headless screenshot
caught L and R swapped on the orientation letters, while the anatomy was on the correct side.
That bug is now pinned by a test.

**Revision, same day, after the team lead used it.** Uniform see-through made structures pop
in and out while rotating: transparent surfaces were re-sorted by distance every frame. It was
replaced by solid surfaces and a layer-by-layer peel. The layers are computed in
`case_export.py` from the patient's own segmentation (a structure peels when at least 10% of
its voxels are on the current outer surface), so the viewer still computes nothing. Legend
groups follow the MeSH anatomy tree, with citations (`region_groups.py`). SynthSeg's own QC
groups were considered and rejected, because they put the caudate under "general white
matter". Findings are drawn faintly through the anatomy in front of them, because a solid
brain otherwise hides an internal finding until it is peeled (rule 4). Tests:
`pipeline/tests/test_case_display.py`, `viewer/tests/peel.test.mjs`.

## Revisit trigger

The custom Slicer application builds and runs on the demonstration machine, or a clinician
review finds the viewer misleading or too limited.
