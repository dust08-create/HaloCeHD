# ui

## Purpose

Hold the MOD OPTIONS registry and the settings bytes in one place: which options exist, their value lists, pages, help and label text, ini keys, and the `set_*` bytes every other part reads.

## Owns

`src/ui_opts.c` (#411, slice U1 of #55; D-arch-120): the value lists and their UTF-16 strings, `mod_options` (24 rows of 20 B: label, list id, setting pointer, help table, ini key), `mod_pages` (5 rows of 36 B), `aa_p2i` / `aa_i2p`, `edit_pic_map`, the template names the tag injection verifies (`mod_tmpl_check`, `n_newtag`), every `set_*` byte (one `u8` global each) and `g_ip_en`. No accessors yet: the gate's dead-code check refuses C nothing reaches, so `ui_opt_n` / `key` / `get` / `set` come with the first C caller (the next slices of #55).
The asm keeps `equ` aliases in `src/asm/20_menu.asm` (the #370 pattern) and the literal counts `MOD_LIST_COUNT` 11, `PAGE_COUNT` 5, `MOD_OPT_COUNT` 24, `K_TOTAL` 113, which `ui_opts.c` mirrors with `_Static_assert`s.

Files: `src/ui_opts.c`.

## Does NOT own

The menu itself stays in `src/asm/20_menu.asm` (tag injection, spinners, save / init events; module build) until the next slices of #55. The ini file format and its writers belong to `src/asm/60_debug_tools.asm` (`ini_save`, `ini_load`) and `src/fsx.c` (filesystem); the playtest ini loop is in `src/playtest/64_playtest.asm`. Readers of the settings (30, 31, 33, 35, 36, 40, 41, 42, 45, 47, 49, 60, 61) use the aliases.

## Entry points and who calls them

The asm reads `mod_lists`, `mod_options`, `mod_pages`, `mod_tmpl_check`, `n_newtag`, `aa_p2i`, `aa_i2p`, `edit_pic_map`, `s_item`, `s_item_desc` and the `set_*` bytes through aliases.

## Budgets

Release bytes (#411): asm -13,072 B, C +12,960 B, net -112 B (playtest -176, telem -160). Dead data deleted as unread: `set_wideui`, `s_tftri`, `h_tf1`, `g_ui_inject_count`, the unread `g_mod_settings` version byte.

Per-frame GPU work: none.

## Rules

- `mod_options` keeps the 20 B row layout (+4 list, +8 setting pointer, +12 help, +16 key) and `mod_pages` the 36 B row; `_Static_assert`s in `src/ui_opts.c` pin them because `ini_save`, `ini_load`, `64_playtest.asm` and `20_menu.asm` index them by offset. [check: _Static_assert, build]
- Key order = row order = the order of the lines in `halo_hd.ini`; a value is the setting byte. Changing either changes the ini bytes. [check: tests/emu_fs.py]
- Every `set_*` stays a separate scalar `u8` global (the knob scan reads them; nothing reads the block by offset). [check: knobs.tsv regeneration]
- Adding an option: one `UI_OPT` row, a settings byte with its alias in `20_menu.asm`, and the counts in both files. [check: _Static_assert / nasm `%error`]

## Design

C owns the data as `const` tables and string literals (`u"..."`), so the strings and tables cost the same bytes as the asm did, minus the alignment padding and the dead data. Only symbols the asm names are exported; the strings are static and stay reachable through the tables. No loops, no hot paths: SIMD rejected.

## Open questions

Moving the menu code of `20_menu.asm` (tag injection, spinner events) to C is the next slice of #55; `20_menu.asm` joins this module then.
