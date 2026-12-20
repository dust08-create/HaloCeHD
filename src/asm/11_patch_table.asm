; STATIC PATCH TABLE
; Runtime image patches; cave mapping, memory-limit flag and initial hook are applied by the builder.
; Runs from the hook at 0x15CB1 so it lands before D3D/device creation reads any of it.
; For each entry: if bytes == orig -> write new; if bytes == new -> already
; patched (idempotent reapplication); otherwise count mismatch
; and leave memory untouched.
; ============================================================================

apply_static_patches:
    pushad
    pushfd
    cli
    cld
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF             ; clear CR0.WP
    mov     cr0, eax

    mov     ebx, static_patch_table
.next:
    mov     edx, [ebx]                  ; target address
    test    edx, edx
    jz      .done
    movzx   ecx, word [ebx + 4]         ; length
    lea     ebp, [ebx + 6]              ; -> orig bytes

    ; compare target with orig
    mov     esi, ebp
    mov     edi, edx
    push    ecx
    repe    cmpsb
    pop     ecx
    je      .write

    ; compare target with new (already patched?)
    lea     esi, [ebp + ecx]
    mov     edi, edx
    push    ecx
    repe    cmpsb
    pop     ecx
    je      .advance
    inc     dword [static_patch_mismatches]
    jmp     .advance

.write:
    lea     esi, [ebp + ecx]            ; -> new bytes
    mov     edi, edx
    push    ecx
    rep     movsb
    pop     ecx

.advance:
    lea     ebx, [ebp + ecx*2]          ; next record
    jmp     .next

.done:
    pop     eax
    mov     cr0, eax                    ; restore WP
    popfd
    popad
    ret

static_patch_table:   ; unconditional .text + .d3d byte patches, rel32, d32, and abs32 rows: src/recipe/image.tsv (task-179 / #847 S5, task-186);
                      ; conditional rows (@TELEM/@!TELEM/@PLAYTEST/@DETCTR) moved to src/recipe/image.tsv (task-310 / #1072 S4b);
                      ; what stays is in [0x170000, 0x180E40) or a data-table slot
                      ; (EVT_TABLE / GDI_TABLE at 0x209030 / 0x208930: outside the builder's .text and .d3d mappings)
    ; P2a: switch_bsp success, mov [0x2E36BF], al -> CALL seam_bsp_stub (all flavours)

; --- RESOLUTION 640x480 -> 1280x720 constants (front buffer, descriptors, quarter-size effect buffer):
;     build-time patch rows in src/recipe/image.tsv (#847 S5)
; --- 128MB : D3D physical-address masks 0x03FFFFFF -> 0x07FFFFFF and
    ;   MmAllocateContiguousMemoryEx HighestAddress 0x03FFB000 -> 0x07FFB000
; --- Z: cache slots 6 -> 5 (D-arch-64, #244): cache005.map (47 MiB) is no longer created, the boot deletes it; the MP range becomes slots 3-4: build-time patch rows in src/recipe/image.tsv (#847 S5)

    ; --- MOD OPTIONS MENU  - see PART 2
    ; map_load call site: CALL 0x353B0 -> CALL ui_map_load_hook: build-time rel32 row in src/recipe/image.tsv (task-186)
    ; event handler fn table slot 3 'unused' -> ui_opts_init (src/ui_menu.c: a GC_FAST function, ECX = widget, ret 4; D-arch-121)
    PATCH_D32 EVT_TABLE + 3*4, 0x000CA160, OCC_ui_opts_init
    ; event handler fn table slot 4 'unused1' -> mod_opts_save
    PATCH_D32 EVT_TABLE + 4*4, 0x000CA160, mod_opts_save
    ; game data input fn table slot 2 'unused' -> gdi2_dispatch (the stub of ui_gdi2)
    PATCH_D32 GDI_TABLE + 2*4, 0x000C7400, gdi2_dispatch

    ; --- RESOLUTION SWITCHING  - see PART 3
    ; Present call sites -> present_hook: build-time rel32 rows in src/recipe/image.tsv (task-186)
    ; Present AA path: backbuffer-scale texcoord hook on the 3 quad-builder calls
    ; (tried rotating 2-surface AA fronts: 0x1853B5 2->1 / 0x1854B9 3->2 ->
    ;  black screen at launch on hw. Reverted; the 2-surface AA Present copies into
    ;  the front it just flipped to -> stair-step tear when the copy is slow.)
    ; texture filter override: deferred TSS flush call + SetTexture entry
    ; GPU timing markers in render_window (PERF STATS)
    ; fine GPU phases (PERF STATS detail lines)
    ; every Clear, including retail callers reached from caves, shares the colour/zeta clamp.
    ; A3: main-target colour clear (rasterizer_set_render_target 'mov eax,0xF3')
    ; LOAD stats: entry JMPs (displaced instructions re-run in the wrappers)
    ; (153 F2): Present's frames-in-flight spin (W3) and MakeRequestedSpace's GET spin (W10) -> WAIT GPU
    ; governor collision BSP vector recursion node test -> SSE (cbsp_node; cbsp_sse 0 = stock path)
    ; governor D3D GET-outside-the-ring readers -> pbj_getfix (the GPU inside a recorded copy = its use's ring position)
    ; @!TELEM governor rows (0x1842D0/0x1842D1, 0x08FC08, 0x08FC47): src/recipe/image.tsv (task-310 / #1072 S4b)
    ; OWNER shadows (src/features/shadows.c through the L0 thunks src/stock/thunks_shadows.asm; dropped the asm
    ; shadow module): receiver walk, blur skip, texture select, receiver draw (CHAIN: shadows -> culler o3_sub -> 0x7A3D0)
    ; OWNER shadows, round batch (src/shd_batch.c; knob shb_on 0 = one compare each, then the stock call): the walk call,
    ; the caster's RT 2 bind, the blur's RT 3 bind, the caster draw (shd_pre's tail -> shb_t_setup is the chain culler -> shadows)
    ; DROPPED: PATCH_D32 0x05B786 -> fp_wrap (first-person occluder: ~1.5 ms for 0-7 tris hidden; code kept)
    ; the 7 other 0x59550 sites (ptl_s1..7, /66 measure-only sprite test) call it stock again
    ; FRAME-TIME ATTRIBUTION (src/pf.c): coarse buckets in every flavour (TICK = ip_tick_wrap's tail, SEAM = gm_post's call)
    ; @DETCTR (ea_skin) + @TELEM fine bucket rows (21 rows): src/recipe/image.tsv (task-310 / #1072 S4b)
    ; ANA UI viewport map (0x07E98D) and the Present AA quad calls (0x18546E / 0x18550A / 0x185525):
    ; build-time rel32 rows in src/recipe/image.tsv (task-186)
    ; frame buffer pool: InitFB 'call [MmAllocateContiguousMemoryEx]' x3 -> call fb_pool_alloc; nop
    ; FreeFB 'mov ebx,[MmFreeContiguousMemory]' -> mov ebx, fb_pool_free; nop
    ; anamorphic HUD (HUD_DRAW_CALL) and CreateDevice (CREATEDEVICE_CALL):
    ; build-time rel32 rows in src/recipe/image.tsv (task-186)
    ; --- SP ON MP MAPS (from JMP patch, for testing MP resolution): 2 defaults 'min players' byte 2 -> 1,
    ; 3 compares 'cmp ...,2' -> 1: build-time patch rows in src/recipe/image.tsv (#847 S5)

    ; @TELEM network/D3D/input rows (18 logical hooks): src/recipe/image.tsv (task-310 / #1072 S4b)
    ; @PLAYTEST pt_coresave_hook (0x0BD6A0): src/recipe/image.tsv (task-310 / #1072 S4b)
    ; .d3d section hooks (VA >= 0x170000; outside .text file mapping of image.tsv)
    PATCH_D32 0x18014D, 0x0A26B0 - (0x18014C + 5), sky_draw_hook - (0x18014C + 5)
    ; #1101 child 1 (task-241): batch the per-bitmap NtYieldExecution in
    ; q_predict_model_textures (0x17A750). Both sites are in [0x170000,
    ; 0x180E40), so they stay runtime rows. PTEX_CALL is the precache
    ; (0x17A840) call instruction VA targeting 0x17A750; it is not in the
    ; clean-room bundle (only the caller function VA is), so assembly stops
    ; until the PM fills it from local RE -- the in-loop yield suppression
    ; must never apply without the ptex_wrap flush.
%define PTEX_CALL 0x17A864
    PATCH_D32 0x17A800, 0x12AA3 - (0x17A7FF + 5), ptex_yield - (0x17A7FF + 5)
    PATCH_D32 PTEX_CALL + 1, 0x17A750 - (PTEX_CALL + 5), ptex_wrap - (PTEX_CALL + 5)
    ; #1101 child 2 (task-248): radar rel32 rows baked in image.tsv (#1072 Slice 1)
    dd  0                               ; end of table



; ############################################################################
