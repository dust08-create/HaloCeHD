# ui

Hold the MOD OPTIONS registry and the settings bytes in one place (which options exist, their value lists, pages, help and label text, ini keys, and the `set_*` bytes every other part reads), and inject the MOD OPTIONS menu into the stock `ui.map` tags after every map load. .

State: default-on in release. verification not recorded.
Release cave: <span title="2921 bytes">2.85 KB</span> (includes alignment).

## Routines

- `ui_inject` — ui_inject: after each map load, adds the MOD OPTIONS menu when the loaded map is the stock UI map (src/ui_inject.c:333)
- `ui_boot` — ui_boot: reserves the boot memory block the menu injection builds in (src/ui_inject.c:366)
- `ui_ustr` — ui_ustr: builds a string-list tag from a list of text pointers (src/ui_inject.c:82)
- `ui_salloc` — ui_salloc: hands out zeroed, 4-byte-aligned scratch storage and refuses requests beyond the block (src/ui_inject.c:69)
- `ui_clone` — ui_clone: copies an original menu record into scratch memory (src/ui_inject.c:77)
- `ui_tagid` — ui_tagid: makes the tag id of a new menu tag from its number (src/ui_inject.c:67)
- `ui_cp` — ui_cp: copies bytes with rep movsb, as the asm did (src/ui_inject.c:64)
- `ui_build` — ui_build: builds every new menu tag in scratch memory and patches the profile edit list (src/ui_inject.c:228)
- `ui_child` — ui_child: copies a child-widget reference and sets its target tag and optional vertical offset (src/ui_inject.c:99)
- `ui_page` — ui_page: builds one MOD OPTIONS page (title, help, rows, menu, screen) (src/ui_inject.c:109)
- `ui_row_label` — ui_row_label: chooses the label shown for a page row, an option label or a linked page title (src/ui_inject.c:106)
- `ui_wbytes` — ui_wbytes: counts the bytes of a UTF-16 string including its terminator (src/ui_inject.c:79)
- `ui_wp_off` — ui_wp_off: disables interrupts and CR0 write protection so tag memory can be edited (src/ui_inject.c:219)
- `ui_wp_on` — ui_wp_on: restores CR0 after the tag memory edits (src/ui_inject.c:225)
- `ui_zero` — ui_zero: clears bytes with rep stosb (src/ui_inject.c:65)

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: no observed cross-module calls.
Called by: build (2).

## Buffers and lifetime

- `g_ui_scratch`: <span title="196608 bytes">192 KB</span>; allocated at boot
- `nt`: <span title="35072 bytes">34.2 KB</span>; unknown
- `d`: <span title="480 bytes">480 B</span>; unknown
- `s`: <span title="256 bytes">256 B</span>; unknown
- `kids`: <span title="160 bytes">160 B</span>; unknown
- `d`: <span title="120 bytes">120 B</span>; unknown
- `d`: <span title="120 bytes">120 B</span>; unknown
- `g_new_isustr`: <span title="113 bytes">113 B</span>; static in the cave
- `kids`: <span title="80 bytes">80 B</span>; unknown
- `g_tmpl_data`: <span title="52 bytes">52 B</span>; static in the cave
- `s`: <span title="28 bytes">28 B</span>; unknown
- `g_page_menu_tag`: <span title="20 bytes">20 B</span>; static in the cave
- `p`: <span title="12 bytes">12 B</span>; unknown
- `kids`: <span title="0 bytes">0 B</span>; unknown
- `p`: <span title="0 bytes">0 B</span>; unknown

## Knobs (source defaults)

- `set_res_menu=3` (src/ui_opts.c:206)
- `set_res_sp=3` (src/ui_opts.c:207)
- `set_res_mp=3` (src/ui_opts.c:208)
- `set_msaa_menu=0 (C zero initialization)` (src/ui_opts.c:209)
- `set_msaa_sp=0 (C zero initialization)` (src/ui_opts.c:210)
- `set_msaa_mp=0 (C zero initialization)` (src/ui_opts.c:211)
- `set_filter=0 (C zero initialization)` (src/ui_opts.c:212)
- `set_stats=0 (C zero initialization)` (src/ui_opts.c:213)
- `set_shot=0 (C zero initialization)` (src/ui_opts.c:214)
- `set_vsync_menu=0 (C zero initialization)` (src/ui_opts.c:215)
- `set_vsync_sp=0 (C zero initialization)` (src/ui_opts.c:216)
More: [Module controls and context](../../../docs/modules/ui.md).

## Rules and check status

- `mod_options` keeps the <span title="20 bytes">20 B</span> row layout (+4 list, +8 setting pointer, +12 help, +16 key) and `mod_pages` the <span title="36 bytes">36 B</span> row; `_Static_assert`s in `src/ui_opts.c` pin them because `ini_save`, `ini_load`, `64_playtest.asm` and `20_menu.asm` index them by offset. [check: _Static_assert, build]
- Key order = row order = the order of the lines in `halo_hd.ini`; a value is the setting byte. Changing either changes the ini bytes. [check: tests/emu_fs.py]
- Every `set_*` stays a separate scalar `u8` global (the knob scan reads them; nothing reads the block by offset). [check: knobs.tsv regeneration]
More: [All module rules](../../../docs/modules/ui.md).

## Mechanical flags

- ui_page: 108 lines, 24 branches (threshold 120 lines / 20 branches)

## Technique

```text
  Shared helpers; no independent pipeline.
```

Facts are conservative static candidates; unknown means unresolved.
