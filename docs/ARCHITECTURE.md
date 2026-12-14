# Biomorphic Composer V1 — architecture and contracts

This is the contract every module codes against. If you need to change a contract, change this file in the same commit.

## Goal (V1)

Photo of a drawing in → reviewed, mirror-paired, provenance-tagged tile library out.

1. `biomorphic ingest` runs the decomposition pipeline and writes a **session directory**.
2. `biomorphic serve` runs a local server + self-contained review page (phone/tablet friendly).
3. The **library** on disk: one RGBA PNG per tile (original colour + alpha) and metadata in SQLite.
4. `biomorphic verify` runs the pipeline on the sample and writes a report, a contact sheet and UI screenshots.

Out of scope: composition engine, Procreate export, SAM, deformation. (Tags are typed in the library's part sheet; there is no bulk tagging UI.)

## Non-negotiables (from the brief)

- Tiles are stored once, as original colour + alpha. Greyscale, outline-only and palette remap are **view-time render modes**, never stored assets.
- Provenance is immutable and lives in a namespace separate from artist-authored tags.
- The artist has final authority on grouping. Automation reduces clicks; it never commits on the artist's behalf.
- Only black ink is a boundary. The slider cuts a precomputed merge tree; it never creates a boundary.
- Simple over clever.

## Package layout

```
biomorphic/
  version.py            PIPELINE_VERSION
  session.py            Session, MergeTree, level label maps, manual groups, region stats   (shared core)
  tiles.py              cut_tile(), png encode/decode helpers                                 (shared core)
  cli.py                argparse front door: start | install-icon | ingest | serve | verify | library | sheet | pairs
  launcher.py           start(): one background server per home directory + open the browser; install_icon():
                        the Desktop icon (macOS .app bundle, Windows shortcut, Linux .desktop entry)
  pipeline/
    run.py              run_pipeline(photo, out_dir, params) -> Path   (orchestrates the steps below)
    ingest.py           EXIF orientation, figure box, crop with margin, working copy, paper/figure mask
    ink.py              ink mask: dark AND colourless in Lab, cleaned
    axis.py             vertical mirror axis search (+ optional small deskew angle), score, mirrored-mask IoU
    oversegment.py      cells (ink-free connected areas) as markers, watershed to the ink centre line, speck floor
    merge.py            region adjacency graph + full hierarchical merge tree, cost dominated by ink on the border
    pairing.py          sides (L / R / axis) and mirror twins at a level: fold overlap + small residual shift + colour,
                        optimal one-to-one assignment (fold method); the reflect + register method without a fold
    fold.py             the fold: reflection about the axis, affine alignment (ECC) and a smooth residual field
    complete.py         recover faint lines where the fold shows a stitched cell
    debug.py            optional debug images for development
  library/
    db.py               SQLite schema, Library API, provenance immutability (trigger + no API path)
    naming.py           default display names: band letter + column number (C3 <-> C5), pure functions
    render.py           view-time render modes: original, greyscale, outline, remap (keyed off mean Lab)
  server/
    app.py              stdlib ThreadingHTTPServer, JSON API, serves static/
    studio.py           the home screen's logic: the sessions of a home directory, the queue that turns an added
                        photo into a session (no HTTP in it)
    static/index.html   the page: the reel's eight stages (vanilla JS + canvas, no build step, touch-first)
    static/home.html    the home screen: add a photo, list of drawings, quit
    static/icon*        the app icon (icon.svg is the source; PNGs for the Desktop icon, the manifest and iOS)
    static/*.woff2      the reel's typefaces, Syne and Recursive (latin subsets, OFL; notice in FONTS-LICENSE.txt)
  verify/
    run.py              run_verify(photo, map_png, out_dir, ...) -> report
    checks.py           automated checks 1–8
    groundtruth.py      segment the hand-made map, label pieces, shape-match tiles
    contact_sheet.py    contact sheet PNG
    ui_drive.py         Playwright drive of the review UI at phone width, screenshots
    report.py           report.md + report.json
tests/                  pytest; fast tests use the synthetic fixture in conftest.py; sample tests marked `sample`
samples/                IMG_2295.jpeg (source photo), IMG_2298.png (hand-made segmentation map)
docs/                   this file, the reel spec
```

Run everything with the project venv: `.venv/bin/python -m pytest`, `.venv/bin/biomorphic ...` (or `.venv/bin/python -m biomorphic.cli`).
Python 3.11+ compatible code (no 3.12-only syntax). NumPy-vectorised; no per-pixel Python loops over full images.

## Session directory (output of `ingest`, input of everything else)

All coordinates are in **working-copy pixel space** unless stated otherwise.

```
<session_dir>/
  session.json       metadata (schema below)
  working.png        RGB working copy: cropped (and deskewed if angle != 0) copy of the oriented source
  figure_mask.png    uint8 0/255, the figure silhouette (ink + fills, holes filled); tiles cover exactly this
  ink_mask.png       uint8 0/255, cleaned black-ink mask
  fragments.npy      int32 HxW; 0 outside the figure; 1..N = leaf fragment ids (tree leaves)
  merge_tree.json    {"n_leaves": N, "merges": [[a, b, cost, new_id], ...]}
  state.json         UI working state, optional: {"groups": [[leaf_id, ...], ...]}
  pairs_L<i>.json    pairing cache per level, optional, written by Session
  fold.npz           the fold: axis_x, affine (2x3), residual field (1/8 resolution), band half-width; sessions
                     written before the fold step have none and pair with the reflect + register method
  debug/             optional, anything the pipeline wants to dump for humans
```

`merges` are in non-decreasing cost. The i-th merge (0-based) creates node id `N + i + 1`. Node ids: 0 = background, 1..N leaves, N+1..2N-1 internal. Every fragment id in `fragments.npy` is a leaf.

`session.json`:

```json
{
  "schema": 1,
  "pipeline_version": "0.2.0",
  "session_id": "3fa9c1b2",                       // first 8 hex of sha256(source.sha256 + pipeline_version + created_at)
  "created_at": "2026-10-12T10:00:00Z",
  "source": {"path": "samples/IMG_2295.jpeg", "filename": "IMG_2295.jpeg", "sha256": "...",
             "width": 1932, "height": 2576, "exif_orientation": 1},      // width/height AFTER orientation
  "crop":   {"x": 0, "y": 0, "w": 0, "h": 0, "margin_px": 0,
             "figure_box": {"x": 0, "y": 0, "w": 0, "h": 0}},            // oriented-source pixel coords
  "working": {"width": 0, "height": 0, "scale": 1.0, "angle_deg": 0.0}, // scale = working px per source px
  "axis": {"x": 0.0, "score": 0.0, "mirror_iou": 0.0, "angle_deg": 0.0,
           "search": {"x_min": 0, "x_max": 0, "angles": [0.0]}},
  "params": {},                                                          // every threshold used, for reproducibility
  "counts": {"fragments": 0, "cells": 0},
  "levels": [{"index": 0, "n_merges": 0, "n_regions": 0, "cost": 0.0}, ...]   // index 0 = finest
}
```

**Levels.** A level is a prefix of the merge list. Level `i` applies the first `n_merges` merges. The pipeline picks ~24 levels: level 0 is the finest meaningful partition (every ink-enclosed cell its own region), later levels are geometrically spaced in `n_regions` down to about 5. The UI slider moves over level indices.

**Region ids at a level** are tree node ids (the root of each leaf after the prefix of merges). They are stable across levels for regions that did not change, which lets the UI keep a selection while sliding.

**Manual groups** (artist merges, `state.json`) are lists of leaf ids: a *composite* the artist made from adjacent parts. A group is **pinned**: at every level its region is exactly its leaves, id `1_000_000 + group_index`, and a level region that overlaps it keeps only its other leaves. So sliding coarser never swallows a composite and sliding finer never splits it. Groups never share a leaf (adding one that overlaps absorbs the old ones) and never create boundaries.

## Shared core API (`biomorphic/session.py`, `biomorphic/tiles.py`)

```python
tree = MergeTree.from_json(d); tree.roots(n_merges) -> np.ndarray   # root[node_id] after n_merges merges
s = Session.load(session_dir)
s.meta                      # session.json dict
s.working_rgb               # HxWx3 uint8 RGB
s.working_lab               # HxWx3 float32 CIE Lab (L 0..100, a/b centred on 0)  (cached)
s.figure_mask, s.ink_mask   # HxW bool
s.fragments                 # HxW int32
s.levels                    # list of level dicts
s.label_map(level_index, apply_groups=True) -> np.ndarray int32   # region ids per pixel, 0 = background
s.regions(level_index, apply_groups=True) -> dict[int, RegionInfo]   # area, bbox (x,y,w,h), centroid (cx,cy), mean_lab, leaves (tuple of leaf ids)
s.leaf_to_region_no_groups(level_index)           # the level's own partition, groups ignored
s.mirror_leaves(leaf_ids) -> [leaf ids]           # the mirror of a composite as a whole: fold its mask, take the leaves mostly under it
                                                  # ([] when it straddles the axis and is its own mirror); straight reflection without a fold
s.pairing(level_index) -> {"sides": {id: "L"|"R"|"axis"}, "pairs": [{"a","b","iou","dx","dy"}], "twin": {id: id}}
s.add_group(leaf_ids) -> group_index ; s.remove_group(group_index) ; s.groups
s.cut_tile(level_index, region_id, apply_groups=True) -> (rgba HxWx4 uint8, bbox)   # alpha is binary 0/255 == region mask
tiles.encode_png(rgba) -> bytes ; tiles.decode_png(bytes) -> rgba ; tiles.sha256(bytes) -> str
```

`pairing` is computed by `biomorphic.pipeline.pairing.pair_regions(label_map, axis_x, lab_image, regions)` and cached per level + groups hash.

## Pipeline (`biomorphic/pipeline`)

Order: ingest → ink (+ gap bridges) → axis → fold → oversegment → complete faint lines → oversegment again (when
lines were added) → leaf pairing → mirror-consistent merge → write session. Each step is a pure function on arrays that returns arrays/dicts; `run.py` wires them and writes files. Every threshold is a named parameter with a default and lands in `session.json["params"]`.

- **ingest**: read the photo (JPEG, PNG, ... and HEIC through `pillow-heif`); orient by EXIF; estimate paper from the image border; figure = largest connected component of (dark OR chroma-above-paper) after closing, holes filled; crop with margin; downscale so width ≤ `working_width` (default 1800, never upscale); optional deskew by the axis angle (only if |angle| > 0.3°).
- **ink**: ink = dark AND colourless in Lab relative to the paper (navy pencil has chroma; ink does not). Remove specks, close 1-px gaps. Report the median ink half-thickness (`t0`) for cost normalisation.
- **axis**: candidate vertical axes x in the middle ~60% of the figure box (and small angles, e.g. −3…3° in 0.5° steps) scored by the IoU of the figure mask with its reflection (and/or correlation of the ink mask). Returns x, angle, score, mirrored-mask IoU.
- **oversegment**: markers = connected components of (figure AND NOT ink) with area ≥ speck floor; elevation = distance-to-non-ink inside ink (ridge on the centre line); `skimage.segmentation.watershed(elevation, markers, mask=figure)`; every figure pixel gets a label (assign stragglers to the nearest region). Result: `fragments`, N leaves. Optionally extra seeds inside large cells (off by default).
- **ink** also: a dark pixel is colourless when its chroma is below `ink_rel_chroma_frac` of the most colourful fill
  nearby (colour bleeds into thin black strokes in a phone photo); ink must be thin (black-hat contrast above
  `ink_thin_contrast`) unless truly black, with the small holes that test opens refilled; dark areas far wider than a
  stroke are fills (`ink_fill_width_t0`), hollowed out with a stroke-wide rim kept as their wall; **bridge_gaps** closes
  short gaps where a line stops and continues (from each true line end, a straight bridge ahead over dark pixels),
  keeping only bridges that split a cell into real components (no scraps, no slivers).
- **fold**: every point's twin = reflection about the axis, then an affine map (ECC on blurred ink, left half) and a
  smooth residual displacement field (DIS optical flow on L, Gaussian-smoothed at ~1.4 % of the figure width, clipped).
  That map serves the left of the local centre line; the right uses its exact inverse (fixed-point iteration), so the
  twin of a twin is the point itself and a vertical offset between the halves is undone from either side.
  The local centre line is where a point is its own twin; the centre band is that curve ± `fold_band_frac` of the width.
- **complete**: a cell lying on two or more cells of the other half (folded) gets the faint dark pixels under the
  folded dividing line added to the ink, kept only when each resulting piece lies on its own counterpart cell.
- **merge** (mirror-consistent, `merge_symmetric`): units are twin pairs (from the leaf pairing), central regions and
  unpaired regions; two pairs merge only when both sides are adjacent (two merges, one cost), a central region takes a
  pair only when it touches both twins, an unpaired region joins a neighbour; merges completing a unit are flagged
  `unit_end` and levels are cut only there, so every level stays mirror-consistent. Regions left when no symmetric
  merge remains join by the ordinary cost order (`fallback` in the stats, `fallback_merges` in the counts); only the
  last of those merges is a unit end, so no level is cut with one twin merged and the other not.
- **merge**: region adjacency graph with per-edge `border_len`, `ink_sum` (sum of ink half-thickness along the border), per-region area/perimeter/bbox/centroid/side. Cost is **dominated by ink on the shared border**: `ink_norm = (ink_sum / border_len) / t0`, then small modifiers for how embedded the smaller region is (`border_len / min(perimeter)`), size, and an **axis penalty** for merging regions on opposite sides. Agglomerate with a heap (lazy invalidation) until one region, recording every merge → `merge_tree.json`. Choose levels.
- **pairing** (per level, with a fold): the other half is folded on top, so every region is compared with the regions
  its pixels' twins fall in; IoU of the region with the folded twin after a residual shift of at most `fold_shift_px`,
  times colour factors on the mean-Lab distance and the per-pixel colour difference over the overlap; Hungarian
  assignment; side = `axis` when the region folds onto itself (self-IoU ≥ 0.5) and touches the centre band, else by
  centroid against the local centre line.
- **pairing** (per level, without a fold): side = `axis` if the region's own mirrored self-IoU > 0.5, else by centroid. For each L region, candidates on R with overlapping mirrored bbox; score = IoU after reflecting about the axis plus **local registration** (translation search, optionally ±10 % scale); reject if mean Lab ΔE between the two regions is above a threshold; one-to-one assignment. Returns sides, pairs, twin map.

## Library (`biomorphic/library`)

On disk: `<library_dir>/library.sqlite` and `<library_dir>/tiles/<tile_id>.png`.

Tile id: `<source_stem>-<session_id>-L<level:02d>-r<region_id>` (e.g. `IMG_2295-3fa9c1b2-L07-r412`). Manual groups use the group region id.

```sql
CREATE TABLE sources   (sha256 TEXT PRIMARY KEY, filename TEXT, width INT, height INT, first_seen_at TEXT);
CREATE TABLE tiles     (id TEXT PRIMARY KEY, created_at TEXT, png_path TEXT, png_sha256 TEXT,
                        width INT, height INT, area_px INT, side TEXT,            -- 'L' | 'R' | 'axis'
                        pair_tile_id TEXT, pair_iou REAL,
                        mean_L REAL, mean_a REAL, mean_b REAL,
                        name TEXT);                        -- display name, unique within a source, artist-editable
CREATE TABLE provenance(tile_id TEXT PRIMARY KEY REFERENCES tiles(id) ON DELETE CASCADE,
                        source_sha256 TEXT, source_filename TEXT, session_id TEXT, pipeline_version TEXT,
                        axis_x REAL, axis_angle_deg REAL, level_index INT, n_merges INT, region_id INT,
                        fragment_ids TEXT,                 -- JSON list of leaf ids
                        bbox_x INT, bbox_y INT, bbox_w INT, bbox_h INT,           -- working px
                        crop_x INT, crop_y INT, crop_w INT, crop_h INT,           -- oriented-source px
                        working_scale REAL, working_w INT, working_h INT,
                        working_angle_deg REAL,            -- rotation applied to deskew the working copy
                        user_merged INT, created_at TEXT);
CREATE TABLE tags      (tile_id TEXT REFERENCES tiles(id) ON DELETE CASCADE, tag TEXT, created_at TEXT, PRIMARY KEY (tile_id, tag));
CREATE TABLE tile_members(composite_id TEXT REFERENCES tiles(id) ON DELETE CASCADE,     -- a composite tile and
                        member_id TEXT REFERENCES tiles(id) ON DELETE CASCADE, ordinal INT,   -- its component tiles
                        PRIMARY KEY (composite_id, member_id));
CREATE TRIGGER provenance_immutable BEFORE UPDATE ON provenance BEGIN SELECT RAISE(ABORT, 'provenance is immutable'); END;
```

`Library` API (`db.py`): `open(dir)`, `save_tile(session, level, region_id, *, pair_with=None, pair_iou=None) -> TileRecord` (writes PNG, sources + tiles + provenance rows, in one transaction; raises `TileExists` rather than overwrite a stored tile), `save_pair(session, level, a, b, *, iou=None) -> (TileRecord, TileRecord)` (both tiles plus the link, one transaction), `link_pair(a, b, iou)` (the only UPDATE the API issues, on `tiles`), `save_composite(session, level, group_region_id, *, pair_with=None, pair_iou=None) -> TileRecord` (a manual group's region as a tile **plus** its components: the level-0 regions inside it, cut with groups ignored, each stored as an ordinary tile unless already there, and recorded in `tile_members`; one transaction), `members(tile_id) -> [TileRecord]`, `composites_of(tile_id) -> [ids]` (`TileRecord.members` / `.is_composite` carry the same), `get(tile_id)`, `list_tiles(source_sha256=None)`, `tile_path(id)`, `tile_png_bytes(id)`, `add_tag/remove_tag/tags(id)`, `delete_tile(id)` (rows cascade, PNG removed, partner unlinked), `summary() -> {n_tiles, n_sources, dir}`, `provenance_is_immutable() -> bool` (probes an UPDATE inside a rolled-back savepoint; verify check 8), `rename(tile_id, name) -> TileRecord`, `all_tags() -> {tile_id: [tag]}`, `sources() -> [{sha256, filename, width, height, first_seen_at, n_tiles}]`. There is deliberately **no** method that updates provenance; the trigger enforces it at the database too.

**Display names** (`naming.py`). Every tile gets a short name when it is stored, the reel's part ids: a letter for the fifth of the working copy's height its bounding box is centred in (A top … E bottom) and a number for where it sits across the drawing (4 on the axis, 3 / 2 / 1 stepping out to the viewer's left, 5 / 6 / 7 to the right), so twins read `C3 ↔ C5`. `save_pair` names the two from the pair as a whole (one band, mirrored numbers); a tile saved with `pair_with` takes the mirrored name of its partner when that is free; a taken name gets a suffix `b`, `c`, … (shared by a pair). Names are unique within a source drawing, are **not** provenance (`TileRecord.name`, column `tiles.name`), and `rename` changes one (1–24 letters, digits, space, `_ . + -`). The rule only reads what provenance stores, so a library written before names existed is named on `open`. The tile id remains the key everywhere.

`render.py`: `render(rgba, mode, palette=None) -> rgba` with modes `original | greyscale | outline | remap`; `mean_lab(rgba)`. `outline` keeps only ink-like pixels (dark and colourless) as black with the tile's alpha. `remap` takes a palette `[{"from": [L,a,b], "to": [L,a,b]}, ...]`, picks the entry nearest the tile's mean Lab and shifts every pixel by that delta. Pure functions; nothing here writes to disk.

## Server + UI (`biomorphic/server`)

`biomorphic serve <session_dir> --library <dir> [--host 127.0.0.1] [--port 8765]`

```
GET  /                                 index.html
GET  /static/<name>                    the pages' fonts (woff2) with their licence notice, the icon files and the web-app
                                        manifest
GET  /api/session                      {"meta": session.json, "groups": [...], "library": Library.summary() + "tile_count"
                                        (null when the library is unavailable), "library_dir": ..., "n_leaves": N,
                                        "figure_box": [x, y, w, h], "figure_area": px, "axis_curve": [[y, x], ...] (the
                                        fitted centre line; straight without a fold), "has_fold": bool,
                                        "palette": [{"from": "#rrggbb", "to": "#rrggbb"}] (the built-in remap, as swatches)}
GET  /api/working.png
GET  /api/fragments/labels.png         the raw fragments (no merges, no manual groups), ids encoded like labels.png (Split)
GET  /api/fragments/regions            {"<fragment id>": {"area","bbox","centroid"}}: where Split draws its seeds
GET  /api/figure.png                   RGBA veil over everything that is not the figure (Capture: "mask out the paper")
GET  /api/ink.png                      RGBA overlay of the ink mask (Split: "walls")
GET  /api/axis/curve                   {"points": [[x, score], ...], "x_min", "x_max", "axis_x", "score", "measure"}: the
                                        axis search as a curve, recomputed from the figure mask (axis.iou_profile)
GET  /api/tree                         merge_tree.json: {"n_leaves", "merges": [[a, b, cost, new_id], ...]}
GET  /api/levels/<i>/labels.png        RGB PNG, region id = R | G<<8 | B<<16 (0 = background), groups applied
GET  /api/levels/<i>/overlay.png       RGBA PNG: 2-px region boundaries (magenta); the page now draws its own overlays
                                        from labels.png, this stays for tools
GET  /api/levels/<i>/regions           {"<id>": {"area","bbox","centroid","side","twin","iou","saved_tile_id","saved_name",
                                        "group_index"}} twin/iou null when unpaired, saved_* null unless that region is
                                        in the library, group_index null unless the region is a manual group
POST /api/merge     {"level": i, "region_ids": [...], "mirror": true}   -> {"groups": [...], "created": [group_ids]}
                                        mirror: the composite's mirror is found on the fold as a whole (Session.mirror_leaves),
                                        so it exists whether or not each tapped part had a twin; none when it straddles the axis
POST /api/unmerge   {"group_index": k}
POST /api/save      {"level": i, "region_ids": [...]}                   -> {"tiles": [tile, ...]}
                                        a group region is saved as a composite at level 0 whatever the slider shows (it is the same
                                        region at every level) together with its component tiles; `saved_tile_id` reports it at every level
GET  /api/library                      {"tiles": [tile, ...]}
GET  /api/sources                      {"sources": [{"sha256","filename","stem","n_tiles","current","status": "in_library" |
                                        "waiting","n_fragments","thumb_url"}]}: every drawing with tiles in the library plus
                                        the one under review
GET  /api/sources/<sha>/thumb.png      240 px tall: the working copy for the session's drawing, else that drawing's stored
                                        tiles put back where they were cut (the library keeps tiles, not photos)
GET  /api/tiles/<id>.png?mode=original|greyscale|outline|remap
POST /api/tiles/<id>/tags   {"add": "wing"} | {"remove": "wing"}        -> {"id", "tags": [...]}
POST /api/tiles/<id>/name   {"name": "C3"}                              -> tile
```

### Home screen (`biomorphic start`)

`biomorphic start [--home .] [--port 8765] [--lan] [--no-browser] [--foreground]` serves the same routes plus a
home screen over one home directory: `photos/` (photos as added), `work/` (one session directory per photo) and
`library/`. `make_studio_server(home)` builds it; `server.studio` is a `Studio`, `server.state` is None until a
drawing is opened and is replaced when another one is. Without `--foreground` the command starts the server as a
detached process (log in `work/server.log`), waits until it answers and opens the browser; when a server for the
same home already answers it only opens the browser. `biomorphic serve` has no home screen (these routes are 404).

```
GET  /home                             home.html
GET  /                                 302 to /home while no drawing is open (the other review routes answer 409)
GET  /api/home                         {"app": "biomorphic-composer", "home": dir, "sessions": [{"name","filename","sha256",
                                        "created_at","n_fragments","mirror_iou","low_symmetry","thumb_url","current",
                                        "n_tiles"}] newest first, "jobs": [job, ...] waiting or running, "library":
                                        {"n_tiles","n_sources"} | null, "lan_url": the address for a phone (only with
                                        --lan), "has_sample": the sample can be offered (no drawings yet), "max_photo_mb"}
GET  /api/home/sessions/<name>/thumb.png   the session's working copy, 360 px tall
POST /api/home/photos?name=<file name>     body = the photo's bytes -> {"job": job}. Stored as photos/<safe name>, then
                                        the pipeline runs on one worker thread into work/.building-<id>, renamed to
                                        work/<safe name> when complete. A photo whose bytes already have a session
                                        answers with a `done` job for it. `?sample=1` adds samples/IMG_2295.jpeg
GET  /api/home/jobs/<id>               {"job": {"id","filename","session","status": "queued" | "running" | "done" |
                                        "failed","error","note","seconds"}}; a failed photo is removed from photos/
POST /api/home/open {"session": name}  -> {"session", "url": "/"}: that session becomes `server.state`
POST /api/home/quit                    stops the server
```

The three POSTs refuse a request whose `Origin` is another site (403). A request body over 64 MB is refused unread
(413). `GET /api/session` carries `"studio": bool`, which shows the page's home button. One session is open at a
time for every browser on the server. The page sends its session id as `X-Session` with every POST; when another
drawing has been opened since, the answer is 409 `{"error", "stale": true}` and the page reloads onto it.

A `tile` is `{"id","name","png_url","side","pair_tile_id","pair_iou","pair_name" (library listing only),"area_px","width",
"height","created_at","members","composite","tags","source": {"sha256","filename","stem"},"session_id","level_index",
"region_id","pipeline_version","bbox": [x, y, w, h],"working": [w, h],"in_session"}`: the artist's fields (name, tags)
and a read-only copy of the provenance the page shows.

### The page: eight stages

The page follows the reel (`docs/REEL_BEHAVIOR_SPEC.md`): a rail of eight stages, the drawing as a print on the left and
one card per stage on the right, a caption and a one-line gloss per stage. It opens on the stage in the URL fragment
(`#capture #axis #split #merge #review #library #compose #export`), else where this session was left (localStorage),
else on Capture. Under 980 px it is one column and the slider and buttons move into a bar pinned to the bottom
(`#dock`); the same elements are moved, never duplicated.

1. **Capture**: source file and size, four checklist steps with the session's numbers, crop marks on the figure box, the paper veiled.
2. **Mirror axis**: the search curve with its peak, Axis and Mirror match readouts, the fitted centre line (solid) and the straight axis (dashed), "fold to compare".
3. **Split**: the fragment count, the level-0 map flooding out from the axis, seeds, optional ink mask.
4. **Merge**: big count, the slider over level indices with tick stops, parts filled with one colour each (twins share it), and the real merge tree with a cut line that follows the slider. A tap on a part opens Review with it selected.
5. **Review**: tap a region to toggle it in the selection, its mirror twin co-selects (selected = cyan, twin = orange, axis-regions have no twin), a tag on the axis shows the pair's IoU; **paint** (toggle, on by default): a one-finger drag selects every part under the stroke (sampled between pointer events), a press that stays put is still a tap, so an overshoot is removed by tapping it; with paint off a drag scrolls / pinches as the browser likes; **Merge** unions the selected regions into one composite and, when "mirror merges" is on, its mirror composite (the parts under the composite folded across the axis) into a second group; **Save … to tray** writes every selected region (twins included) to the library, a composite with its component tiles, links pairs, names the tiles, clears the selection and flies the cut-outs into the tray. The tray shows this drawing's saved tiles by name (`· mirror` on the right-hand twin, a `composite · n parts` badge on composites).
6. **Library**: a Sources card, a four-way render-mode control (views only), search that dims misses and marks hits, a grid of cards (name, lock + source, `↔` pair or `on axis`, tag chip) and a part sheet (rename, tags, locked provenance, where the part sat, "Show on the drawing").
7. **Compose** and 8. **Recolor and export** are on the rail with a lock and open a card that says what is not built.

Details as implemented: tapping an orange twin deselects the pair; the selection survives a level change for region ids that still exist; after Merge the new group is selected (its mirror group follows as the twin); **Unmerge** appears when a selected region or twin is a manual group and removes those groups; Save returns tiles that already exist instead of failing and links a lone twin to its partner's existing tile; an overlay switch (regions / lines / photo) on Merge and Review is remembered; every error is JSON `{"error": ...}` with a status (400 bad request, 404 unknown level/region/tile/source, 405 wrong method, 503 library unavailable, 501 render not implemented). Level PNGs are cached per (level, groups) and sent `Cache-Control: no-store`. No build step and no network: fonts come from `/static`.

### UI test hooks

Stable ids and attributes for Playwright (`tests/test_ui_playwright.py`, `verify/ui_drive.py`); `biomorphic/server/browser.py: launch_chromium(playwright, **kw)` launches Chromium here (default launch, then `$PLAYWRIGHT_CHROMIUM_EXECUTABLE`, then `/opt/pw-browsers/chromium`). Tests that drive the review open `<url>#review`.

- `body[data-ch="1".."8"]` — the stage on screen. `#rail .chap[data-ch]` — the stage buttons (`aria-current="step"` on the open one). `#cap-n`, `#cap-t`, `#cap-l` — the caption. `#next` — the "Next · …" button (stages 1–5). Elements carry `data-chs="<stages>"` and are `hidden` elsewhere.
- `#stage` — the visible canvas (stages 1–5); it shows the whole working image scaled to the width, so image px map to page px through its bounding box. Attributes: `data-selected` / `data-twins` (comma-separated region ids: tapped regions / their co-selected mirror twins), `data-level` (the level on screen; empty while one loads), `data-ready="1"` once the first level is drawn, `data-busy="1"` during a request. `#axis-tag` (stage 2) and `#mirror-tag` (stage 5) are the labels drawn over it.
- Stage cards: `#cap-file`, `#cap-size`, `#cap-steps .step` (`.on` once ticked); `#axis-chart`, `#ax-x`, `#ax-r`, `#btn-fold`; `#frag-count`, `#split-kv`, `#btn-seeds`, `#btn-ink`, `#btn-replay`; `#dendro` (one `path` per merge, the dashed `line` is the cut), `#ticks`; `#overlay-modes [data-ov]`.
- `#slider` — range input over level indices (stages 4–5). `ArrowLeft`/`ArrowRight` move it on those stages (focused or not), `Escape` clears the selection. `#count` is the region count at the shown level as a bare number (`data-approx="1"` while a level is still loading); `#cost`, `#level-idx`, `#level-max`.
- `#btn-save` (disabled when nothing is selected; its text says what will be saved), `#btn-merge` (disabled unless ≥ 2 tapped regions), `#mirror-merges` (checkbox, checked by default), `#paint-mode` (checkbox, checked by default; `#stage-wrap[data-paint="1"]` while on, `#stage[data-painting="1"]` during a stroke), `#btn-unmerge` (hidden unless applicable), `#btn-clear`.
- `#tray` — one `.tile[data-id="<tile id>"]` child per saved tile of this drawing, newest first, with an `img` from `/api/tiles/<id>.png`, a `.tile-id` (the name), a `.badge.pair` when linked and a `.badge.composite` on a composite; the empty-state text sits outside `#tray`, so `#tray.children.length` is the tile count. `#tray-count`, `#hdr-lib` (tile count, or "library unavailable"), `#hdr-file`, `#hdr-axis`, `#hdr-session`.
- Library: `#sources .srcRow`, `#modes [data-mode]` (`aria-pressed`), `#lib-search`, `#palette` (visible in Recolor), `#lib-grid .lcard[data-id]` (`.hit` / `.dim` under a search; `.id`, `.pv`, `.pr`, `.tagc` inside), `#sheet` (a `dialog`: `#sheet-name`, `#sheet-rename`, `#sheet-tag-input`, `#sheet-tags`, `#sheet-close`).
- `#toast` — status messages, shown with `data-show="1"` (hidden through `visibility: hidden`); after Save it reads `Saved N tile(s) to the library`. `#info` is the selection readout on the Review card (part ids, area, "mirror twin, auto-selected", IoU, "saved as <name>").

## Verify (`biomorphic/verify`)

`biomorphic verify samples/IMG_2295.jpeg --map samples/IMG_2298.png --out verify_out [--skip-ui]` writes `report.md`, `report.json`, `contact_sheet.png`, `ui/*.png`. Checks:

1. Partition integrity at every level: label map covers exactly the figure mask; tiles re-composite to the working copy inside the mask (pixel-exact).
2. Ink fidelity: ≥ 90 % of internal region-boundary pixels lie on the (slightly dilated) ink mask; reported per level.
3. Axis near the figure's centre; score and mirrored-mask IoU reported.
4. Granularity: some level has ≈50–75 regions with ≈12 on-axis and < 30 per side; counts at every level reported.
5. Pairing: at that level ≥ 80 % of off-axis regions have a twin.
6. Ground truth: segment the map into pieces, label them, best shape-matching tile per piece (scale-normalised IoU after alignment, mirrored allowed), table + misses.
7. Non-destructive: stored PNG sha256 identical before/after every render mode.
8. Provenance: API has no update path and the trigger aborts an UPDATE.

Thresholds are starting points: when the drawing disagrees, the report says so with the number, rather than tuning to pass.
