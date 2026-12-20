; STATIC PATCH TABLE - RETIRED (#1072 Slice 4c, task-315)
; All unconditional, conditional (@TELEM/@!TELEM/@PLAYTEST/@DETCTR), data-table (EVT_TABLE/GDI_TABLE),
; and [0x170000, 0x180E40) rows have been baked into src/recipe/image.tsv (PR #1141/#1142/#1143/#1147/#1149 + S4c).
; apply_static_patches is retained as a single ret stub until its call site in src/asm/10_core_hooks.asm is removed.
apply_static_patches:
    ret
