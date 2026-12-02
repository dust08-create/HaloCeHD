# build

Compile and link mod code into the cave (`gate/crates/build/src/cmod.rs:build`). Install the initial entry and runtime patch table (`kernel_init`, `patch_table`); Select release and development build variants from shared source (`c_defines`).

State: default-on in release. verification not recorded.
Release cave: <span title="14021 bytes">13.7 KB</span> (includes alignment).

## Routines

- `kernel_init` — kernel_init enters cave 0x3B5000 from the initial 0x15CB1 CALL before device creation (src/asm/10_core_hooks.asm:10)
- `ui_map_load_hook` — ui_map_load_hook: continues the original map load and injects the mod options when the HUD map is loaded (src/asm/20_menu.asm:576)
- `mod_opts_init` — mod_opts_init: sets option selectors from the current settings when a mod options page opens (src/asm/20_menu.asm:1569)
- `mod_opts_save` — mod_opts_save: reads the edited selectors back into settings when the player accepts and leaves an options page (src/asm/20_menu.asm:1614)
- `hud_draw_hook` — hud_draw_hook: switches from the main RT to the sharp HUD layout, enlarging the world first when the selected wide-frame path needs it (src/asm/10_core_hooks.asm:1145)
- `gdi2_dispatch` — gdi2_dispatch: updates the help text for the focused mod option and its current selected value (src/asm/20_menu.asm:1671)
- `rdtsc32` — rdtsc32: reads the low part of the processor clock when a helper needs a short timing measurement (src/helpers.h:6)
- `kx_export` — kx_export: finds or checks a console-kernel export when shared helpers need a system service (src/helpers.h:195)
- `sse_sqrt` — sse_sqrt: calculates a square root for geometric helpers using the console’s supported scalar floating-point instruction (src/helpers.h:166)
- `str_cat` — str_cat: appends a terminated string to a caller-supplied text buffer while file paths or messages are assembled (src/helpers.h:202)
- `fbits` — fbits: copies a floating-point value’s exact bit pattern into an integer for graphics constants and comparisons (src/helpers.h:190)
- 67 more supporting routines; request `--card build --routine NAME` for a contract.
- `kx_export` — kx_export: finds or checks a console-kernel export when shared helpers need a system service (src/helpers.h:224)
- `sse_sqrt` — sse_sqrt: calculates a square root for geometric helpers using the console’s supported scalar floating-point instruction (src/helpers.h:195)
- `str_cat` — str_cat: appends a terminated string to a caller-supplied text buffer while file paths or messages are assembled (src/helpers.h:231)
- `s291_pc` — Population count of a 32-bit word (src/helpers.h:134)
- 68 more supporting routines; request `--card build --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x00058DD4 / 0x00058DD0 main_map_load_caller | `ui_map_load_hook` | only caller of map_load (CALL @58DD4 hooked v2.2) |
| 0x000D6E33 / 0x000D6B00 interface_draw | `hud_draw_hook` | screen effects + hud_draw |
| 0x00208938 / ? unnamed | `gdi2_dispatch` | description not established |
| 0x0020903C / ? unnamed | `mod_opts_init` | description not established |
| 0x00209040 / ? unnamed | `mod_opts_save` | description not established |

## Neighbours

Calls: crash (1), culler (2), dev (6), gpu (6), memory (3), playtest (1).
Called by: crash (5), culler (34), dev (80), filesystem (14), frame (3), geaa (56), governor (1), gpu (1), memory (2).

## Buffers and lifetime

- `g_ui_scratch`: <span title="196608 bytes">192 KB</span>; allocated at boot
- `s291_mod`: <span title="2048 bytes">2 KB</span>; static in the cave
- `g_new_data`: <span title="768 bytes">768 B</span>; static in the cave
- `g_new_isustr`: <span title="192 bytes">192 B</span>; static in the cave
- `mod_pages`: <span title="180 bytes">180 B</span>; static in the cave
- `mod_tmpl_check`: <span title="108 bytes">108 B</span>; static in the cave
- `s291_x`: <span title="104 bytes">104 B</span>; static in the cave
- `g_help_base`: <span title="96 bytes">96 B</span>; static in the cave
- `g_tmpl_data`: <span title="64 bytes">64 B</span>; static in the cave
- `s291_c`: <span title="52 bytes">52 B</span>; static in the cave
- `s291_n`: <span title="52 bytes">52 B</span>; static in the cave
- `list_msaa`: <span title="44 bytes">44 B</span>; static in the cave
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `set_res_menu=3` (src/asm/20_menu.asm:413)
- `set_res_sp=3` (src/asm/20_menu.asm:414)
- `set_res_mp=3` (src/asm/20_menu.asm:415)
- `set_msaa_menu=0` (src/asm/20_menu.asm:416)
- `set_msaa_sp=0` (src/asm/20_menu.asm:417)
- `set_msaa_mp=0` (src/asm/20_menu.asm:418)
- `set_filter=0` (src/asm/20_menu.asm:419)
- `set_stats=0` (src/asm/20_menu.asm:420)
- `set_shot=0` (src/asm/20_menu.asm:421)
- `set_wideui=0` (src/asm/20_menu.asm:422)
- `set_vsync_menu=0` (src/asm/20_menu.asm:423)
- `set_vsync_sp=0` (src/asm/20_menu.asm:424)
- `set_vsync_mp=0` (src/asm/20_menu.asm:425)
- `set_fps_menu=0` (src/asm/20_menu.asm:426)
More: [Module controls and context](../../../docs/modules/build.md).

## Rules and check status

- D-arch-77 (#288): the mod menu VSYNC list is ON / SOFT / ADAPTIVE (`list_vsync`, `help_vsync`, `src/asm/20_menu.asm`); the stored value is the list position, the ini keys are `vsyn3_menu` / `vsyn3_sp` / `vsyn3_mp`. [check: tests/emu_fps.py]
- D-arch-3: limit static image edits to cave mapping and the initial entry hook; install all other hooks at runtime. [no check yet]
- D-arch-3a: declare every patch in one runtime table, with any live-toggle mechanism beside its owning entry. [no check yet]
- D-arch-6a / D-arch-13: grow the cave per feature as needed, with no release byte limit; tickets report the byte delta, and every build flavour keeps page-table verification and per-module size reports. [no check yet]
More: [All module rules](../../../docs/modules/build.md).

## Mechanical flags

- static_patch_table: 415 lines, 10 branches (threshold 120 lines / 20 branches)
- build_page: 350 lines, 31 branches (threshold 120 lines / 20 branches)
- mod_ui_inject: 292 lines, 25 branches (threshold 120 lines / 20 branches)
- 25 buffers with unknown size
- 3 hooks without named containing stock functions
- 7 rules with no check

## Technique

```text
  Stock initial call at 0x15CB1
  kernel_init resolves exports + settings
  Reserve FB pool + install patch table
  Chain original initialization
```

Facts are conservative static candidates; unknown means unresolved.
