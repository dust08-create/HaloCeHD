# ui

## Purpose

Hold the MOD OPTIONS registry and the settings bytes in one place (which options exist, their value lists, pages, help and label text, ini keys, and the `set_*` bytes every other part reads), and inject the MOD OPTIONS menu into the stock `ui.map` tags after every map load.

## Owns

`src/ui_opts.c` (#411, slice U1 of #55; D-arch-120): the value lists and their UTF-16 strings, `mod_options` (25 rows of 20 B: label, list id, setting pointer, help table, ini key), `mod_pages` (6 rows of 36 B), `aa_p2i` / `aa_i2p`, `edit_pic_map`, the template names the tag injection verifies (`mod_tmpl_check`, `n_newtag`), every `set_*` byte (one `u8` global each) and `g_ip_en`. No accessors yet: the gate's dead-code check refuses C nothing reaches, so `ui_opt_n` / `key` / `get` / `set` come with the first C caller (the next slices of #55).
The asm keeps `equ` aliases in `src/asm/20_menu.asm` (the #370 pattern) and the literal counts `MOD_LIST_COUNT` 11, `PAGE_COUNT` 6, `MOD_OPT_COUNT` 25, `K_TOTAL` 131, which `ui_opts.c` mirrors with `_Static_assert`s.

`src/ui_inject.c` (#412, slice U2 of #55): `ui_boot` (the boot scratch block, `g_ui_scratch`: 0x30000 B = 192 KB of contiguous memory above Halo's fixed tag region, one allocation per boot, never freed) and `ui_inject` (after every map load: on `ui.map` it verifies the 13 templates by name, then with CR0.WP and interrupts off clones the Advanced Controls definitions into 6 pages, appends 131 new tag entries to a copy of the tag array in scratch, patches the profile edit list to 6 items and re-points the tag-array global). State: `g_ui_bump`, `g_ui_inject_status` (0 never, 1 ok, 2 no scratch or tag header, 3 not `ui.map`, 4 template mismatch, 5 out of scratch, 6 already injected: only the array pointer is restored), the template and new-tag data pointers (`g_new_data` 524 B, `g_tmpl_data`, `g_new_isustr` 131 B), `g_page_menu_tag`, `g_help_base`, `g_edit_list_tag`. The asm keeps `mod_menu_boot_init` and `ui_map_load_hook` as stubs that call `OCC_ui_boot` / `OCC_ui_inject`, and `equ` aliases for the state its dispatch code reads.

`src/ui_menu.c` (#413, slice U3 of #55): the menu events. `ui_opts_init` (event slot 3: the spinners show the settings, AA rows as the display position of the ini value) is the engine's EVT table target itself, a `GC_FAST` function (ECX = menu widget, a dummy EDX kept, one stack argument popped by the callee: `ret 4`, D-arch-121; returns 1). `ui_opts_save` (slot 4: spinners back into the settings, AA rows display position to ini value) is a fastcall helper called by the asm stub `mod_opts_save`, which keeps the engine contract (`ret 4`, AL = 1) and the three asm calls the save ends with (`res_request_for_map`, `g_ini_dirty`, `shot_opt_saved`). `ui_gdi2` (game-data-input slot 2) is called by the asm stub `gdi2_dispatch` (`push ms_ss; push res_modes; push ecx; call OCC_ui_gdi2`): on the profile edit list it remaps the description text and picture (clamped to 5, `edit_pic_map`), on a mod page it writes the help string index (`g_help_base[page][row]` + spinner value) after the AA skip. The AA skip (was `aa_menu_skip` + `aa_ok`): on the three ANTI-ALIASING rows, an AA type `res_compute` would clamp in the row's resolution mode (1080-class: OFF and GEAA only; supersample only in the direct, non-IR modes; DYNAMIC RESOLUTION counts as mode 6) is moved on to the next valid entry in the direction the player turned (wrapping; OFF is always valid); on first focus (`aa_prev` 0xFF) an invalid stored value goes to `res_compute`'s clamp target (1080-class: OFF, else 2X multisample). `res_modes` and `ms_ss` stay asm data of `30_res_modes.asm`; the stub passes their addresses, and nasm `times` asserts there pin `RES_MODE_COUNT` 5 and `MS_IDX_COUNT` 10 to the constants of `ui_menu.c`. `root_live_apply` is deleted: page 0 has link rows only, so the live apply never ran (`_Static_assert` on the root rows).

Files: `src/ui_opts.c`, `src/ui_inject.c`, `src/ui_menu.c`.

## Does NOT own

`src/asm/20_menu.asm` keeps only stubs, aliases and the map-load hook (module build): `mod_menu_boot_init`, `ui_map_load_hook`, `mod_opts_save`, `gdi2_dispatch`. The ini file format and its writers belong to `src/asm/60_debug_tools.asm` (`ini_save`, `ini_load`) and `src/fsx.c` (filesystem); the playtest ini loop is in `src/playtest/64_playtest.asm`. Readers of the settings (30, 31, 33, 35, 36, 40, 41, 42, 45, 47, 49, 60, 61) use the aliases.

## Entry points and who calls them

`ui_boot` (from `kernel_init` through the `mod_menu_boot_init` stub) and `ui_inject` (from `ui_map_load_hook`, after `map_load` returns). `ui_opts_init` (the engine's event table slot 3, direct), `ui_opts_save` (the `mod_opts_save` stub, event slot 4) and `ui_gdi2` (the `gdi2_dispatch` stub, gdi slot 2). `ui_map_pick` (#513, D-arch-156; called by `res_request_for_map` in its pushad frame, once per map change): the {SP, MP, MENU} choice of RESOLUTION, ANTI-ALIASING, VSYNC, FRAME RATE and TEXTURE FILTER by map type (1 = MP, 2 = MENU, anything else = SP). It writes the effective `set_vsync`, `set_fps`, `set_texfilt` and the new `set_dyn` (DYNAMIC RES of the map type: `set_dyn_menu` / `set_dyn_sp` / `set_dyn_mp`; appended after `g_ip_en`, no setting byte moved) and returns `res | msaa << 8`; `dyn_request` tests `set_dyn`. The asm reads `mod_lists`, `mod_options` and the `set_*` bytes through aliases.

## Budgets

Release bytes (#413): asm -848 B, C +992 B, cave +160 B (playtest asm -832, C +1024, cave +192; telem -848 / +1088 / +256; study -864 / +1088 / +256; ptagent -848 / +960 / +128). Work per call: a button press or a menu frame (the AA skip runs each frame the row is focused, as the asm did): a walk over at most 6 rows and at most 10 AA entries; SIMD rejected (not hot).

Release bytes (#412): asm -3,712 B, C +3,392 B, net -320 B (playtest -336, telem -288). The scratch block `g_ui_scratch` is 192 KB of boot memory, unchanged. Work per map load: unchanged (the same copies, in the same order; `rep movsb` kept).

Release bytes (#411): asm -13,072 B, C +12,960 B, net -112 B (playtest -176, telem -160). Dead data deleted as unread: `set_wideui`, `s_tftri`, `h_tf1`, `g_ui_inject_count`, the unread `g_mod_settings` version byte.

Per-frame GPU work: none.

## Rules

- The three engine entries keep their contracts: `ui_opts_init` returns 1 and pops its one stack argument (`ret 4`), the `mod_opts_save` stub does `mov al, 1; ret 4`, `ui_gdi2` pops its 12 B (stdcall) and the stub `ret`s; C keeps ebx / esi / edi / ebp, as the asm did. [check: emulator identity run on synthetic widgets, #413: ESP and the callee-saved registers after every call, the spinner / help / setting bytes, the whole widget arena hashed]
- `mod_options` keeps the 20 B row layout (+4 list, +8 setting pointer, +12 help, +16 key) and `mod_pages` the 36 B row; `_Static_assert`s in `src/ui_opts.c` pin them because `ini_save`, `ini_load`, `64_playtest.asm` and `20_menu.asm` index them by offset. [check: _Static_assert, build]
- Key order = row order = the order of the lines in `halo_hd.ini`; a value is the setting byte. Changing either changes the ini bytes. [check: tests/emu_fs.py]
- Every `set_*` stays a separate scalar `u8` global (the knob scan reads them; nothing reads the block by offset). [check: knobs.tsv regeneration]
- The injection writes the same bytes in the same allocation order as the asm did (tag array copy, list ustrs, spinners, pages, item, entries, patches): tag ids and pointers inside the new tags depend on it. [check: emulator identity run on a synthetic `ui.map`, #412]
- Adding an option: one `UI_OPT` row, a settings byte with its alias in `20_menu.asm`, and the counts in both files. [check: _Static_assert / nasm `%error`]
- D-arch-156 slice #514: option `DYNAMIC RES (MENU)` (`set_dyn_menu`, ini `dynres_menu`, default OFF, an old ini without the key gives OFF) is appended as option 24, and a sixth page DYNAMIC RESOLUTION (MENU, SP, MP, MAX, MIN: 5 rows, `UI_PAGE_MAXR` stays 6) holds all five dynamic-resolution rows; the root page has 5 link rows, RESOLUTION and ADVANCED have 4 each. `ui_menu.c` `aa_row_dyn[0]` is `&set_dyn_menu`, so the MENU AA row skips AA types the dynamic mode cannot use. `ui_map_pick` writes `set_dyn = set_dyn_menu` on the main menu (map type 2), so the menu now honours DYN MENU through `dyn_request`; `33_dyn_res.asm` needed no logic change (only its comment).
- D-arch-156 (owner 12-07, #471): every mod-menu option takes effect on the main menu (UI map, map type 2) as in gameplay, GEAA included; loading screens stay as they are. Quote: "we should ensure all the mod menu options apply to the main menu the same as gameplay, including GEAA, the load screen can still remain as is, for proper appearance it's already perfect." Refined (owner 12-07): the main menu becomes a third map-type setup alongside SP and MP; every per-map-type option (today res, AA, vsync, frame rate, texture filter) and every option with SP/MP variants, dynamic resolution first (`set_dyn_sp` / `set_dyn_mp`, which today return early on map type 2), gets a MENU variant applied in `res_request_for_map`; the governor and the other gameplay paths run on the menu; the only menu-only exception is skipping occlusion culling (see [culler](culler.md)). Quote: "things like dynamic resolution should have a seperate option for main menu, just as single and multiplayer have, essentially get the main menu on the standard gameplay set up like single and multiplayer, the main menu can uniquely skip occlusion culling though, as it's just a single model against a skybox."

## Design

C owns the data as `const` tables and string literals (`u"..."`), so the strings and tables cost the same bytes as the asm did, minus the alignment padding and the dead data. Only symbols the asm names are exported; the strings are static and stay reachable through the tables. No loops, no hot paths: SIMD rejected.

## Open questions

`20_menu.asm` (now stubs, aliases and the map-load hook) joins this module when the remaining slices of #55 let the stubs go.
