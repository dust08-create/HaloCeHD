# ui

## Purpose

Hold the MOD OPTIONS registry and the settings bytes in one place (which options exist, their value lists, pages, help and label text, ini keys, and the `set_*` bytes every other part reads), and inject the MOD OPTIONS menu into the stock `ui.map` tags after every map load.

## Owns

`src/ui_opts.c` (#411, slice U1 of #55; D-arch-120): the value lists and their UTF-16 strings, `mod_options` (24 rows of 20 B: label, list id, setting pointer, help table, ini key), `mod_pages` (5 rows of 36 B), `aa_p2i` / `aa_i2p`, `edit_pic_map`, the template names the tag injection verifies (`mod_tmpl_check`, `n_newtag`), every `set_*` byte (one `u8` global each) and `g_ip_en`. No accessors yet: the gate's dead-code check refuses C nothing reaches, so `ui_opt_n` / `key` / `get` / `set` come with the first C caller (the next slices of #55).
The asm keeps `equ` aliases in `src/asm/20_menu.asm` (the #370 pattern) and the literal counts `MOD_LIST_COUNT` 11, `PAGE_COUNT` 5, `MOD_OPT_COUNT` 24, `K_TOTAL` 113, which `ui_opts.c` mirrors with `_Static_assert`s.

`src/ui_inject.c` (#412, slice U2 of #55): `ui_boot` (the boot scratch block, `g_ui_scratch`: 0x30000 B = 192 KB of contiguous memory above Halo's fixed tag region, one allocation per boot, never freed) and `ui_inject` (after every map load: on `ui.map` it verifies the 13 templates by name, then with CR0.WP and interrupts off clones the Advanced Controls definitions into 5 pages, appends 113 new tag entries to a copy of the tag array in scratch, patches the profile edit list to 6 items and re-points the tag-array global). State: `g_ui_bump`, `g_ui_inject_status` (0 never, 1 ok, 2 no scratch or tag header, 3 not `ui.map`, 4 template mismatch, 5 out of scratch, 6 already injected: only the array pointer is restored), the template and new-tag data pointers (`g_new_data` 452 B, `g_tmpl_data`, `g_new_isustr` 113 B), `g_page_menu_tag`, `g_help_base`, `g_edit_list_tag`. The asm keeps `mod_menu_boot_init` and `ui_map_load_hook` as stubs that call `OCC_ui_boot` / `OCC_ui_inject`, and `equ` aliases for the state its dispatch code reads.

Files: `src/ui_opts.c`, `src/ui_inject.c`.

## Does NOT own

The menu's runtime events stay in `src/asm/20_menu.asm` (spinner init / save, help line, edit-list update; module build) until the next slices of #55. The ini file format and its writers belong to `src/asm/60_debug_tools.asm` (`ini_save`, `ini_load`) and `src/fsx.c` (filesystem); the playtest ini loop is in `src/playtest/64_playtest.asm`. Readers of the settings (30, 31, 33, 35, 36, 40, 41, 42, 45, 47, 49, 60, 61) use the aliases.

## Entry points and who calls them

`ui_boot` (from `kernel_init` through the `mod_menu_boot_init` stub) and `ui_inject` (from `ui_map_load_hook`, after `map_load` returns). The asm reads `mod_lists`, `mod_options`, `mod_pages`, `mod_tmpl_check`, `n_newtag`, `aa_p2i`, `aa_i2p`, `edit_pic_map`, `s_item`, `s_item_desc` and the `set_*` bytes through aliases.

## Budgets

Release bytes (#412): asm -3,712 B, C +3,392 B, net -320 B (playtest -336, telem -288). The scratch block `g_ui_scratch` is 192 KB of boot memory, unchanged. Work per map load: unchanged (the same copies, in the same order; `rep movsb` kept).

Release bytes (#411): asm -13,072 B, C +12,960 B, net -112 B (playtest -176, telem -160). Dead data deleted as unread: `set_wideui`, `s_tftri`, `h_tf1`, `g_ui_inject_count`, the unread `g_mod_settings` version byte.

Per-frame GPU work: none.

## Rules

- `mod_options` keeps the 20 B row layout (+4 list, +8 setting pointer, +12 help, +16 key) and `mod_pages` the 36 B row; `_Static_assert`s in `src/ui_opts.c` pin them because `ini_save`, `ini_load`, `64_playtest.asm` and `20_menu.asm` index them by offset. [check: _Static_assert, build]
- Key order = row order = the order of the lines in `halo_hd.ini`; a value is the setting byte. Changing either changes the ini bytes. [check: tests/emu_fs.py]
- Every `set_*` stays a separate scalar `u8` global (the knob scan reads them; nothing reads the block by offset). [check: knobs.tsv regeneration]
- The injection writes the same bytes in the same allocation order as the asm did (tag array copy, list ustrs, spinners, pages, item, entries, patches): tag ids and pointers inside the new tags depend on it. [check: emulator identity run on a synthetic `ui.map`, #412]
- Adding an option: one `UI_OPT` row, a settings byte with its alias in `20_menu.asm`, and the counts in both files. [check: _Static_assert / nasm `%error`]

## Design

C owns the data as `const` tables and string literals (`u"..."`), so the strings and tables cost the same bytes as the asm did, minus the alignment padding and the dead data. Only symbols the asm names are exported; the strings are static and stay reachable through the tables. No loops, no hot paths: SIMD rejected.

## Open questions

Moving the rest of `20_menu.asm` (spinner init / save events, help and edit-list dispatch, AA skip) to C is the next slice of #55; `20_menu.asm` joins this module then.
