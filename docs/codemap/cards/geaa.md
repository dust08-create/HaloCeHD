# geaa

Find edges and soften them through a shared depth mask and resolve (`seam_post`). Support world, rigid and skinned geometry (`seam.c`, `seam_model.c`, `seam_skin.c`); Choose CPU or hybrid execution without changing the intended edge coverage (`seam_hyb_path`).

State: present but off by default · set_msaa_sp/mp/menu=0 (GEAA is index 9). verification not recorded.
Release cave: <span title="125279 bytes">122 KB</span> (includes alignment).
Release cave: <span title="125250 bytes">122 KB</span> (includes alignment).

## Routines

- `c36_hook` — c36_hook: mirrors model shader-constant uploads so edge rendering can restore the game’s current pose constants (src/seam_model.c:293)
- `seam_hyb_path` — seam_hyb_path: chooses between processor-selected and NV2A-selected model edges using measured costs and switching margins (src/seam_hyb.c:570)
- `seam_bsp_loaded` — seam_bsp_loaded: prepares edge tables for newly loaded world geometry so the drawing pass can reuse precomputed information (src/seam.c:2018)
- `seam_frame_begin` — seam_frame_begin: captures the current view’s camera information for edge draws before the world is rendered, for every rendered window with or without a BSP (src/seam.c:2123)
- `seam_rec_tr` — seam_rec_tr: records eligible transparent model passes, including the special first-person path, for later edge processing (src/seam_model.c:1729)
- `seam_rec_fp` — seam_rec_fp: records first-person weapon or arm parts with their own view and animation rows for protected edge draws (src/seam_model.c:1741)
- `seam_rec_part` — seam_rec_part: records an ordinary model part’s geometry and transforms while the original model draw is being prepared (src/seam_model.c:1718)
- `se_aused` — se_aused: counts the storage currently charged to the world-edge arena (src/seam.c:480)
- `sem_select` — sem_select: selects the model’s visible silhouettes and creases for the current camera and detail rules (src/seam_model.c:2023)
- `se_select` — se_select: selects eligible visible world edges from the table using the current camera and edge priorities (src/seam.c:1178)
- `sems_build` — sems_build: builds shared edge tables for deforming model parts from their bind positions and skinning data (src/seam_skin.c:106)
- 344 more supporting routines; request `--card geaa --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x0007B742 / 0x0007B4E0 q_rasterizer_vs_table_upload | `OCC_c36_hook` | uploads c-75 x var (hw 21.., 0x7B72F) and c-36 x BP rows (hw 60.., 0x7B742 |

## Neighbours

Calls: build (22), culler (50), dev (5), filesystem (37), frame (2), gpu (50), hal (2), profiling (34).
Called by: culler (9), dev (3), governor (1).

## Buffers and lifetime

- `sc_li`: <span title="16 bytes">16 B</span>; static in the cave (src/seam_ctr.c:930)
- `sem_heads`: <span title="112 bytes">112 B</span>; static in the cave (src/seam_model.c:310)
- `sem_all`: <span title="112 bytes">112 B</span>; static in the cave (src/seam_model.c:310)
- `sem_pfw`: <span title="112 bytes">112 B</span>; static in the cave (src/seam_model.c:317)
- `sem_tc`: <span title="32 bytes">32 B</span>; static in the cave (src/seam_model.c:342)
- `sem_lastp`: <span title="112 bytes">112 B</span>; static in the cave (src/seam_model.c:1105)
- `se_bx.eh`: <span title="1048576 bytes">1 MB</span>; per operation; excluded from totals
- `s->vh`: <span title="532480 bytes">520 KB</span>; per map
- `se_bs.vh`: <span title="262144 bytes">256 KB</span>; per operation; excluded from totals
- `se_bx.vm`: <span title="262144 bytes">256 KB</span>; per operation; excluded from totals
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `seam_tcoff=0 (C zero initialization)` (src/seam_model.c:338)
- `seam_pf_on=1u` (src/seam_pf.c:40)
- `seam_src=15u` (src/seam.c:167)
- `seam_reuse=1u` (src/seam.c:169)
- `seam_pre=1u` (src/seam.c:170)
- `seam_lodcv=0 (C zero initialization)` (src/seam.c:175)
- `seam_lodd=0 (C zero initialization)` (src/seam.c:175)
- `seam_arkb=0 (C zero initialization)` (src/seam.c:179)
- `seam_pkb=0 (C zero initialization)` (src/seam.c:180)
- `seam_tca=0 (C zero initialization)` (src/seam.c:181)
- `seam_pmc=0 (C zero initialization)` (src/seam.c:182)
- `seam_pmc1=0 (C zero initialization)` (src/seam.c:182)
More: [Module controls and context](../../../docs/modules/geaa.md).

## Rules and check status

- D-geaa-2: provide AA for every non-eligible edge, including skinned and first-person geometry; remove cost spikes through design rather than admission deadlines. [no check yet]
- D-geaa-3: resolve GEAA spikes and failures without caps, back-off or skipped required AA; crash recovery obeys the crash module recovery rule. [no check yet]
- D-geaa-4: retain analytical lines for static and rigid geometry and feed cheaper character edge sources into the same resolve. [no check yet]
- D-geaa-5: keep shell, analytical-line and wireframe sources with per-part scheduling and a table-free cache-miss fallback. [no check yet]
- D-geaa-5a: replace analytical edges with wireframe only after selective edge control and matched quality/cost evidence justify losing CPU offload. [no check yet]
More: [All module rules](../../../docs/modules/geaa.md).

## Mechanical flags

- seam_post: 266 lines, 119 branches (threshold 120 lines / 20 branches)
- sem_draw: 246 lines, 110 branches (threshold 120 lines / 20 branches)
- sems_build: 146 lines, 59 branches (threshold 120 lines / 20 branches)
- sb_frame: 116 lines, 75 branches (threshold 120 lines / 20 branches)
- 52 buffers with unknown size
- 10 rules with no check

## Technique

```text
  Stock BSP + visible rigid / skinned / FP parts
  Build / cache face-plane + edge tables
  CPU select or resident hybrid edge VBs
  Depth-tested line program on current colour target
  Contrast downsample → next model priorities
  Restore D3D context → stock post flow
```

Facts are conservative static candidates; unknown means unresolved.
