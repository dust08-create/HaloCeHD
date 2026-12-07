# ui

Hold the MOD OPTIONS registry and the settings bytes in one place (which options exist, their value lists, pages, help and label text, ini keys, and the `set_*` bytes every other part reads), and inject the MOD OPTIONS menu into the stock `ui.map` tags after every map load. .

State: default-on in release. verification not recorded.
Release cave: <span title="3916 bytes">3.82 KB</span> (includes alignment).

## Routines

- `ui_opts_init` — ui_opts_init: sets the option selectors from the current settings when a MOD OPTIONS page opens (src/ui_menu.c:64)
- `ui_inject` — ui_inject: after each map load, adds the MOD OPTIONS menu when the loaded map is the stock UI map (src/ui_inject.c:333)
- `ui_gdi2` — ui_gdi2: the game-data-input handler of the menus: edit list description or mod page help (src/ui_menu.c:213)
- `ui_opts_save` — ui_opts_save: reads the edited selectors back into the settings (src/ui_menu.c:91)
- `ui_boot` — ui_boot: reserves the boot memory block the menu injection builds in (src/ui_inject.c:366)
- `ui_ustr` — ui_ustr: builds a string-list tag from a list of text pointers (src/ui_inject.c:82)
- `ui_aa_ok` — ui_aa_ok: says whether an AA type is usable in a resolution mode (src/ui_menu.c:117)
- `ui_salloc` — ui_salloc: hands out zeroed, 4-byte-aligned scratch storage and refuses requests beyond the block (src/ui_inject.c:69)
- `ui_clone` — ui_clone: copies an original menu record into scratch memory (src/ui_inject.c:77)
- `ui_page_of` — ui_page_of: finds which MOD OPTIONS page a menu widget is (src/ui_menu.c:47)
- `ui_tagid` — ui_tagid: makes the tag id of a new menu tag from its number (src/ui_inject.c:67)
- `ui_row_spinner` — ui_row_spinner: finds the value selector inside one option row (src/ui_menu.c:56)
- `ui_cp` — ui_cp: copies bytes with rep movsb, as the asm did (src/ui_inject.c:64)
- `ui_build` — ui_build: builds every new menu tag in scratch memory and patches the profile edit list (src/ui_inject.c:228)
- `ui_child` — ui_child: copies a child-widget reference and sets its target tag and optional vertical offset (src/ui_inject.c:99)
- `ui_page` — ui_page: builds one MOD OPTIONS page (title, help, rows, menu, screen) (src/ui_inject.c:109)
- `ui_row_label` — ui_row_label: chooses the label shown for a page row, an option label or a linked page title (src/ui_inject.c:106)
- `ui_wbytes` — ui_wbytes: counts the bytes of a UTF-16 string including its terminator (src/ui_inject.c:79)
- `ui_wp_off` — ui_wp_off: disables interrupts and CR0 write protection so tag memory can be edited (src/ui_inject.c:219)
- `ui_zero` — ui_zero: clears bytes with rep stosb (src/ui_inject.c:65)
- 4 more supporting routines; request `--card ui --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x0020903C / ? unnamed | `OCC_ui_opts_init` | description not established |

## Neighbours

Calls: no observed cross-module calls.
Called by: build (4).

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
- `aa_row_dyn`: <span title="12 bytes">12 B</span>; static in the cave
- `aa_row_res`: <span title="12 bytes">12 B</span>; static in the cave
- `kids`: size unknown; unknown
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).
- `p`: <span title="12 bytes">12 B</span>; unknown
- `kids`: <span title="0 bytes">0 B</span>; unknown
- `p`: <span title="0 bytes">0 B</span>; unknown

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

- The three engine entries keep their contracts: `ui_opts_init` returns 1 and pops its one stack argument (`ret 4`), the `mod_opts_save` stub does `mov al, 1; ret 4`, `ui_gdi2` pops its <span title="12 bytes">12 B</span> (stdcall) and the stub `ret`s; C keeps ebx / esi / edi / ebp, as the asm did. [check: emulator identity run on synthetic widgets, #413: ESP and the callee-saved registers after every call, the spinner / help / setting bytes, the whole widget arena hashed]
More: [All module rules](../../../docs/modules/ui.md).

## Mechanical flags

- ui_page: 108 lines, 24 branches (threshold 120 lines / 20 branches)
- 3 buffers with unknown size
- 1 hooks without named containing stock functions

## Technique

```text
  Shared helpers; no independent pipeline.
```

Facts are conservative static candidates; unknown means unresolved.
