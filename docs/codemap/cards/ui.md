# ui

Hold the MOD OPTIONS registry and the settings bytes in one place: which options exist, their value lists, pages, help and label text, ini keys, and the `set_*` bytes every other part reads. .

State: host-only. verification not recorded.
Release cave: <span title="30 bytes">30 B</span> (includes alignment).

## Routines


## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: no observed cross-module calls.
Called by: no observed cross-module calls.

## Buffers and lifetime

No indexed buffers.

## Knobs (source defaults)

- `set_res_menu=3` (src/ui_opts.c:198)
- `set_res_sp=3` (src/ui_opts.c:199)
- `set_res_mp=3` (src/ui_opts.c:200)
- `set_msaa_menu=0 (C zero initialization)` (src/ui_opts.c:201)
- `set_msaa_sp=0 (C zero initialization)` (src/ui_opts.c:202)
- `set_msaa_mp=0 (C zero initialization)` (src/ui_opts.c:203)
- `set_filter=0 (C zero initialization)` (src/ui_opts.c:204)
- `set_stats=0 (C zero initialization)` (src/ui_opts.c:205)
- `set_shot=0 (C zero initialization)` (src/ui_opts.c:206)
- `set_vsync_menu=0 (C zero initialization)` (src/ui_opts.c:207)
- `set_vsync_sp=0 (C zero initialization)` (src/ui_opts.c:208)
More: [Module controls and context](../../../docs/modules/ui.md).

## Rules and check status

- `mod_options` keeps the <span title="20 bytes">20 B</span> row layout (+4 list, +8 setting pointer, +12 help, +16 key) and `mod_pages` the <span title="36 bytes">36 B</span> row; `_Static_assert`s in `src/ui_opts.c` pin them because `ini_save`, `ini_load`, `64_playtest.asm` and `20_menu.asm` index them by offset. [check: _Static_assert, build]
- Key order = row order = the order of the lines in `halo_hd.ini`; a value is the setting byte. Changing either changes the ini bytes. [check: tests/emu_fs.py]
- Every `set_*` stays a separate scalar `u8` global (the knob scan reads them; nothing reads the block by offset). [check: knobs.tsv regeneration]
- Adding an option: one `UI_OPT` row, a settings byte with its alias in `20_menu.asm`, and the counts in both files. [check: _Static_assert / nasm `%error`]

## Mechanical flags

None at the recorded thresholds.

## Technique

```text
  Shared helpers; no independent pipeline.
```

Facts are conservative static candidates; unknown means unresolved.
