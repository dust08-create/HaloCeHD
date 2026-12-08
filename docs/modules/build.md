# build

## Purpose

Compile and link mod code into the cave (`gate/crates/build/src/cmod.rs:build`).
Install the initial entry and runtime patch table (`kernel_init`, `patch_table`).
Select release and development build variants from shared source (`c_defines`).

## Owns

The assembly entry/header/patch/menu/data files and shared helper headers in the module map; host builders are under tooling.
Cave starts at 0x3B5000; the initial stock hook is 0x15CB1 (`gate/crates/build/src/cmod.rs:ORG`, `src/asm/10_core_hooks.asm`).
The runtime patch table records original/replacement bytes and dword/call edits (`src/asm/11_patch_table.asm`).

Files: `src/asm/00_header.asm`, `src/asm/10_core_hooks.asm`, `src/asm/11_patch_table.asm`, `src/asm/20_menu.asm`, `src/asm/80_data.asm`, `src/game_helpers.h`, `src/halo720.asm`, `src/helpers.h`.

## Does NOT own

The developer’s base game image is a local input; patched images are not repository/distribution content.
The patch release exporter is not implemented.

## Entry points and who calls them

The build is Rust (#48 048h): the `h720-build` binary of `gate/crates/build`. `python3 tools/build.py TAG [flags]` is a shim that execs it (same flags, outputs and messages; `-h` lists them); the gate's builds call it directly. `python3 tools/build_all.py TAG --base HEAD` invokes `build.py` for all five flavours. Tag letters: `o` before the flavour suffix = `--owner-test` (dev flavours), `d` = `--dbg-stats` (#381, D-arch-117: defines `PFDBG`, the debug lines of the stats page, any flavour including release, off by default, `flags.dbg_stats` in the manifest; `build_all TAG --dbg-stats` needs a TAG ending in `d`, `do` with `--owner-test`).
`cmod::build` compiles the legacy `occ.c` translation unit and the strict layer objects; NASM includes the generated blob (`src/halo720.asm`). The flight-recorder imports header and GUARD linker layout are `fr.rs`; the cave section is added by `xbe.rs` (`h720-build --add-section` is the standalone form). `tools/build_c.py` remains a shim with the Python callers' API.
The installed entry runs `kernel_init`, which resolves kernel exports, reserves memory and applies runtime edits before game/device use.

## Budgets

Release map-linked C symbol bytes: 71 B across 3 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Baseline O2 release cave used/capacity: 0x6B4E0/0x6C000; assembly 0x1774C, C blob 0x537A0, C start offset 0x17D40 (`build_all d225base`, release map `OCC_OFF`, `OCC_SIZE`, `asm_end`). Per-frame GPU work: no independently owned pass.

## Rules

- D-arch-77 (#288): the mod menu VSYNC list is ON / SOFT / ADAPTIVE (`list_vsync`, `help_vsync`, `src/asm/20_menu.asm`); the stored value is the list position, the ini keys are `vsyn3_menu` / `vsyn3_sp` / `vsyn3_mp`. [check: emu_fps]
- D-arch-3: limit static image edits to cave mapping and the initial entry hook; install all other hooks at runtime. [no check yet]
- D-arch-3a: declare every patch in one runtime table, with any live-toggle mechanism beside its owning entry. [no check yet]
- D-arch-6a / D-arch-13: grow the cave per feature as needed, with no release byte limit; tickets report the byte delta, and every build flavour keeps page-table verification and per-module size reports. [no check yet]
- D-arch-15: reclaim the pages of superseded stock code at boot (before other allocations), move cave code into them and restore write protection (Issue #49). [no check yet]
- D-proc-30: distribute V2 only as a PatchHub .jmp-style patch plus manual cave/HxD instructions; exclude game files and patched images. [no check yet]
- D-proc-32: select dev/playtest sources through the shared build flavour definitions (src/dev, src/playtest); comments state what the code does and why, never job or date history (ticket refs are allowed, D-proc-123). [no check yet]
- D-arch-17: asm module logic moves to C so it can use the memory manager (#54) and the C-side checks; only the hook entry/exit stubs, the patch table, the image header and stock-addressed data labels stay in asm; the allocating modules go first (#55). [no check yet]

## Design

Static edits are limited to cave mapping and the initial hook. All other modifications belong to one runtime table or a declared live-toggle mechanism (`src/asm/11_patch_table.asm`, `gate/crates/build/src/image.rs`). A preimage mismatch is diagnostic evidence; an arbitrary extra static hex edit violates the ownership contract.
Target is Pentium III, MMX/SSE1, no SSE2 (`gate/crates/build/src/cmod.rs:CFLAGS`, `tools/check_isa.py`). New stock/HAL/features objects use strict C11 and conversion/exhaustive-switch warnings; the legacy combined translation unit does not yet have those flags (`STRICT`, `LAYER_SRC`).
Cave growth is per feature as needed with module size reporting, in every flavour, ptagent included (D-arch-13, D-arch-124). There is no image-end limit: the old `HW_IMAGE_END` (0x465000, #150) was only the largest image seen healthy for hours, not a hardware wall, and is retired (D-arch-124); no build or deploy refuses or warns on the image end, and the sidecar no longer carries `hw_checked_image_end` (old sidecars that still have it load fine). The boot guard's `good.xbe` fallback stays the safety net for the intermittent boot loops (#319 notes in tooling.md). Tags embed literal text and must have equal lengths for neutral-byte comparisons.
Release delivery is a .jmp-style PatchHub patch plus manual XboxImageXploder cave and HxD instructions. The exporter is not implemented; current builders produce development images.

## Open questions

A complete one-table audit of legacy live code writes and the public patch exporter are not implemented.
Folder split, generated stock schema and any new hardware page-table verification remain separate work.

Build folders: release code remains under `src/`; telemetry,
study and profiler sources live under `src/dev/`; playtest capture sources live
under `src/playtest/`. `src/dev/hang.c` also serves playtest. Guarded includes
in `src/occ.c` and `src/halo720.asm` select these folders; a release build
opens neither optional folder. `src/fr_state.c` remains a shared interface,
including release macros. The build crate's folder test
(`gate/crates/build/tests/folders.rs`) builds a complete release image from a
source copy with both optional folders absent.

#452: `h720-build` uses the shared dirty-tree rule `build::dirty` (also used by
`gate` and `gate prep`). Only tracked changes under `src/`, `gate/`, `tools/`,
`tests/` or `docs/` refuse a build, one line per path; untracked scratch files
do not, and an untracked file under `src/` prints a WARN. `--dirty` prints a
WARN and builds anyway. Test: `gate/crates/build/tests/dirty_tree.rs`.

#488: `h720-build` refuses a stale binary. Cargo's mtime check on OneDrive once
missed a merged `cmod.rs` and the build used main's `OCC_OFF`. At start (all but
`--isa-flags`, `--add-section`, `-h`) `cmod::check_fresh` reads
`gate/crates/build/src/cmod.rs` of the `--root` and compares each
`pub const OCC_OFF*` value with the one compiled in; a difference exits 3 with
`h720-build is STALE ... Fix: touch gate/crates/build/src/cmod.rs`. A content
comparison at run time cannot go stale itself (no build.rs, no extra build time);
a root without that file is not checked. Test: `cmod::tests::offsets_and_symbols`.
