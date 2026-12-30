# ui

## Purpose

Hold the MOD OPTIONS registry and the settings bytes in one place (which options exist, their value lists, pages, help and label text, ini keys, and the `set_*` bytes every other part reads), and inject the MOD OPTIONS menu into the stock `ui.map` tags after every map load.

## Owns

`src/ui_opts.c` (#411, slice U1 of #55; D-arch-120): the value lists and their UTF-16 strings, `mod_options` (rows of 20 B: label, list id, setting pointer, help table, ini key), `mod_pages` (rows of 36 B), `aa_p2i` / `aa_i2p`, `edit_pic_map`, the template names the tag injection verifies (`mod_tmpl_check`, `n_newtag`), every `set_*` byte (one `u8` global each) and `g_ip_en`.
The asm keeps `equ` aliases in `src/asm/20_menu.asm` (the #370 pattern) and the literal counts (`UI_LIST_COUNT` 15, `UI_PAGE_COUNT` 8, `MOD_OPT_COUNT` 22, `K_TOTAL` 195), which `ui_opts.c` mirrors with `_Static_assert`s.

`src/ui_inject.c` (#412, slice U2 of #55): `ui_boot` (the boot scratch block, `g_ui_scratch`: 0x30000 B = 192 KB of contiguous memory above Halo's fixed tag region, one allocation per boot, never freed) and `ui_inject` (after every map load: on `ui.map` it verifies the 13 templates by name, then with CR0.WP and interrupts off clones the Advanced Controls definitions into 6 pages, appends 131 new tag entries to a copy of the tag array in scratch, patches the profile edit list to 6 items and re-points the tag-array global). State: `g_ui_bump`, `g_ui_inject_status` (0 never, 1 ok, 2 no scratch or tag header, 3 not `ui.map`, 4 template mismatch, 5 out of scratch, 6 already injected: only the array pointer is restored), the template and new-tag data pointers (`g_new_data` 524 B, `g_tmpl_data`, `g_new_isustr` 131 B), `g_page_menu_tag`, `g_help_base`, `g_edit_list_tag`. The asm keeps `mod_menu_boot_init` and `ui_map_load_hook` as stubs that call `OCC_ui_boot` / `OCC_ui_inject`, and `equ` aliases for the state its dispatch code reads.

`src/ui_menu.c` (#413, slice U3 of #55; `src/asm/20_menu.asm` fully retired in #55 Wave 5): direct static XBE replacements for the menu events and map-load hook (`src/recipe/image.tsv`). `ui_opts_init` (EVT slot 3 at `0x20903C`) and `ui_opts_save` (EVT slot 4 at `0x209040`) are both `GC_FAST` engine entries (`ret 4`, AL = 1); `ui_opts_save` writes back spinner values, clamps mode-locked deps, calls `rm_request_for_map_c()` directly, marks `g_ini_dirty = 1`, and triggers `shot_opt_saved_c()` (owning `g_shot_prev` and `g_cap_*` directly in C). `ui_gdi2` (GDI slot 2 at `0x208938`) is a direct `GC_FAST` (`ECX = widget`, `ret`) engine entry reading `g_rm_ctx->res_modes` and `g_rm_ctx->ms_ss` without an ASM trampoline. `ui_map_load_hook` (`0x58DD5` -> `0x353B0`, `GC_STD`) owns the full map-load lifecycle directly in C (`res_gpu_idle_direct()`, `pp_ip_map_teardown()`, `mem_map_end()`, `mem_tag_tail_evacuate()`, stock `0x353B0`, `g_st_font_map = 0`, `mem_tag_tail_register()`, `ui_inject()`, `rm_request_for_map_c()`).

Files: `src/ui_opts.c`, `src/ui_inject.c`, `src/ui_menu.c`.

## Does NOT own

The ini file format and its writers belong to `src/asm/60_debug_tools.asm` (`ini_save`, `ini_load`) and `src/fsx.c` (filesystem); the playtest ini loop is in `src/playtest/64_playtest.asm`. Remaining ASM files reference C-owned settings (`OCC_set_*`, `OCC_mod_options`, `OCC_mod_lists`, `OCC_g_ip_en`) directly.

## Entry points and who calls them

`ui_boot` (called directly as `OCC_ui_boot` from `kernel_init`), `ui_map_load_hook` (static `rel32` at `0x58DD5` -> `0x353B0`, calls `ui_inject`), `ui_opts_init` (EVT slot 3 at `0x20903C`), `ui_opts_save` (EVT slot 4 at `0x209040`), and `ui_gdi2` (GDI slot 2 at `0x208938`). `ui_map_pick` (#513, D-arch-156; called directly by `rm_request_for_map_c` in `src/res_modes.c`): picks {SP, MP, MENU} RESOLUTION, ANTI-ALIASING, VSYNC, and FRAME RATE by map type.

## Budgets

Release bytes (#413): asm -848 B, C +992 B, cave +160 B (playtest asm -832, C +1024, cave +192; telem -848 / +1088 / +256; study -864 / +1088 / +256; ptagent -848 / +960 / +128). Work per call: a button press or a menu frame (the AA skip runs each frame the row is focused, as the asm did): a walk over at most 6 rows and at most 10 AA entries; SIMD rejected (not hot).

Release bytes (#412): asm -3,712 B, C +3,392 B, net -320 B (playtest -336, telem -288). The scratch block `g_ui_scratch` is 192 KB of boot memory, unchanged. Work per map load: unchanged (the same copies, in the same order; `rep movsb` kept).

Release bytes (#411): asm -13,072 B, C +12,960 B, net -112 B (playtest -176, telem -160). Dead data deleted as unread: `set_wideui`, `s_tftri`, `h_tf1`, `g_ui_inject_count`, the unread `g_mod_settings` version byte.

Per-frame GPU work: none.

## Rules

- D-arch-284 (owner 12-12, #802): the main menu row GAME DEMOS is EXIT GAME, always shown (event 0 of tag 911, fn 86, which hid it without the XDemos folder, no longer runs); A / START open a confirm (clones of the delete-profile confirm: modal, box, text box, a ustr "Are you sure you wish to exit the game? The console will restart."; B cancels) and its YES, event slot 87 (stock `0xCA020`, the demos launch flag, which only that row used), runs `ui_exit_yes`, which restarts the console cold through `smc_reset_polled` (kern.c, the polled SMC reset, C since #802; works on the retail, host and our kernel, interrupts off, bounded, 0xCF9 as the last resort). The other rows are bitmaps of their words, so the row has no bitmap and draws its string in `large_ui`, centred (the engine whitens it on focus). Release bytes +928 (asm -96, C module +1024; measured by `h7 gate` at the head), no GPU work, 4 new tags, no new memory (the scratch block holds them). Fns 86 and 87 occur in the stock ui.map only on tag 911 (scan of all 485 widget definitions, 243 events: fn 86 once, event 0; fn 87 twice, events 1 and 2). A YES in the one frame between a settings change and the present hook's ini write is ignored (`g_ini_dirty`); the hook clears the flag before it tries the write (60_debug_tools.asm), so a failed write cannot keep it set. [check: hardware, 12-14: the row, the confirm, B cancels, YES silences the link like `xbx reboot`]

- The three engine entries keep their contracts directly in C (`#55` Wave 5): `ui_opts_init` and `ui_opts_save` (`GC_FAST`, `ret 4`, AL = 1), `ui_gdi2` (`GC_FAST`, `ret`), and `ui_map_load_hook` (`GC_STD`, `ret 4`, EAX = scenario tag id); C preserves ebx / esi / edi / ebp.
- `mod_options` keeps the 20 B row layout (+4 list, +8 setting pointer, +12 help, +16 key) and `mod_pages` the 36 B row; `_Static_assert`s in `src/ui_opts.c` pin them because `ini_save`, `ini_load`, `64_playtest.asm` and `20_menu.asm` index them by offset. [check: _Static_assert, build]
- Key order = row order = the order of the lines in `halo_hd.ini`; a value is the setting byte. Changing either changes the ini bytes. [check: tests/emu_fs.py]
- Every `set_*` stays a separate scalar `u8` global (nothing reads the block by offset).
- The injection writes the same bytes in the same allocation order as the asm did (tag array copy, list ustrs, spinners, pages, item, entries, patches): tag ids and pointers inside the new tags depend on it. [check: emulator identity run on a synthetic `ui.map`, #412]
- Adding an option: one `UI_OPT` row, a settings byte with its alias in `20_menu.asm`, and the counts in both files. [check: _Static_assert / nasm `%error`]
- `#1374` / `#1470` Texture filtering options: `ADAPTIVE TEXTURING` and `TEX FILTER` are retired from `mod_pages[2]`; `ANISO` (`1X..8X`) is user-controlled directly.
- `#1470` Dynamic Resolution (`DYNAMIC RESOLUTION` page, `DYN MAX`/`DYN MIN`, `set_dyn_*`) is excised from MOD OPTIONS.
- D-arch-271 / D-arch-279 (owner 12-12, #786): option `DISK SPEED` (`set_disk`, ini `disk_speed`, UDMA 2 to 6 as the list index 0..4, default UDMA 2; the list also holds UDMA 1 and 0 as indexes 5 and 6, shown only, UDMA 6 included in every flavour, `UD_TOP`) is appended on the ADVANCED page, with its own list and the help strings of its states; `set_disk_try` (ini `disk_try`) is on no page: it only gives the "trying" mark an ini line. The row is not a plain spinner: `ui_opts_init` shows the mode in use (`ud_row_init`, a fresh IDENTIFY), `ui_gdi2` keeps the spinner on what the drive offers (`ud_row`, the AA-skip pattern) and picks the help string (`ud_help_off`: the value's, or the state's), `ui_opts_save` hands the value to `ud_commit` (applied and tested; `set_disk` is theirs) instead of storing it. `ui_inject` calls `ud_loaded` after a map load that is not `ui.map` while the mark is set. All the rules and the console side are in [filesystem](filesystem.md#disk-speed-786-d-arch-271-d-arch-279-d-arch-282).
- D-arch-156 (owner 12-07, #471): every mod-menu option takes effect on the main menu (UI map, map type 2) as in gameplay, GEAA included; loading screens stay as they are. Quote: "we should ensure all the mod menu options apply to the main menu the same as gameplay, including GEAA, the load screen can still remain as is, for proper appearance it's already perfect." Refined (owner 12-07): the main menu becomes a third map-type setup alongside SP and MP; every per-map-type option (res, AA, vsync, frame rate) gets a MENU variant applied in `res_request_for_map`; gameplay paths run on the menu; the only menu-only exception is skipping occlusion culling (see [culler](culler.md)).
- `#1189` Canonical `720p`-normalized HUD (`src/gpu_hybrid.c` `hybrid_hud_720` + `vp_scale_xy`) & `1080I FIELD` `60 FPS` lockout: non-720p modes (`480P ANA`, `1080I`, `1080I FIELD`) enter canonical `1280x720` (`HYU_720_MODE`) UI space during the HUD pass and linearly map D3D viewports onto `(physW, physH)` (`1.5x X, 0.75x Y` on `1920x540`), normalizing HUD physical size to `720p` across all resolutions while rasterizing `1080I FIELD` HUD at full `1920px` horizontal sharpness with `0` extra RAM. When a map type selects `1080I FIELD` (`list_res == 3`), `ui_clamp_res_deps()`, `ui_fps_skip()`, and `ui_map_pick()` force `set_fps_* = 1` (`60 FPS`) and lock out the `30 FPS` spinner choice. [check: `tools/hosttest/res_1080i_field_test.go`, hardware]

## Design

C owns the data as `const` tables and string literals (`u"..."`), so the strings and tables cost the same bytes as the asm did, minus the alignment padding and the dead data. Only symbols the asm names are exported; the strings are static and stay reachable through the tables. No loops, no hot paths: SIMD rejected.

Help text is the exception (#55 pay-for): the 68 `h_*` strings are one raw-DEFLATE blob (`ui_help_z` in `src/ui_opts.c`, canonical text in `tools/hosttest/ui_help_test.go`), inflated once per `ui_build` by the stock zlib 1.1.3 inflate (the `ui_bake.c` ABI) into a reserve at the top of `g_ui_scratch` that is dead tail again after the build. Help tables, page link help and action help hold `u16` offsets into the inflated blob, so the 20 B `mod_options` and 36 B `mod_pages` rows are unchanged; a failed inflate fails the build (status 5) before any tag is written.

## Open questions

None (all menu stubs and `src/asm/20_menu.asm` retired into `src/ui_menu.c` in `#55` Wave 5).
