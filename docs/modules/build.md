# build

## Purpose

Compile and link mod code into the cave (`h7 build`, `tools/h7/build_c.go`, the recipe `src/recipe/*.tsv`).
Install the initial entry and runtime patch table (`kernel_init`, `patch_table`).
Select release and development build variants from shared source (`c_defines`).

## Owns

The assembly entry/header/patch/menu/data files and shared helper headers in the module map; host builders are under tooling.
Cave starts at 0x3B5000; the initial stock hook is 0x15CB1 (`org` and `hook_va` of `src/recipe/image.tsv`, `src/asm/10_core_hooks.asm`).

Build-time byte patches (#833, D-arch-129): each `patch` row of `src/recipe/image.tsv` is `va:stock bytes:new bytes` (hex, comma separated, equal lengths). The builder checks the stock bytes at the VA (file offset = `text_raw + va - text_va`), refuses the build on a mismatch, and writes the new bytes into the output file in every flavour, so the file's .text holds them with no run-time patch row and no asm line. The five rows of #833 NOP the jne after the 20-byte digest compare of the save and profile signature checks (0x2DB8A, 0x2DE4A, 0x2E2F7, 0x2FB03, 0x30B23). Tests: `TestBytePatches`, `TestRealSaveSignaturePatchedInTheBuiltImages`.
The runtime patch table records original/replacement bytes and dword/call edits (`src/asm/11_patch_table.asm`).

Files: `src/asm/00_header.asm`, `src/asm/10_core_hooks.asm`, `src/asm/11_patch_table.asm`, `src/asm/20_menu.asm`, `src/asm/80_data.asm`, `src/game_helpers.h`, `src/halo720.asm`, `src/helpers.h`.

## Does NOT own

The developer’s base game image is a local input; patched images are not repository/distribution content.
The patch release exporter is not implemented.

## Entry points and who calls them

The build is `h7 build [TAG] [flags]` (Go, `tools/h7`; the old `h720-build` and the Python `build`, `build_all`, `build_c` are archived, #757): one flavour or `--all` (release, playtest, dev, in parallel), outputs next to `--out` (xbe, map, syms, nm, json), results cached by the git tree id of `src/`; `h7 help build` lists the flags. Tag letters: `o` before the flavour suffix = `--owner-test` (dev flavours), `d` = `--dbg-stats` (#381, D-arch-117: defines `PFDBG`, the debug lines of the stats page, any flavour including release, off by default; `--all --dbg-stats` needs a TAG ending in `d`, `do` with `--owner-test`).
`h7 build` compiles the legacy `occ.c` translation unit and the strict layer objects; NASM includes the generated blob (`src/halo720.asm`). The cave section is added by `build_xbe.go` (`addSection`).
The installed entry runs `kernel_init`, which resolves kernel exports, reserves memory and applies runtime edits before game/device use.

## Budgets

Release map-linked C symbol bytes: 71 B across 3 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Baseline O2 release cave used/capacity: 0x6B4E0/0x6C000; assembly 0x1774C, C blob 0x537A0, C start offset 0x17D40 (`h7 build`, release map `OCC_OFF`, `OCC_SIZE`, `asm_end`). Per-frame GPU work: no independently owned pass.

## Rules

- D-arch-77 (#288): the mod menu VSYNC list is ON / SOFT / ADAPTIVE (`list_vsync`, `help_vsync`, `src/asm/20_menu.asm`); the stored value is the list position, the ini keys are `vsyn3_menu` / `vsyn3_sp` / `vsyn3_mp`. [no check yet]
- D-arch-3: limit static image edits to cave mapping and the initial entry hook; install all other hooks at runtime. [no check yet]
- D-arch-3a: declare every patch in one runtime table, with any live-toggle mechanism beside its owning entry. [no check yet]
- D-proc-280 (replaced D-arch-13): a change to the release must make the release image smaller; additions are paid by cuts elsewhere. Playtest and dev stay within 10 MB over release (D-proc-298). Tickets report the byte change, and every flavour keeps page-table verification and per-module size reports. [check: h7 gate, row `budget`]
- D-arch-15: reclaim the pages of superseded stock code at boot (before other allocations), move cave code into them and restore write protection (Issue #49). [no check yet]
- D-proc-30: distribute V2 only as a PatchHub .jmp-style patch plus manual cave/HxD instructions; exclude game files and patched images. [no check yet]
- D-proc-32: select dev/playtest sources through the shared build flavour definitions (src/dev, src/playtest); comments state what the code does and why, never job or date history (ticket refs are allowed, D-proc-123). [no check yet]
- D-arch-17: asm module logic moves to C so it can use the memory manager (#54) and the C-side checks; only the hook entry/exit stubs, the patch table, the image header and stock-addressed data labels stay in asm; the allocating modules go first (#55). [no check yet]

## Design

Static edits are limited to cave mapping and the initial hook. All other modifications belong to one runtime table or a declared live-toggle mechanism (`src/asm/11_patch_table.asm`, `src/recipe/image.tsv`, `tools/h7/build_xbe.go`). A preimage mismatch is diagnostic evidence; an arbitrary extra static hex edit violates the ownership contract.
Target is Pentium III, MMX/SSE1, no SSE2 (`src/recipe/cflags.tsv`, the `isa` check of h7). New stock/HAL/features objects use strict C11 and conversion/exhaustive-switch warnings; the legacy combined translation unit does not yet have those flags (the strict set of `cflags.tsv`, the layer rows of `sources.tsv`).
The cave is sized per flavour in `src/recipe/flavours.tsv`; the release image must not grow (D-proc-280). There are three flavours, release, playtest and dev (D-arch-238); the names telem, study and ptagent in older dated measurements across these docs are earlier dev variants that no longer exist. There is no image-end limit: the old `HW_IMAGE_END` (0x465000, #150) was only the largest image seen healthy for hours, not a hardware wall, and is retired (D-arch-124); no build or deploy refuses or warns on the image end, and the sidecar no longer carries `hw_checked_image_end` (old sidecars that still have it load fine). The boot guard's `good.xbe` fallback stays the safety net for the intermittent boot loops (#319 notes in tooling.md). Tags embed literal text and must have equal lengths for neutral-byte comparisons.
Release delivery is a .jmp-style PatchHub patch plus manual XboxImageXploder cave and HxD instructions. The exporter is not implemented; current builders produce development images.

## Open questions

A complete one-table audit of legacy live code writes and the public patch exporter are not implemented.
Folder split, generated stock schema and any new hardware page-table verification remain separate work.

Build folders: release code remains under `src/`; telemetry,
study and profiler sources live under `src/dev/`; playtest capture sources live
under `src/playtest/`. Guarded includes
in `src/occ.c` and `src/halo720.asm` select these folders; a release build
opens neither optional folder.
The `folders` check of h7 reads the release build's dependency files and fails when the release opens
`src/dev` or `src/playtest`.

#452 / #757: `h7 build` refuses a dirty tree for the tracked files it reads (`--dirty` builds anyway and is never cached; an untracked file under `src/` prints a WARN); `h7 gate` refuses a dirty tracked tree and judges the commit. The build reads the stock xbe from `H7_BASE_XBE`, `base/` or the project folder (see gate.md).

## Kernel build in Go (#829, part of #820)

`tools/oxosbuild` (Go, stdlib only) builds the OXOS kernel file for the loader and the kernel-from-disk path, replacing the local driver and the Python on its path. The OXOS source tree (`kernel/`, `shared/`, `sdk/`, `third_party/`, from the fork import #807) is its input; the compiler and linker are LLVM's (`-llvm DIR` or the PATH).

| Command | Does | Replaces |
|---|---|---|
| `oxosbuild kernel -src TREE -out DIR [-version 0.6.9]` | version header, microcode include, compile (clang, make's flags and order), `.def`, lld-link, strip, kernel modules link, flat kernel | the local driver `main.go` (kernel part) |
| `oxosbuild flat -kernel oxoskrnl.exe -modules kernel_modules.exe -out oxoskrnl.flat.exe` | the flat kernel | `mkbios --flat-kernel` |
| `oxosbuild ucode`, `def`, `modules`, `clib` | each step alone | mkucode (Python), gen_def (Python), link_kernel_modules (Python), check_c_library_use (Python) |

**The flat kernel** (`tools/oxosbuild/flat.go`): file offset equals RVA, size a multiple of 0x20 and SizeOfImage. Headers and sections of `oxoskrnl.exe` are laid out at their RVAs (raw data with its 0xCC padding; BSS zero in the file); every section header gets raw size = virtual size to 0x20 and raw pointer = RVA; Subsystem is set to 14 (Xbox) and the PE checksum recomputed (standard algorithm, field zero). Behind the kernel's SizeOfImage comes the kernel modules header (`XK_KERNEL_MODULES_HEADER`, 20 bytes: magic `XOKM`, the kernel's TimeDateStamp, base 0xB0000000, the modules' SizeOfImage, their entry RVA, as the kernel's module loader reads it, from the fork's kernel_modules header) and the modules image mapped at its RVAs (virtual size of each section only, zero after it, headers as linked). DOS header words: 0x28 BSS bytes (.data virtual minus raw size), 0x2C .data raw size, 0x30 flash address of the init copy (constant 0xFFFFF8E0 in every build on disk; `-flash` overrides), 0x34 ImageBase + .data RVA, 0x38 the modules header's RVA. The retail key block is not in the file.

**Proof.** `go test ./tools/oxosbuild` runs synthetic PE fixtures only (no kernel bytes). With `H7_OXOS_PROBES` set to a folder holding `probe*/out/` sets (`oxoskrnl.exe`, `kernel_modules.exe`, `oxoskrnl.flat.exe`), `TestFlatMatchesLocalSets` compares every set byte for byte: all 23 sets on the owner's disk match. `oxosbuild kernel` on the local v0.6.9 tree reproduced `oxoskrnl.exe` and `kernel_modules.exe` byte for byte and `oxoskrnl.def`, the version header, the `ucode.inc` body unchanged.

**Python steps on the kernel path: port plan**

| Step | Lines | State |
|---|---|---|
| mkucode (Python) | 41 | ported (`ucode.go`) |
| gen_def (Python) | 92 | ported (`gendef.go`) |
| link_kernel_modules (Python) | 106 | ported (`linkmods.go`); the `.dwarf.elf` copy (GNU objcopy, crash-dump symbols only, not in the image) is not made |
| check_c_library_use (Python) | 36 | ported (`clib.go`) |
| check_kernel_layout (Python) | 176 | ported (`layout.go`, `oxosbuild layout`, run by `oxosbuild kernel` after the strip; a fault fails the build and removes `oxoskrnl.exe`, as the Makefile did). BOOT_OBJS, BOOT_ENTRIES and KI_DATA_COPY_SIZE are read from the tree's `kernel/Makefile` and `src/arch/entry.S`. `#1413` adds `H720_BESPOKE=1` (default when `-probe1 1`) stripping dead resident subsystems (`udf`, `.cci` LZ4 decompressor `#1068`, unused RSA PK wrappers, KFD launcher, boot-only USB/gamepad, kernel modules payload, and release-only boot marks/error screens), plus pass-2 exact 4 KB alignment and fail-closed `layout.go` verification (4 KB alignment, zero page-aliasing, guarded-caller enforcement) for conditional boot-reclaim sections `.xkf_dvd`, `.xkf_exf` (`.xkf_exfat`), and `.xkf_vdv` (`.xkf_vdvd`). |
| harden_xcodes (Python) | 88 | follow-up, not on the flat-kernel path (boot parts: xcodes, 2BL, reset); port with the BIOS image step in the fork-import work |
| make_kernel_symbols (Python) | n/a | debug symbol files only, already skipped by the driver |
