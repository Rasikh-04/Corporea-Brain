# pipeline/

Preprocessing, segmentation and batch jobs. Runs outside Slicer, in its own Python
environment.

Specified by [`docs/06-IMAGING_PIPELINE.md`](../docs/06-IMAGING_PIPELINE.md). Environment
defined by [`docs/15-BUILD_AND_ENVIRONMENT.md`](../docs/15-BUILD_AND_ENVIRONMENT.md).

## What lives here

| Path | Holds |
|---|---|
| `requirements.txt` | Direct dependencies, exact pins. The file a human edits. |
| `requirements.lock.txt` | Full transitive tree. The reproducibility artifact. Generated. |
| `corporea_pipeline/orientation.py` | Anatomical side from an affine, and the assertion. |
| `corporea_pipeline/phantom.py` | The synthetic asymmetric phantom, deterministic. |
| `corporea_pipeline/resample.py` | Stage 3, reorientation and resampling. |
| `corporea_pipeline/mesh.py` | Step 1 stage 5: label map to coloured surfaces, with provenance. |
| `corporea_pipeline/gltf.py` | Minimal GLB writer and reader, and the RAS to glTF frame. |
| `corporea_pipeline/case_export.py` | Step 1: one case file for the viewer (surfaces, display volume, legend). |
| `corporea_pipeline/freesurfer.py` | Runs SynthStrip and SynthSeg, natively or through WSL. |
| `corporea_pipeline/freesurfer_lut.py` | Reads FreeSurfer's colour table (names and colours of SynthSeg labels). |
| `corporea_pipeline/findings.py` | What each dataset's lesion-mask values mean, with sources. |
| `corporea_pipeline/region_groups.py` | Legend groups for SynthSeg structures, from the MeSH anatomy tree. |
| `tests/` | Unit tests. Fast, headless, no Slicer import, no data files. |

## The environment

Python 3.12, not the Fedora 44 system Python 3.14. `antspyx` publishes no cp314 wheel and pip
falls back to compiling ITK from source without saying so. Set up with
[`scripts/setup-env.sh`](../scripts/setup-env.sh), verified with
[`scripts/check-env.sh`](../scripts/check-env.sh).

Do not mix environments. Scripted modules run in Slicer's interpreter; the pipeline and the
harness run here. Code shared across the boundary lives in `app/corporea_core/`.

## Orientation comes first

[`docs/06`](../docs/06-IMAGING_PIPELINE.md#orientation) says to read its orientation section
twice, and it is right. A left/right flip produces a lesion in the wrong hemisphere and every
downstream output is then confidently wrong while looking completely normal.

`orientation.py` and `phantom.py` are the control, and they were written before any stage that
touches geometry. See [`docs/06`](../docs/06-IMAGING_PIPELINE.md#orientation) and
[`docs/16`](../docs/16-TESTING_STRATEGY.md#orientation).

## Stages, and where they are

Stage numbering follows [`docs/06`](../docs/06-IMAGING_PIPELINE.md#overview). Stages 0 to 12
are specified; stage 3 is implemented. Stages 3, 6, 7 and 8 touch geometry and are gated on the
orientation assertion. Stages 7 and 8 are additionally blocked on
[ADR-006](../docs/DECISIONS/ADR-006-coordinate-space-and-atlas.md), which is open: nothing here
may name a parcellation, an atlas or a coordinate space until it closes.

## Step 1: any scan to a coloured 3D model

The Step 1 guide (2026-10-20) is built here as route B, headless Python, so every stage is
unit-testable without the Slicer GUI. Slicer stays the place to look at results and correct
segmentations.

Built: **stage 5, label map to GLB** (`mesh.py`, `gltf.py`). Input is any integer label map
plus its affine, so it is independent of which segmenter ran. Each label becomes a closed
marching-cubes surface in RAS+ millimetres, coloured from a caller-supplied table (by label,
or the guide's "by finding" mode). The exported file is read back and the phantom's markers
are asserted on their correct poles, as the guide asks on p. 11. Provenance, including the
input file's SHA-256, is embedded in the GLB and written to a sidecar.

```bash
python scripts/labels_to_glb.py --phantom          # writes build/phantom.glb
python scripts/labels_to_glb.py --labels seg.nii.gz --lut lut.json [--finding 99]
```

Built: **stage 0, ingest and classify** (`ingest.py`, `classify.py`). A DICOM folder or zip,
NIfTI (with its BIDS sidecar), NRRD or MHA becomes a `Volume` in RAS+ millimetres, with LPS
inputs converted in one function and the phantom pushed through every input path. Series are
classified by rules over the acquisition tags, with confidence and evidence always shown and
manual correction recorded. Only a whitelist of acquisition parameters is kept; the PHI test
seeds a synthetic patient into every identifying field and the folder name. Localisers, 2D
projections, 4D series, missing slices and gantry tilt are reported with a reason, never
dropped. Thresholds are provisional until a labelled evaluation set exists.

```bash
python scripts/ingest_scan.py path/to/dicom-folder [--set-sequence 1=T1] [--out build/case]
```

Built: **Step 1 end to end** (`case_export.py`, `freesurfer.py`, `scripts/build_case.py`), on
branch `pipe/step1-case-viewer`. Any MRI or CT goes through ingest, then SynthStrip, a crop
to the brain mask, SynthSeg `--robust` (`--ct` for CT), and then one case file for the viewer
in [`viewer/`](../viewer/README.md) ([ADR-012](../docs/DECISIONS/ADR-012-step1-case-viewer.md)).
Region names and colours are read from the installed FreeSurfer's `FreeSurferColorLUT.txt`.
A dataset's expert lesion outline can be added as a finding, named from `findings.py` with
its source. Volumes and separate-area counts are computed here, on the source grid, never in
the viewer. So are the display aids:
- the onion-peel layers, from the patient's own segmentation;
- the legend groups, from MeSH;
- Taubin-smoothed surfaces;
- per-vertex crease shading, written as glTF `COLOR_0`. The phantom case is asserted left/right on both the meshes and the scan volume.

```bash
python scripts/build_case.py --phantom
python scripts/build_case.py build/ingest/mr-head/series-1.nii.gz --modality MR \
    --work build/case-mrhead --out build/case-mrhead.glb
python scripts/view_case.py build/case-mrhead.glb
```

FreeSurfer setup on Windows: WSL2 with Ubuntu 22.04, FreeSurfer 8.2.0 from its `.deb`, the
licence at `~/.freesurfer/license.txt`, and at least 12 GB for WSL in `%USERPROFILE%\.wslconfig`.
SynthSeg robust on an uncropped head failed out of memory at 11 GB, which is why the crop is
built in. Cases from restricted datasets are patient-derived: the script refuses to write them
inside the repository or a OneDrive folder.

Not built yet, in order: the labelled set that measures classification accuracy, the lesion
segmenter (until then a finding is a dataset's own outline, and the case says so), BraTS label
names (NEEDS_SOURCE), PET SUV and overlay, gantry-tilt correction, and VTK smoothing and
decimation (display surfaces use a Gaussian on the mask and a 2-voxel step for large
structures instead).

## Running the tests

```bash
.venv/bin/python -m pytest pipeline/tests -q
```
