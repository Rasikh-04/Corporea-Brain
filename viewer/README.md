# viewer/

A thin, offline viewer for one Step 1 case file. Decision and boundary:
[ADR-012](../docs/DECISIONS/ADR-012-step1-case-viewer.md), under
[ADR-009](../docs/DECISIONS/ADR-009-web-poc-disposition.md): it shows what the file contains
and computes nothing.

## Open a case

```bash
python scripts/view_case.py build/case-mrhead.glb    # opens the browser at 127.0.0.1
python scripts/view_case.py                         # then drop a .glb onto the page
```

The server listens on this computer only. Browsers refuse JavaScript modules from `file://`,
which is the only reason a server exists. The case file never leaves the machine.

## What the reader sees

- **The disclaimer first**, which must be acknowledged before any data loads
  ([docs/13](../docs/13-LEGAL_AND_ETHICS.md#disclaimer)), then a persistent context bar.
- **A welcome screen** to drop or choose a case file, with a progress bar while it loads,
  errors shown in place, and a short "how to make a case file" note.
- **3D model.** Each structure has its own colour and is drawn solid, with crease shading and
  darkened silhouettes so each shape reads clearly. **Peel away layers** fades the outermost
  layer, then the next, until the core shows. The layers come from the file, computed from the
  patient's own segmentation (outside first). Findings are listed first, drawn solid, and also
  drawn faintly through anything in front of them ("Show findings through the brain"), so a
  finding inside the brain is never hidden (rule 4). Three sliders cut the model side to side,
  back to front and bottom to top, and the ⇄ button keeps the other side. Each cut face is
  filled with that slice's structure colours.
- **Legend in groups.** Brain regions sit in collapsible groups (Cerebrum, Cerebellum, Brain
  stem, Diencephalon, Basal ganglia, Limbic system, Ventricles and CSF), taken from the MeSH
  anatomy tree with citations in the file (`pipeline/corporea_pipeline/region_groups.py`).
  Each group has one checkbox for the whole group, and hovering a group highlights it.
- **Scan view.** The patient's own scan on three movable slices in 3D, with the colours
  optionally laid over it.
- **Click anything** to name it. Hover a legend row to highlight that structure. Orientation
  letters (R, L, A, P, S, I) fade when they point at the camera.
- **About this case:** caveats, where each finding's meaning comes from, the segmentation
  tool and its quality scores, and how the grey levels and surfaces were made.

## Files

| Path | Holds |
|---|---|
| `index.html`, `viewer.css` | Layout and design tokens. Colours live only in `:root`. |
| `js/glb.js` | Reads a case file. No three.js, so it runs under `node --test`. |
| `js/volume.js` | Frames, slice geometry and slice images. Pure functions, tested. |
| `js/peel.js` | How the peel slider maps onto the file's layers. Pure functions, tested. |
| `js/app.js` | The scene and the controls. |
| `vendor/three/` | three.js 0.185.1, MIT, with its licence. Update by hand. |
| `tests/` | `node --test viewer/tests/*.test.mjs`, also run in CI. |

## Why surfaces are solid

The first version made every region see-through at once. See-through surfaces have to be drawn
back to front, three.js sorts them by each object's centre, and that order changes as the model
turns, so structures popped in and out while rotating. Now every surface is solid unless it is
being peeled. Only the one fading layer is transparent, and it is always drawn last. Deeper
layers also carry a small depth offset, so where two surfaces nearly touch, the outer one wins
instead of the two flickering.

## Frames

RAS+ millimetres (+x right, +y anterior, +z superior) map to the scene as
X = -x, Y = z, Z = y: the glTF frame in millimetres, a rotation and not a mirror. The default
camera looks at the patient's face, so the patient's right is on the screen's left.
