# Architecture

This is a map of the current curated source and the contracts for changing it.
[INVARIANTS](INVARIANTS.md) records cross-module requirements; module Rules
sections state the local requirements and identify enforcement gaps. A binding design is not evidence that its
implementation or hardware acceptance is complete. Each living module document
uses the same eight headings and names source files or symbols for code facts.

## Module map

[modules.json](modules/modules.json) gives file globs to tools and the living-doc
check. Each of the 101 files under `src` has exactly one owner. The previous
broad GPU/tooling groups are split along responsibilities already present in code;
no scheduler implementation is invented. Most legacy C is still included into
`src/occ.c`; only the new feature/HAL objects are separately compiled
(`gate/crates/build/src/cmod.rs:FEATURE_SRC`, `HAL_SRC`).

| Module | Responsibility | Main interfaces |
|---|---|---|
| [culler](modules/culler.md) | conservative visibility | `occ_frame`, `occ_objects`, `occ_publish` |
| [geaa](modules/geaa.md) | edge data, eligibility, cache and resolve | `seam_post`, `sem_vis`, `seam_hyb_path` |
| [shadows](modules/shadows.md) | shadow blur/receiver optimization | `shd_walk_begin`, `shd_blur_wanted`, `shd_rdraw` |
| [gpu](modules/gpu.md) | D3D ownership, command helpers, display modes | `gown_begin/end`, `gsurf_*`, `res_switch` |
| [memory](modules/memory.md) | offscreen arena, frame-buffer pool, dev memory wall | `arena_switch`, `ar_place`, `fb_pool_init`, `m64_boot` |
| [governor](modules/governor.md) | cost judgment and amount-of-work levers | `gov_frame`, `gov_frame`, `lr_ord` |
| [frame](modules/frame.md) | simulation/render interpolation, tick work and pacing | `ip_*`, `nmx_*`, `fa_*`, `present_hook` |
| [dev](modules/dev.md) | telemetry, profiler, recorder, diagnostics and shared overlays | `tl_*`, `prof_isr`, `fr_frame`, `burst_post` |
| [playtest](modules/playtest.md) | tester snapshots and build identity | `pt_frame`, `pt_state_fmt` |
| [crash](modules/crash.md) | exception context, boot guard, heartbeat watchdog | `crash_filter`, `hg_boot`, `hg_dpc_entry` |
| [filesystem](modules/filesystem.md) | shared safe file and screenshot/report storage | `fx_*`, `sf_*` |
| [fx](modules/fx.md) | light scissors and sky visibility | `lgt_rdraw`, `sky_probe` |
| [hal](modules/hal.md) | typed projection, target and scissor access | `proj_*`, `rt_current`, `scis_set` |
| [stock](modules/stock.md) | retail addresses, layouts and calling conventions | `stk_*`, `stock_ptr_t` |
| [build](modules/build.md) | cave entry, runtime patches and configuration | `kernel_init`, patch table, `c_defines` |
| [tooling](modules/tooling.md) | host builds, tests, indexing and analysis | [tools inventory](../tools/README.md) |

Current flow: the initial 0x15CB1 hook enters `kernel_init`; the runtime table
redirects stock calls to assembly wrappers. Window begin reaches culler work;
stock geometry feeds visibility and edge inputs; `gm_post` calls `fa_s_seam` /
`seam_post` before HUD; Present supplies frame/governor measurements. The patch
sites and call order are checkable in `src/asm/11_patch_table.asm`,
`src/asm/40_gpu_timing.asm` and `src/asm/31_present_pacing.asm`.

The [offline code map](codemap/map.html) opens with three views collapsed by
module: a layered call graph distinguishing stock hooks from calls out to named
retail routines, a frame timeline with source-derived decisions and separate
boot/mode/crash/dev charts, and a memory table with allocation/free evidence and
release totals. Expand modules, files and one-hop routines to reach OVERVIEW,
CONTRACT and numbered source. Build/edge filters, expansion and sorting survive
in hash links; Esc goes back. Unknown indirect targets, branch conditions and
size expressions stay explicit. Lifetime classes and buffer associations are
conservative hints; row totals are not physical peak memory. Keep map.html and
source-data.js together; no external libraries or network are used. The context
tools' `--check` gate rejects missing view symbols, missing descriptions and
stale output; a Node headless verifier exercises the shipped navigation. See
[context-tool usage](../tools/ctx/README.md) for methods and limits.

## Ownership contracts

| Datum / action | Owner | Consumers / boundary |
|---|---|---|
| visibility and object bounds | culler | GEAA reads `sem_vis`, `g_vsm_win`; it does not recull by a separate policy |
| edge tables, VBs, eligibility and contrast | GEAA | governor selects levels through `GL_SEAM`; `sb_obj`/`sc_bcls` define eligibility |
| frame/CPU/GPU/target cost and headroom | governor + frame meters | `gov_slack_us`, `gov_pf_*`, `fa_*` feed path/admission decisions |
| execution-path result and pending switch | GEAA | `gov_seam_path`, `gov_seam_hyw`, `seam_hyb_pend` tell governor what can change |
| GPU state and recorded-command generations | GPU | every feature uses `gown_begin/end`; `gown_bump` invalidates `pbj_*` replay |
| offscreen placement / fit | memory | `ar_place` and `ar_hdr`; future elastic requests report granted/degraded/blocked/refused |
| pass ordering / deadline placement | separate scheduler direction | no separate implementation exists; legacy policy remains in `gov.c` and GEAA |
| performance-affecting quality reduction | governor | memory may report constraints but cannot silently choose a visual lever |
| shadow receiver decisions / caster cull | shadows / culler respectively | 0x6B04B chains `shd_t_rdraw` → `o3_sub` → stock 0x7A3D0; 0x5A98E belongs to culler |
| exact stock layouts / unsafe casts | stock | HAL/features use `stk_*`; legacy raw accesses remain outside the migrated subset |

Each new boundary declares owned state, hooks, GPU regions, allocations, passes,
levers and uses of neighbors. One owner per datum; callers use interfaces rather
than duplicate stock/D3D state. Memory lifetimes require proven first write and
last read, by disassembly or console recording, before reuse. Coarse phase masks
alone are not that proof. The scheduler places work first; the governor sheds
only what cannot fit, and only from the eligibility list.

## Rules for new code

These consolidate the adopted rewrite rules. Existing enforcement is stated
explicitly; unimplemented checks remain obligations, not claimed passes.

| Rule | Contract | Present enforcement / limitation |
|---|---|---|
| L | L0 stock addresses/layouts/thunks; L1 HAL; L2 scheduler/governor; L3 features; include own interface and lower layers only | `gate rules` (gate/crates/ctx/src/rules.rs) `inc_graph` checks current stock/HAL/features; L2 is not physically migrated |
| T1 | Read real stock/D3D state through one accessor; do not mirror it | shadow manifest accessor coverage check; semantic mirror detection is review |
| T2 | Distinct handles, addresses and rectangle spaces; explicit conversions | `stock_ptr_t`, `rect_ndc_t`, `rect_fb_t`, `rect_rt_t`, strict conversion flags |
| T3 | Enum state machines with exhaustive switches and no default | `-Wswitch-enum`, gate `no_default` for new layers |
| T4 | One mutable state struct per module with declared exceptions | gate `nm_writable` for layer objects; legacy single-TU state remains |
| T5 | Assert relied-upon sizes/offsets; shifts/masks for packed data, no C bitfields | `_Static_assert`, gate `static_assert`/`no_bitfield` |
| T6 | Every GPU emission in a declared ownership region; restore exactly touched classes | `gown_begin/end`, lexical fragcheck (`gate check frag`), telemetry CHECK; legacy scissor allow-list remains |
| T7 | Preconditions as test/dev assertions; no release cost | assertion macro and complete contract coverage not implemented; verifier trial completion not documented |
| M1 | No general heap in migrated features; permanent, map and frame lifetime arenas with explicit capacity and load-time refusal | gate `no_alloc` on layer imports; universal HAL allocator and lifetime arenas not yet implemented |
| M2 | Declare bytes per lifetime; sum manifests against capacity; record high water and review >90% | shadow manifest byte checks exist; comprehensive all-module arena/high-water gate not implemented |
| M3 | Small fixed-width storage where proven sufficient; 32-bit locals/arguments on Pentium III; avoid hot bit-packing | review plus asserted layout sizes |
| M4 | Hot bulk arrays use structure-of-arrays and 16-byte alignment with manifest sizes | review; no universal mechanical check |
| S2 | SIMD only in measured leaf kernels with a C twin, equivalence and speed evidence; caller context must permit float/SIMD | `-march=pentium3 -msse -mno-sse2`; integer-only HAL flags and thunk XMM saves; legacy SIMD remains |
| S3 | Scalar SSE math where ABI permits; stock x87-return boundaries use thunks | current C flags use `-mfpmath=sse`; every boundary still requires ABI review |
| S4 | Branch-light/table-driven hot code is guidance, measured cost decides | review and measured regressions |
| S5 | Flag hot paths automatically from measured frame share, missed-vectorization reports and loop evidence | full candidate-ranking/calibration pipeline is not documented as complete |

Compiler flags live once in `gate/crates/build/src/cmod.rs`: `STRICT` applies C11, Wall,
Wextra, Werror, Wconversion, Wswitch-enum, Wshadow and Wstrict-prototypes to the
new layer objects. They do not yet apply to all legacy code.

## Budgets and migration

The hard ratchet compares an existing path against its baseline with a noise
band; regressions require a named, justified waiver with measured numbers.
Targets and maturity margins are soft owner/PM review bands, not a reason to
reject an unmeasured prototype. Warn at the target and review at the band edge.
New work starts behind a default-off lever and its first console measurement
sets the target. When cost is high, compare with a lower bound (memory bandwidth,
draw count or instruction floor) before choosing optimization, rebudgeting or
removal. Runtime scheduling remains the safety net; it cannot withhold required
AA. These contracts include obligations beyond the current gates.

Migrate one module at a time with recorded hook inputs, push words/state writes
and outcome equivalence. Delete replaced assembly in the same behavior-neutral
change; list and approve intended differences separately. Check all dependent
stats, menu, telemetry, tests and docs. A move must preserve bytes where possible,
otherwise require explicit equivalence and hardware evidence. Cave growth requires per-flavour page-table proof and module size reports. Calibrated CPU estimates are relative
regression evidence and do not model NV2A/bus time.

## Size evidence

Baseline is `ca67630f635749ffbe1c04dbe8a10c27dc9a78b4`, O2, built with
`python3 tools/build_all.py d225base --base HEAD`. The release map records
`OCC_OFF=0x17D40`, `OCC_SIZE=0x537A0`, `asm_end=0x3CC74C`: 96,076 B assembly,
341,920 B C blob, and 1,524 B padding between assembly and C; total cave used
439,520 B of 442,368 B. Tag text is embedded, so this assembly count is specific
to the stated tag length.

Per-module budgets report an **attributable C-symbol subset**, not an invented
whole-module total. Method: rebuild the identical release C ELF with
`gate/crates/build/src/cmod.rs:build` (`h720-build --c-module`), read `nm -S`, join each symbol's address to its
`OCC_` equate in the release `.map`, and assign only names with a unique module
from `codemap.build_index` function/global declarations and `modules.json`.
Sum each retained symbol size once. Inlining is charged to its surviving caller;
static data not recognized by the conservative scanner stays unassigned.
The module values sum to 302,466 B; another 1,055 B of sized symbols are
unassigned. The remaining 38,399 B of the blob include padding and symbols not
matched by that conservative join. Assembly is 96,076 B globally; exact
per-module assembly/data attribution is not documented. Zero matched C symbols
therefore does not mean zero module cave cost. No soft per-module CPU/GPU target
has been fabricated from those sizes.

## Working roles and review

The owner sets direction and judges appearance. The PM keeps scope, priorities,
decisions, living docs and merge judgment coherent. Design/review work evaluates
reuse and costs before implementation. Implementers work within the scoped module
and update its living document; mechanical work does not decide design. A reviewer
checks the change independently against the brief and reproduces findings.
Hardware verification provides pictures and measurements, and the PM inspects the
outcome; automation handles repeatable checks. Routing, usage limits and the
console tools are described in [PROCESS](PROCESS.md).

[INVARIANTS](INVARIANTS.md) owns the design-review, hardware-outcome and visual-comparison
requirements; module Rules sections own feature-specific acceptance constraints.

Dev/playtest code lives in dedicated source folders selected by build flavour.
Build/test/context entry points are in [tools/README](../tools/README.md).
