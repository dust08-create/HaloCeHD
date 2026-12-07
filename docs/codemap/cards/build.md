# build

Compile and link mod code into the cave (`gate/crates/build/src/cmod.rs:build`). Install the initial entry and runtime patch table (`kernel_init`, `patch_table`); Select release and development build variants from shared source (`c_defines`).

State: default-on in release. verification not recorded.
Release cave: <span title="6548 bytes">6.39 KB</span> (includes alignment).

## Routines

- `kernel_init` — kernel_init enters cave 0x3B5000 from the initial 0x15CB1 CALL before device creation (src/asm/10_core_hooks.asm:10)
- `ui_map_load_hook` — ui_map_load_hook: continues the original map load and injects the mod options when the HUD map is loaded (src/asm/20_menu.asm:108)
- `mod_opts_init` — mod_opts_init: sets option selectors from the current settings when a mod options page opens (src/asm/20_menu.asm:282)
- `mod_opts_save` — mod_opts_save: reads the edited selectors back into settings when the player accepts and leaves an options page (src/asm/20_menu.asm:327)
- `hud_draw_hook` — hud_draw_hook: switches from the main RT to the sharp HUD layout, enlarging the world first when the selected wide-frame path needs it (src/asm/10_core_hooks.asm:1143)
- `gdi2_dispatch` — gdi2_dispatch: updates the help text for the focused mod option and its current selected value (src/asm/20_menu.asm:384)
- `ui_map_load_hook` — ui_map_load_hook: continues the original map load and injects the mod options when the HUD map is loaded (src/asm/20_menu.asm:96)
- `mod_opts_save` — mod_opts_save: reads the edited selectors back into settings when the player accepts and leaves an options page (src/asm/20_menu.asm:133)
- `gdi2_dispatch` — gdi2_dispatch: stub of the help-line and edit-list update (src/asm/20_menu.asm:147)
- `hud_draw_hook` — hud_draw_hook: switches from the main RT to the sharp HUD layout, enlarging the world first when the selected wide-frame path needs it (src/asm/10_core_hooks.asm:1145)
- `kx_export` — kx_export: finds or checks a console-kernel export when shared helpers need a system service (src/helpers.h:45)
- `sse_sqrt` — sse_sqrt: calculates a square root for geometric helpers using the console’s supported scalar floating-point instruction (src/helpers.h:16)
- `str_cat` — str_cat: appends a terminated string to a caller-supplied text buffer while file paths or messages are assembled (src/helpers.h:52)
- `fbits` — fbits: copies a floating-point value’s exact bit pattern into an integer for graphics constants and comparisons (src/helpers.h:40)
- `sse_rsqrt` — sse_rsqrt: calculates a fast reciprocal square root for per-triangle, per-edge and per-query geometry using one hardware estimate and one refinement step (src/helpers.h:33)
- `cold_boot_handler` — cold_boot_handler: performs a full console reset through bounded low-level hardware operations when a cold restart is required (src/asm/10_core_hooks.asm:277)
- `smc_reset_polled` — smc_reset_polled: performs a full console reset through bounded low-level hardware operations when a cold restart is required (src/asm/10_core_hooks.asm:331)
- `occ_node_r` — occ_node_r: gives the culler the safe bound radius (never too small) for one node from its squared distance (src/helpers.h:26)
- `static_patch_table` — static_patch_table: marks the runtime instruction-change list used during startup (src/asm/11_patch_table.asm:63)
- 35 more supporting routines; request `--card build --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x00058DD4 / 0x00058DD0 main_map_load_caller | `ui_map_load_hook` | only caller of map_load (CALL @58DD4 hooked v2.2) |
| 0x000D6E33 / 0x000D6B00 interface_draw | `hud_draw_hook` | screen effects + hud_draw |
| 0x00208938 / ? unnamed | `gdi2_dispatch` | description not established |
| 0x00209040 / ? unnamed | `mod_opts_save` | description not established |

## Neighbours

Calls: crash (1), culler (2), dev (5), gpu (7), memory (3), playtest (1), ui (2).
Called by: crash (6), culler (6), dev (66), filesystem (14), frame (1), geaa (22), memory (3), profiling (6).
Calls: crash (1), culler (2), dev (5), gpu (5), memory (3), playtest (1), ui (4).
Called by: crash (6), culler (6), dev (66), filesystem (14), frame (1), geaa (22), memory (2), profiling (6).

## Buffers and lifetime

- `constants_vec23_2x`: <span title="32 bytes">32 B</span>; static in the cave
- `viewport_full`: <span title="24 bytes">24 B</span>; static in the cave
- `viewport_loading`: <span title="24 bytes">24 B</span>; static in the cave
- `viewport_scaled`: <span title="24 bytes">24 B</span>; static in the cave
- `viewport_sniper`: <span title="24 bytes">24 B</span>; static in the cave
- `viewport_sniper_numbers`: <span title="24 bytes">24 B</span>; static in the cave
- `scaled_title_bounds`: <span title="8 bytes">8 B</span>; static in the cave
- `asm_end`: size unknown; static in the cave

## Knobs (source defaults)

No explicit knobs derived.

## Rules and check status

- D-arch-77 (#288): the mod menu VSYNC list is ON / SOFT / ADAPTIVE (`list_vsync`, `help_vsync`, `src/asm/20_menu.asm`); the stored value is the list position, the ini keys are `vsyn3_menu` / `vsyn3_sp` / `vsyn3_mp`. [check: emu_fps]
- D-arch-3: limit static image edits to cave mapping and the initial entry hook; install all other hooks at runtime. [no check yet]
- D-arch-3a: declare every patch in one runtime table, with any live-toggle mechanism beside its owning entry. [no check yet]
- D-arch-6a / D-arch-13: grow the cave per feature as needed, with no release byte limit; tickets report the byte delta, and every build flavour keeps page-table verification and per-module size reports. [no check yet]
More: [All module rules](../../../docs/modules/build.md).

## Mechanical flags

- static_patch_table: 415 lines, 10 branches (threshold 120 lines / 20 branches)
- 1 buffers with unknown size
- 2 hooks without named containing stock functions
- 7 rules with no check

## Technique

```text
  Stock initial call at 0x15CB1
  kernel_init resolves exports + settings
  Reserve FB pool + install patch table
  Chain original initialization
```

Facts are conservative static candidates; unknown means unresolved.
