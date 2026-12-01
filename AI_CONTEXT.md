# AI context: Step 1 work, November 2026

Read this after [`CLAUDE.md`](CLAUDE.md) and before touching Step 1 code. It is a catch-up brief
for an AI assistant joining the project cold. It records what was built between 2026-11-03 and
2026-11-30, why, what was measured, and what is still open. [`HANDOFF.md`](HANDOFF.md) remains
the rolling state file; this document is the longer explanation behind its last three entries.

## Where this fits

Corporea-Brain is the thesis artifact: an offline neuro case workstation, built as a custom 3D
Slicer application (ADR-003). Before November the repo had the Slicer superbuild (v5.12.3,
ADR-010, built on the team's Fedora 44 machine), pipeline stage 3 (reorient and resample),
the orientation phantom and assertion, the evaluation results-table writers and CI.

The supervisor then asked for **Step 1**: take any scan type except X-ray and turn it into a
coloured 3D brain model. The Step 1 guide (a PDF in the separate handover pack, dated
2026-10-20) describes a five-stage route: ingest, clean, segment, mesh, export. The team chose
route B, headless Python, so every stage is unit-testable without the Slicer GUI.

Two decisions frame everything below:

- **[ADR-011](docs/DECISIONS/ADR-011-step1-patient-native-model.md), accepted, supervisor to
  confirm.** The model is built in the patient's own space (option A): skull strip, then
  SynthSeg regions in native space, then mesh. Registration to a standard brain (option B) is
  deferred until ADR-006 closes.
- **[ADR-012](docs/DECISIONS/ADR-012-step1-case-viewer.md), proposed.** Step 1 is shown in a
  thin static web viewer under `viewer/`, fed by one exported case file, under ADR-009's rule
  that the viewer computes nothing.

## Branches

| Branch | Based on | Holds |
|---|---|---|
| `pipe/step1-mesh-export` | `wip/handover-2026-10-29` | Stage 0 ingest and classification, stage 5 label map to GLB, ADR-011 |
| `pipe/step1-case-viewer` | `pipe/step1-mesh-export` | FreeSurfer runner, case export, the viewer, ADR-012, this file |

## The development machine

The work was done on a Windows 11 laptop, not the Fedora build machine. That matters:

- The pipeline ran in a repo-local `.venv` on **Python 3.14**, although `pipeline/requirements.txt`
  documents 3.12 for the full stack. Only the commit-gate set (`requirements-ci.txt`) was
  installed: numpy, scipy, nibabel, scikit-image, pydicom, SimpleITK.
- **FreeSurfer 8.2.0 runs inside WSL2** (Ubuntu 22.04), installed from the official
  `freesurfer_ubuntu22-8.2.0_amd64.deb`. Licence at `~/.freesurfer/license.txt` in Ubuntu.
  `%USERPROFILE%\.wslconfig` gives WSL `memory=12GB` and `swap=16GB`; with the default 7 GB,
  SynthSeg failed (see measured results).
- Node 24 runs the viewer tests. Headless screenshots used Playwright from the BrainTwin
  repo's `node_modules` with the Edge channel; nothing in this repo depends on that.
- Two tests in `eval/tests/test_seam_no_application_import.py` fail on Windows only, because
  they build a Unix-style `PYTHONPATH`. They failed before this work and still do; everything
  else passes.

## What was built, stage by stage

### Stage 0: ingest and classify (`pipeline/corporea_pipeline/ingest.py`, `classify.py`)

- `ingest(path)` reads a DICOM folder or zip (zip extraction is path-safe), NIfTI with its BIDS
  sidecar (seconds converted to ms), or NRRD, NHDR, MHA and MHD via SimpleITK. Plain 2D images
  are reported as skipped. It returns `IngestResult(volumes, skipped, unreadable_files)`.
- Every `Volume` holds data plus an affine in **RAS+ millimetres**. LPS inputs (DICOM, ITK) are
  converted in exactly one function, `_itk_to_ras`, which transposes the array (2, 1, 0) and
  applies the LPS to RAS flip. The phantom is pushed through every input path in the tests.
- Quality gates report, and never silently drop: non-uniform spacing (1% tolerance), gantry
  tilt (0.5 degrees), 4D series, localisers, single slices, multi-frame.
- Only a whitelist of acquisition parameters is kept (`ACQUISITION_FIELDS`). Provenance records
  inputs by SHA-256, never by path. A PHI test seeds a synthetic patient into every identifying
  DICOM field and the folder name, and asserts none survive.
- `classify(tags)` labels series T1, T1CE, T2, FLAIR, DWI, ADC, SWI, CT, PET, PROJECTION_2D or
  UNKNOWN by rules over TR, TE, TI and ImageType, with a confidence and the evidence. The series
  description is never stored. **All thresholds are provisional** until a labelled evaluation
  set exists (not built yet). NIfTI files without a sidecar classify as UNKNOWN by design; pass
  `--modality` to `build_case.py`.
- CLI: `scripts/ingest_scan.py <input> [--set-sequence N=TYPE] [--dry-run] [--out build/...]`.

### Stage 5: label map to GLB (`mesh.py`, `gltf.py`)

- `gltf.py` is a minimal GLB writer and reader, about 100 lines of numpy, so the commit gate
  gains no dependency. The frame mapping is stated once: glTF X = -x_RAS/1000, Y = z_RAS/1000,
  Z = y_RAS/1000. Its determinant is +1e-9, a rotation and never a mirror, and a test asserts it.
- `export_label_map(labels, affine, styles)` runs marching cubes per label on a one-voxel
  padded mask, applies the affine, and sets the winding from the signed volume.
- `assert_glb_orientation` reads an exported phantom back and checks each marker lands on its
  pole. The guide asks for exactly this (p. 11).
- Later additions to `gltf.py`: named raw **blobs** (buffer views with no accessor, 16-byte
  aligned, indexed under `asset.extras.corporea_blobs`), and optional per-vertex `vertex_shade`
  written as `COLOR_0` (normalised unsigned bytes, VEC4).

### FreeSurfer runner (`freesurfer.py`)

- `FreeSurfer(home, license_path, wsl_distro, threads)` builds a bash script per call and runs
  it natively or as `wsl.exe -d Ubuntu-22.04 -- bash -s` **with the script on stdin, as bytes**.
- Two Windows traps this design exists to avoid:
  - `bash -c "..."` through `wsl.exe` lost its `$` variables.
  - Text-mode stdin turned `\n` into `\r\n`, so bash read `set -e\r` as an invalid option.
- `to_wsl_path` maps `C:\x\y` to `/mnt/c/x/y`.
- `crop_to_mask` crops to the brain-mask bounding box plus a margin, keeping the affine exact.
  This is mandatory before SynthSeg; see measured results.
- SynthSeg always runs `--robust`, and adds `--ct` for CT. The `--ct` flag clips Hounsfield
  units to [0, 80], per `mri_synthseg --help`.

### Case export (`case_export.py`)

One GLB per patient holds everything the viewer shows and nothing it would have to compute.
Schema id `corporea-case/1`, manifest under `asset.extras.corporea_case`.

- **Display volume.** The scan windowed to uint8, plus a legend-index label volume (uint8), on
  one RAS-aligned isotropic grid (default 1 mm) covering the scan's world bounding box. Layout:
  C order, k fastest, voxel (i, j, k) at origin + spacing * (i, j, k). Labels are resampled
  nearest, the scan linear, through `inv(A_in) @ A_grid` (the stage 3 construction).
  - Window: a dataset's documented window if it has one (CT-ICH: level 40, width 120, from its
    Read_me), otherwise the 0.5th to 99.5th percentile of non-background voxels. The method is
    recorded either way.
- **Legend.**
  - **Findings** come first: lesion mask values named by `findings.DATASET_FINDINGS`, each
    with its source. Volume in mL and connected-component count are computed on the source
    grid.
  - **Regions** come from the SynthSeg label map, named and coloured by FreeSurfer's own
    `FreeSurferColorLUT.txt`. That file is read from the WSL install at run time and pinned by
    SHA-256, never copied into the repo. Left and right copies merge into one entry unless
    their colours differ (Pallidum and VentralDC stay split, with side names).
- **Legend groups.** `region_groups.py` maps each SynthSeg structure to a MeSH anatomy-tree
  group (Cerebrum, Cerebellum, Brain stem, Diencephalon, Basal ganglia, Limbic system,
  Ventricles and CSF), each with a MeSH descriptor and tree number retrieved from
  id.nlm.nih.gov on 2026-11-30. Amygdala sits under Limbic system (MeSH lists it under both).
  SynthSeg's own QC groups were rejected because they put the caudate under "general white
  matter".
- **Peel layers.** An onion peel computed from the patient's segmentation: a structure joins
  the current layer when at least 10% of its voxels are on the current outer surface (6
  connectivity), else the most exposed one does. On the MRHead sample this gave:
  1. CSF
  2. Cerebral and cerebellar cortex
  3. White matter, brain stem, amygdala, accumbens, 4th ventricle
  4. The deep core
- **Surfaces.** A Gaussian on the mask (sigma 0.6 mm), then marching cubes at level 0.5, then
  10 Taubin iterations (lambda 0.5, mu -0.53). Structures over 50,000 voxels are meshed at
  step 2. **Crease shading** per vertex comes from a 2.5 mm Gaussian of the structure together
  with everything deeper than it. A structure too small to survive smoothing falls back to its
  raw voxel surface, never dropped (rule 4).
- **Defaults and disclaimer.** CSF starts hidden. The docs/13 disclaimer is embedded verbatim,
  and a test compares it to docs/13.
- **Orientation.** `assert_case_orientation` checks the phantom case on both the meshes and the
  display volume; a deliberately flipped phantom fails it.

### Finding registry (`findings.py`)

| Dataset key | Value | Meaning and source |
|---|---|---|
| `ct-ich` | 255 | Intracranial haemorrhage, the radiologists' outline (PhysioNet CT-ICH 1.3.1 Read_me) |
| `brats-gli-2024` | 1 to 4 | Tumour sub-region, label N, **name NEEDS_SOURCE**: the BraTS 2024 paper (arXiv:2405.18368) names ET, SNFH, NETC and RC but never maps them to integers |

The CT-ICH value is **255, not 254**. The 36 non-empty masks store int16 -32768/32767 with a
scale that reads back as 254.99999994. A first survey truncated that to 254, and
`build_case.py` hit the unknown value and stopped, which is the rule 4 check working. Always
round label masks, never truncate; `build_case.py` now refuses a mask whose values are not
within 0.001 of integers.

### Scripts

- `scripts/build_case.py`: ingest, then SynthStrip, crop, SynthSeg, then `build_case`.
  - `--phantom` builds and asserts the phantom case.
  - `--dataset` with `--finding-mask` adds a dataset outline as a finding.
  - `--reuse-work` skips FreeSurfer when the work folder already holds output for the same
    scan hash.
  - **Output policy (rule 8):** inside the repo only under `build/`. A restricted-dataset case
    is refused in any OneDrive folder, because a cloud-synced copy is a shared copy. Use a
    local folder such as `C:/Users/<you>/fyp-data`.
- `scripts/view_case.py [case.glb]`: serves `viewer/` and one case file from 127.0.0.1 only.
  The server exists only because browsers refuse ES modules from `file://`.
- `scripts/labels_to_glb.py`, `scripts/ingest_scan.py`: the earlier stage-level CLIs.

### The viewer (`viewer/`, see its README)

Static HTML and ES modules, three.js 0.185.1 vendored under `viewer/vendor/three` (MIT, licence
kept, registered in docs/13).

- **Startup.** The docs/13 disclaimer must be acknowledged before anything loads. Then a
  welcome screen to drop or choose a case file, with a progress bar and in-page errors.
- **3D model mode.**
  - Solid coloured surfaces with crease shading and a silhouette-darkening shader.
  - **Peel away layers** fades one layer at a time from the file's peel layers.
  - Three cut sliders (side to side, back to front, bottom to top) with a flip button; each
    cut face is filled with that slice's structure colours.
  - Findings are drawn solid and also as a faint ghost through the anatomy, so an internal
    finding is never hidden.
- **Scan view mode.** The patient's scan on three movable orthogonal slices in 3D, with the
  legend colours optionally overlaid.
- **Legend.** Collapsible MeSH groups with tri-state group checkboxes; findings first.
- **Interaction.** Click anything to name it. Orientation letters R, L, A, P, S, I fade when
  their axis points at the camera.
- Pure logic lives in `js/glb.js`, `js/volume.js` and `js/peel.js`, tested by
  `node --test viewer/tests/*.test.mjs` (also in CI).

**Why surfaces are solid.** The first viewer made every region see-through at once, and
structures popped in and out while rotating, because three.js re-sorts transparent objects by
centre every frame. Now only the one fading layer is transparent. Deeper layers carry a
polygon offset so near-coincident surfaces do not flicker.

## Data on the machine (never in git)

Everything lives under `E:\fyp-data\` on the development laptop, an internal drive outside
OneDrive (moved there from the user profile on 2026-12-01; WSL sees it as `/mnt/e`). The
agreed handling:
run code locally and report **aggregates only**; do not view or print images or per-patient
tables (the CT-ICH licence's no-sharing clause). Screenshots were taken only of the public
MRHead sample and the phantom.

| Dataset | State | Facts measured (aggregates) |
|---|---|---|
| PhysioNet CT-ICH 1.3.1 | Complete, 75 scans and 75 masks, structure verified | 512x512, 31 to 58 slices, 0.31 to 0.49 mm in plane, **5 mm slices**, LAS. 36 masks contain bleed (0.13 to 115 mL, median 6.5) |
| BraTS 2024 GLI additional training | Unpacked to `fyp-data/brats/additional` | 271 cases from 118 patients, all 182x218x182 at 1 mm (**already in template space**, likely skull stripped), labels 1 to 4. Split by patient, never by case |
| BraTS 2024 GLI main training | Unpacked to `fyp-data/brats/training/training_data1_v2` (2026-12-01) | 1,350 cases from 613 patients, all read cleanly; same grid and labels as the additional set; label 2 in every case. **No patient appears in both BraTS sets** (731 patients in total) |
| ATLAS R3.0 | Encrypted tarball intact (8.2 GB) | Waiting on the emailed per-person key |

## Measured results

| Case | Time | Size | Notes |
|---|---|---|---|
| Phantom case | seconds | 2.4 MB | Volumes match hand arithmetic: the left block is 13^3 x 2.5 mm3 = 5.49 mL |
| Public Slicer MRHead | 1 min 53 s end to end | 39 to 41 MB | SynthStrip about 15 s, SynthSeg robust 53 s. SynthSeg QC 0.76 to 0.91 |
| One CT-ICH bleed case | 74 s | about 29 MB | 20 regions, 1 finding, 3 caveats (CT accuracy, dataset outline, slice spacing) |
| One BraTS case | built | 29 MB | 20 regions and 3 tumour sub-regions present |

- On the MRHead case, the volumes dominate the file (about 22 MB). The first version, at full
  step, was 80 MB.
- **SynthSeg memory.** On the uncropped 256x256x130 head, SynthSeg asked for a 3.6 GB tensor
  and failed at 7 GB and again at 11 GB. Cropping to the brain mask fixed it.

## Bugs found and how, worth knowing

- **L and R swapped on the viewer's letters and slider ends.** The first phantom screenshot
  showed it; the anatomy was on the correct side. RAS x increases to the patient's right, so
  the low end is L. Pinned by a test.
- **Viewer peel caption at exact integers.** Fixed and tested.
- **CT-ICH 254 versus 255.** See above.
- **Windows WSL quoting and CRLF.** See the FreeSurfer runner.
- **Git Bash converting `/etc/...` arguments to Windows paths.** Use `MSYS_NO_PATHCONV=1`, or
  scripts on disk.

## Rules that bind any change here

- **The nine rules in CLAUDE.md.** In particular:
  - Rule 2: names come from FreeSurfer's LUT, MeSH or dataset docs, else NEEDS_SOURCE.
  - Rule 4: never drop a finding or a structure.
  - Rule 5: orientation is asserted on files and volumes.
  - Rule 8: never commit patient-derived data; case files from restricted datasets are
    patient-derived.
- **The viewer computes nothing.** Every number it shows comes from the manifest. Putting a
  clinical computation in `viewer/js` breaks ADR-009 and ADR-012.
- **Prose style in docs:** sentence-case headings, no em dashes, no decorative rules.

## Open items, in a sensible order

1. The supervisor confirms ADR-011's reading (patient's own scan) and that the viewer is what
   they meant. A teammate reviews ADR-012.
2. **Rule 7: build the evaluation numbers before any segmenter.** Dice, HD95 and ASSD against
   the BraTS and CT-ICH outlines. Today every finding shown is a dataset's expert outline, and
   the case says so.
3. Confirm the BraTS integer-to-subregion mapping from the official data description, then
   replace NEEDS_SOURCE in `findings.py`.
4. Optional: try SynthSR (`mri_synthsr --ct`) before SynthSeg on 5 mm CT. Adopt it only if
   SynthSeg's QC scores improve on several CT-ICH cases. The scan view must keep showing the
   real CT.
5. Unpack the BraTS main set when needed. Decrypt ATLAS once the key arrives (test the key on
   the first 100 lines and expect a gzip header, `1f 8b`).
6. Not built yet:
   - The labelled set that measures classification accuracy
   - PET SUV and overlay
   - Gantry-tilt correction
   - VTK smoothing and decimation

## Quick commands

```bash
.venv/Scripts/python.exe -m pytest -q                      # pipeline, eval, app tests
.venv/Scripts/python.exe -m ruff check pipeline eval app scripts && .venv/Scripts/python.exe -m mypy
node --test viewer/tests/*.test.mjs                        # viewer geometry and peel tests
.venv/Scripts/python.exe scripts/build_case.py --phantom   # orientation-checked phantom case
.venv/Scripts/python.exe scripts/build_case.py build/ingest/mr-head/series-1.nii.gz \
    --modality MR --work build/case-mrhead --out build/case-mrhead.glb
.venv/Scripts/python.exe scripts/view_case.py build/case-mrhead.glb
```
