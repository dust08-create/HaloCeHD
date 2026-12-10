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

static_patch_table:
    ; P2a: switch_bsp success, mov [0x2E36BF], al -> CALL seam_bsp_stub (all flavours)
    PATCH     0x058DB0, {0xA2}, {0xE8}
    PATCH_D32 0x058DB1, 0x002E36BF, seam_bsp_stub - (0x058DB0 + 5)

; --- RESOLUTION 640x480 -> 1280x720 : front buffer / device setup
    ; D3D present params BackBufferWidth   640 -> 1280
    PATCH 0x07F1A4, {0x80, 0x02, 0x00, 0x00}, {0x00, 0x05, 0x00, 0x00}
    ; D3D present params BackBufferHeight  480 -> 720
    PATCH 0x07F1AC, {0xE0, 0x01, 0x00, 0x00}, {0xD0, 0x02, 0x00, 0x00}
    ; CreateDevice BehaviorFlags 0x40 -> 0x50 (adds 0x10)
    PATCH 0x07F17C, {0x40}, {0x50}
    ; CreateDevice BehaviorFlags 0x40 -> 0x50 (2nd call site)
    PATCH 0x07FB76, {0x40}, {0x50}
    ; mov esi, 640 -> 1280   (g_window_bounds width)
    PATCH 0x07FA98, {0x80, 0x02, 0x00, 0x00}, {0x00, 0x05, 0x00, 0x00}
    ; mov edx, 480 -> 720    (g_window_bounds height)
    PATCH 0x07FA9D, {0xE0, 0x01, 0x00, 0x00}, {0xD0, 0x02, 0x00, 0x00}
    ; title-safe rect x0  0x30 -> 0x60
    PATCH 0x07FAD1, {0x30, 0x00}, {0x60, 0x00}
    ; title-safe rect x1  0x250 -> 0x4A0
    PATCH 0x07FADA, {0x50, 0x02}, {0xA0, 0x04}
    ; title-safe rect y0  0x24 -> 0x36
    PATCH 0x07FAE3, {0x24, 0x00}, {0x36, 0x00}
    ; title-safe rect y1  0x1BC -> 0x29A
    PATCH 0x07FAEC, {0xBC, 0x01}, {0x9A, 0x02}
    ; mov [esp+40],ebp / mov [esp+34],ebx -> mov dword [esp+40],0x51
    ;   present Flags = 0x51 (LOCKABLE|WIDESCREEN|PROGRESSIVE). NOTE: V1 also drops
    ;   the original 'mov [esp+34],ebx' store - kept identical to V1 here.
    PATCH 0x07FAFA, {0x89, 0x6C, 0x24, 0x40, 0x89, 0x5C, 0x24, 0x34}, {0xC7, 0x44, 0x24, 0x40, 0x51, 0x00, 0x00, 0x00}
; --- RESOLUTION : surface/texture descriptors 0x271DF27F (640x480) -> 0x4F2CF4FF (1280x720)
    ; descriptor imm
    PATCH 0x07FC81, {0x7F, 0xF2, 0x1D, 0x27}, {0xFF, 0xF4, 0x2C, 0x4F}
    ; descriptor imm
    PATCH 0x07FCEB, {0x7F, 0xF2, 0x1D, 0x27}, {0xFF, 0xF4, 0x2C, 0x4F}
; --- RESOLUTION : full-screen rects 640x480 -> 1280x720
; --- RESOLUTION : 2D/screen-space floats 320x240 -> 640x360 (half of 640x480 -> half of 1280x720)
; --- RESOLUTION : quarter-size effect buffer 320x240 -> 640x360 - planar reflection / cloak target
    ; CreateTexture height 240 -> 360
    PATCH 0x07FD05, {0xF0, 0x00, 0x00, 0x00}, {0x68, 0x01, 0x00, 0x00}
    ; CreateTexture width  320 -> 640
    PATCH 0x07FD0A, {0x40, 0x01, 0x00, 0x00}, {0x80, 0x02, 0x00, 0x00}
; --- RESOLUTION : .rdata reciprocal constants - cloak effect
; --- PILLARBOX RECT CODE REWRITE (fixed 160,0 - 1120,720 rect, skips bounds calc)
; --- 128MB : D3D physical-address masks 0x03FFFFFF -> 0x07FFFFFF and
    ;   MmAllocateContiguousMemoryEx HighestAddress 0x03FFB000 -> 0x07FFB000
    PATCH 0x181CFA, {0xFF, 0xFF, 0xFF, 0x03}, {0xFF, 0xFF, 0xFF, 0x07}
    PATCH 0x184ACE, {0xFF, 0xFF, 0xFF, 0x03}, {0xFF, 0xFF, 0xFF, 0x07}
    PATCH 0x184C6E, {0x00, 0xB0, 0xFF, 0x03}, {0x00, 0xB0, 0xFF, 0x07}
    PATCH 0x184C91, {0xFF, 0xFF, 0xFF, 0x03}, {0xFF, 0xFF, 0xFF, 0x07}
    PATCH 0x18588C, {0x00, 0xB0, 0xFF, 0x03}, {0x00, 0xB0, 0xFF, 0x07}
    PATCH 0x1858B1, {0xFF, 0xFF, 0xFF, 0x03}, {0xFF, 0xFF, 0xFF, 0x07}
    PATCH 0x18594D, {0x00, 0xB0, 0xFF, 0x03}, {0x00, 0xB0, 0xFF, 0x07}
    PATCH 0x185972, {0xFF, 0xFF, 0xFF, 0x03}, {0xFF, 0xFF, 0xFF, 0x07}
    PATCH 0x1859F6, {0xFF, 0xFF, 0xFF, 0x03}, {0xFF, 0xFF, 0xFF, 0x07}
    PATCH 0x185A3E, {0xFF, 0xFF, 0xFF, 0x03}, {0xFF, 0xFF, 0xFF, 0x07}
    PATCH 0x185A92, {0x00, 0xB0, 0xFF, 0x03}, {0x00, 0xB0, 0xFF, 0x07}
    PATCH 0x185AB9, {0xFF, 0xFF, 0xFF, 0x03}, {0xFF, 0xFF, 0xFF, 0x07}
    PATCH 0x1881DA, {0xFF, 0xFF, 0xFF, 0x03}, {0xFF, 0xFF, 0xFF, 0x07}
    PATCH 0x188B32, {0x00, 0xB0, 0xFF, 0x03}, {0x00, 0xB0, 0xFF, 0x07}
    PATCH 0x188C24, {0x00, 0xB0, 0xFF, 0x03}, {0x00, 0xB0, 0xFF, 0x07}
    PATCH 0x188D08, {0x00, 0xB0, 0xFF, 0x03}, {0x00, 0xB0, 0xFF, 0x07}
    PATCH 0x188DC2, {0xFF, 0xAF, 0xFF, 0x03}, {0xFF, 0xAF, 0xFF, 0x07}
    PATCH 0x188E44, {0x00, 0xB0, 0xFF, 0x03}, {0x00, 0xB0, 0xFF, 0x07}
    PATCH 0x188E9F, {0xFF, 0xAF, 0xFF, 0x03}, {0xFF, 0xAF, 0xFF, 0x07}
    PATCH 0x188EB6, {0xFF, 0xAF, 0xFF, 0x03}, {0xFF, 0xAF, 0xFF, 0x07}
    PATCH 0x188ED0, {0xFF, 0xAF, 0xFF, 0x03}, {0xFF, 0xAF, 0xFF, 0x07}
    PATCH 0x188EE7, {0xFF, 0xAF, 0xFF, 0x03}, {0xFF, 0xAF, 0xFF, 0x07}
    PATCH 0x188F06, {0xFF, 0xAF, 0xFF, 0x03}, {0xFF, 0xAF, 0xFF, 0x07}
    PATCH 0x188F2B, {0xFF, 0xAF, 0xFF, 0x03}, {0xFF, 0xAF, 0xFF, 0x07}
    PATCH 0x188FD0, {0xFF, 0xAF, 0xFF, 0x03}, {0xFF, 0xAF, 0xFF, 0x07}
    PATCH 0x18AEC2, {0xFF, 0xFF, 0xFF, 0x03}, {0xFF, 0xFF, 0xFF, 0x07}
; --- Z: cache slots 6 -> 5 (D-arch-64, #244): cache005.map (47 MiB) is no longer created, the boot deletes it; the MP range becomes slots 3-4
    PATCH 0x032F74, {0x05}, {0x04}      ; zcache_pick_slot: imm of mov ebp,5 @0x32F73 (MP range end)
    PATCH 0x0330A0, {0x06}, {0x05}      ; zcache_find_slot: imm of cmp si,6 @0x3309D (name lookup over 5 slots)
    PATCH 0x03376F, {0x06}, {0x05}      ; zcache_boot_create: imm of cmp di,6 @0x3376C (create loop over 5 slots)
    PATCH 0x0335AB, {0x06}, {0x04}      ; zcache_boot_create: imm of mov eax,6 @0x335AA (boot delete now starts at cache005)

    ; --- MOD OPTIONS MENU  - see PART 2
    ; map_load call site: CALL 0x353B0 -> CALL ui_map_load_hook (rel32 at +1)
    PATCH_D32 0x058DD5, MAP_LOAD_FUNC - (MAP_LOAD_CALL + 5), ui_map_load_hook - (MAP_LOAD_CALL + 5)
    ; event handler fn table slot 3 'unused' -> ui_opts_init (src/ui_menu.c: a GC_FAST function, ECX = widget, ret 4; D-arch-121)
    PATCH_D32 EVT_TABLE + 3*4, 0x000CA160, OCC_ui_opts_init
    ; event handler fn table slot 4 'unused1' -> mod_opts_save
    PATCH_D32 EVT_TABLE + 4*4, 0x000CA160, mod_opts_save
    ; game data input fn table slot 2 'unused' -> gdi2_dispatch (the stub of ui_gdi2)
    PATCH_D32 GDI_TABLE + 2*4, 0x000C7400, gdi2_dispatch

    ; --- RESOLUTION SWITCHING  - see PART 3
    PATCH_D32 PRESENT_CALL + 1, D3D_PRESENT - (PRESENT_CALL + 5), present_hook - (PRESENT_CALL + 5)
    PATCH_D32 PRESENT_CALL2 + 1, D3D_PRESENT - (PRESENT_CALL2 + 5), present_hook - (PRESENT_CALL2 + 5)
    ; Present AA path: backbuffer-scale texcoord hook on the 3 quad-builder calls
    ; (tried rotating 2-surface AA fronts: 0x1853B5 2->1 / 0x1854B9 3->2 ->
    ;  black screen at launch on hw. Reverted; the 2-surface AA Present copies into
    ;  the front it just flipped to -> stair-step tear when the copy is slow.)
    PATCH     0x1853C3, {0x74, 0x30}, {0x90, 0x90}  ; AA Present: rotate fronts even if IMMEDIATE
    PATCH     0x185461, {0x75}, {0xEB}            ; never the IMMEDIATE branch (flip arg via vsync_apply)
    PATCH_D32 0x05D3D0, 0x11A3A0 - (0x05D3CF + 5), cine_overlay_hook - (0x05D3CF + 5)   ; cinematic overlay -> hybrid UI
    PATCH_D32 0x06C6C7, 0x080250 - (0x06C6C6 + 5), zoom_mask_bind1 - (0x06C6C6 + 5)   ; zoom: mask bound to stage 0
    PATCH_D32 0x06C6F3, 0x181950 - (0x06C6F2 + 5), zoom_mask_bind2 - (0x06C6F2 + 5)
    PATCH_D32 0x06C5A7, 0x181950 - (0x06C5A6 + 5), zoom_mask_bind3 - (0x06C5A6 + 5)
    PATCH_D32 0x06C61B, 0x181950 - (0x06C61A + 5), zoom_mask_bind4 - (0x06C61A + 5)
    PATCH     0x063E80, {0xD9}, {0xE9}            ; ANA flare aspect
    ; texture filter override: deferred TSS flush call + SetTexture entry
    PATCH_D32 0x187367, 0x1862B0 - (0x187366 + 5), tex_filter_hook - (0x187366 + 5)
    ; GPU timing markers in render_window (PERF STATS)
    PATCH_D32 0x05D4DE, 0x17FCC0 - (0x05D4DD + 5), gm_sky - (0x05D4DD + 5)
    PATCH_D32 0x05D4E3, 0x0D80C0 - (0x05D4E2 + 5), gm_prep - (0x05D4E2 + 5)
    PATCH_D32 0x05D4ED, 0x05B760 - (0x05D4EC + 5), gm_obj - (0x05D4EC + 5)
    PATCH_D32 0x05D4F2, 0x0542F0 - (0x05D4F1 + 5), bsp_collect - (0x05D4F1 + 5)  ;
    PATCH_D32 0x05D4F7, 0x054740 - (0x05D4F6 + 5), gm_bsp1 - (0x05D4F6 + 5)
    PATCH_D32 0x05D4FC, 0x060560 - (0x05D4FB + 5), gm_bsp1e - (0x05D4FB + 5)
    PATCH_D32 0x05D6C8, 0x0769D0 - (0x05D6C7 + 5), gm_lmap - (0x05D6C7 + 5)
    PATCH_D32 0x05D7EE, 0x10C300 - (0x05D7ED + 5), gm_bspe - (0x05D7ED + 5)
    PATCH_D32 0x05D8C2, 0x0606B0 - (0x05D8C1 + 5), gm_post - (0x05D8C1 + 5)
    ; fine GPU phases (PERF STATS detail lines)
    PATCH_D32 0x05D4C7, 0x0800E0 - (0x05D4C6 + 5), gm_wb - (0x05D4C6 + 5)
    PATCH_D32 0x05D518, 0x093C00 - (0x05D517 + 5), gm_lgt - (0x05D517 + 5)
    PATCH_D32 0x05D522, 0x07C200 - (0x05D521 + 5), gm_dc1 - (0x05D521 + 5)
    PATCH_D32 0x05D5CD, 0x0758E0 - (0x05D5CC + 5), gm_shd - (0x05D5CC + 5)
    PATCH_D32 0x05D5FF, 0x07C200 - (0x05D5FE + 5), gm_dc2 - (0x05D5FE + 5)
    PATCH_D32 0x05D694, 0x093DD0 - (0x05D693 + 5), gm_spl - (0x05D693 + 5)
    PATCH_D32 0x05D706, 0x075780 - (0x05D705 + 5), gm_p2 - (0x05D705 + 5)
    PATCH_D32 0x05D755, 0x054010 - (0x05D754 + 5), gm_p3 - (0x05D754 + 5)
    PATCH_D32 0x05D77B, 0x054010 - (0x05D77A + 5), gm_p4 - (0x05D77A + 5)
    PATCH_D32 0x05D7AC, 0x054010 - (0x05D7AB + 5), gm_trs - (0x05D7AB + 5)
    PATCH_D32 0x05D7B9, 0x074D10 - (0x05D7B8 + 5), gm_p6 - (0x05D7B8 + 5)
    PATCH_D32 0x05D806, 0x05E270 - (0x05D805 + 5), gm_tr1 - (0x05D805 + 5)
    PATCH_D32 0x05D854, 0x054C10 - (0x05D853 + 5), gm_wat - (0x05D853 + 5)
    PATCH_D32 0x05D85B, 0x05E270 - (0x05D85A + 5), gm_tr2 - (0x05D85A + 5)
    PATCH_D32 0x05D871, 0x073FD0 - (0x05D870 + 5), gm_fog - (0x05D870 + 5)
    ; every Clear, including retail callers reached from caves, shares the colour/zeta clamp.
    PATCH     0x1830A0, {0x83, 0xEC, 0x38, 0x53, 0x55}, {0xE9, 0, 0, 0, 0}
    PATCH_D32 0x1830A1, 0, OCC_gown_clear - (0x1830A0 + 5)
    ; A3: main-target colour clear (rasterizer_set_render_target 'mov eax,0xF3')
    PATCH_D32 0x093DA5, 0x0544D0 - (0x093DA4 + 5), lsc_544d0 - (0x093DA4 + 5)   ; A1 light scissor
    PATCH_D32 0x093EE3, 0x0547A0 - (0x093EE2 + 5), lsc_547a0 - (0x093EE2 + 5)
    PATCH_D32 0x18014D, 0x0A26B0 - (0x18014C + 5), sky_draw_hook - (0x18014C + 5)   ; A4 sky skip
    ; LOAD stats: entry JMPs (displaced instructions re-run in the wrappers)
    PATCH     0x1882D0, {0x55, 0x56, 0x8B, 0x74, 0x24, 0x0C}, {0xE9, 0, 0, 0, 0, 0x90}
    PATCH_D32 0x1882D1, 0, ld_bot - (0x1882D0 + 5)
    PATCH     0x181170, {0xA1}, {0xE9}
    ; (153 F2): Present's frames-in-flight spin (W3) and MakeRequestedSpace's GET spin (W10) -> WAIT GPU
    PATCH     0x185694, {0xE8, 0xB7, 0x28, 0x00, 0x00}, {0xE9, 0, 0, 0, 0}
    PATCH_D32 0x185695, 0, w3_spin - (0x185694 + 5)
    PATCH     0x188506, {0xB9, 0x90, 0x01, 0x00, 0x00}, {0xE9, 0, 0, 0, 0}
    PATCH_D32 0x188507, 0, w10_spin - (0x188506 + 5)
    PATCH     0x188559, {0x8B, 0xCE, 0xE8, 0xD0, 0xFA, 0xFF, 0xFF}, {0xE9, 0, 0, 0, 0, 0x90, 0x90}
    PATCH_D32 0x18855A, 0, w10_end - (0x188559 + 5)
%ifdef HANGG
    PATCH     0x188180, {0x51, 0xA1, 0x78, 0xF1, 0x18, 0x00}, {0xE9, 0, 0, 0, 0, 0x90}     ; #670: CDevice_KickOff -> dw_kick_hook (the dw GPU ring)
    PATCH_D32 0x188181, 0, dw_kick_hook - (0x188180 + 5)
    PATCH     0x19B603, {0x55, 0x8B, 0xEC, 0x51, 0x51}, {0xE9, 0, 0, 0, 0}                  ; #698: dsound_pool_alloc_range -> dw_pool_hook (the DSOUND pool canary check)
    PATCH_D32 0x19B604, 0, dw_pool_hook - (0x19B603 + 5)
    PATCH     0x19A696, {0x55, 0x8B, 0xEC, 0x53, 0xFF, 0x75, 0x10}, {0xE9, 0, 0, 0, 0, 0x90, 0x90}   ; #698: dsound_contig_alloc_zero -> dw_zalloc_hook (lists the zero-filled allocations)
    PATCH_D32 0x19A697, 0, dw_zalloc_hook - (0x19A696 + 5)
%endif
    ; governor collision BSP vector recursion node test -> SSE (cbsp_node; cbsp_sse 0 = stock path)
    PATCH     0x088B91, {0x8B, 0x4D, 0x04, 0x8D, 0x04, 0x52}, {0xE9, 0, 0, 0, 0, 0x90}
    PATCH_D32 0x088B92, 0, cbsp_node - (0x088B91 + 5)
    PATCH     0x087EAD, {0xD9, 0x46, 0x10, 0x8B, 0x06}, {0xE9, 0, 0, 0, 0}          ; governor sphere descent (cbsp_sph)
    PATCH_D32 0x087EAE, 0, cbsp_sph - (0x087EAD + 5)
    PATCH_D32 0x08A153, 0x10E8B0 - (0x08A152 + 5), ptl_new_wrap - (0x08A152 + 5)   ; governor particle_new (effects)
    PATCH_D32 0x112BE2, 0x10E8B0 - (0x112BE1 + 5), ptl_new_wrap - (0x112BE1 + 5)   ; governor particle_new (2nd site)
    PATCH     0x184420, {0x0F, 0x18, 0x46, 0x40, 0x0F}, {0xE9, 0, 0, 0, 0}          ; governor index copy loop -> pf_loop (deeper prefetch)
    PATCH_D32 0x184421, 0, pf_loop - (0x184420 + 5)
    ; governor D3D GET-outside-the-ring readers -> pbj_getfix (the GPU inside a recorded copy = its use's ring position)
    PATCH     0x18804A, {0x8B, 0x89, 0x04, 0x04, 0x00, 0x00, 0x8B, 0x81, 0x4C, 0x32, 0x00, 0x00, 0x83, 0xE0, 0xFE, 0x0D, 0x00, 0x00, 0x00, 0x80}, {0xE8, 0x00, 0x00, 0x00, 0x00, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90}
    PATCH_D32 0x18804B, 0, pbj_getfix - (0x18804A + 5)
    PATCH     0x18807B, {0x8B, 0x81, 0x04, 0x04, 0x00, 0x00, 0x8B, 0x80, 0x4C, 0x32, 0x00, 0x00, 0x83, 0xE0, 0xFE, 0x0D, 0x00, 0x00, 0x00, 0x80}, {0xE8, 0x00, 0x00, 0x00, 0x00, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90}
    PATCH_D32 0x18807C, 0, pbj_getfix - (0x18807B + 5)
    PATCH     0x18847F, {0x8B, 0x86, 0x04, 0x04, 0x00, 0x00, 0x8B, 0x80, 0x4C, 0x32, 0x00, 0x00, 0x83, 0xE0, 0xFE, 0x0D, 0x00, 0x00, 0x00, 0x80}, {0xE8, 0x00, 0x00, 0x00, 0x00, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90}
    PATCH_D32 0x188480, 0, pbj_getfix - (0x18847F + 5)
    PATCH     0x188539, {0x8B, 0x86, 0x04, 0x04, 0x00, 0x00, 0x8B, 0x80, 0x4C, 0x32, 0x00, 0x00, 0x83, 0xE0, 0xFE, 0x0D, 0x00, 0x00, 0x00, 0x80}, {0xE8, 0x00, 0x00, 0x00, 0x00, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90}
    PATCH_D32 0x18853A, 0, pbj_getfix - (0x188539 + 5)
    PATCH_D32 0x108FFD, 0x10E7A0 - (0x108FFC + 5), ptl_upd_wrap - (0x108FFC + 5)   ; governor particle update meter
%ifndef TICKSTUDY
    PATCH_D32 0x14E1D8, 0x156770 - (0x14E1D7 + 5), aip_wrap - (0x14E1D7 + 5)   ; governor AI perception detail (study builds: via the ai_perception thunk)
%endif
%ifndef TELEM                                 ; (telem builds: the draw counter's JMP at the same entry chains to div_hook)
    PATCH 0x1842D0, {0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x08}, {0xE9, 0, 0, 0, 0, 0x90}   ; governor push-buffer index cache
    PATCH_D32 0x08FC08, 0x8DDF0 - (0x8FC07 + 5), nmx_wrap - (0x8FC07 + 5)   ; governor node-matrix skip (telem: via nm_wrap)
    PATCH_D32 0x08FC47, 0x8D760 - (0x8FC46 + 5), att_wrap - (0x8FC46 + 5)   ; governor tick-detail attachments (telem: via nm_rwrap)
%endif
    PATCH_D32 0x090295, 0x8FB70 - (0x90294 + 5), obi_wrap - (0x90294 + 5)   ; governor inert objects (exact)
%ifndef TELEM
    PATCH_D32 0x1842D1, 0, div_hook - (0x1842D0 + 5)
%endif
    PATCH_D32 0x05B3AD, 0x0A26B0 - (0x05B3AC + 5), rm_lod_wrap - (0x05B3AC + 5)   ; governor object detail (LOD bias)
    PATCH_D32 0x05B421, 0x0A26B0 - (0x05B420 + 5), rm_lod_wrap - (0x05B420 + 5)
    PATCH_D32 0x181171, 0x00192390, ld_vbl - (0x181170 + 5)
    PATCH     0x012EBB, {0x6A, 0x00, 0xFF, 0x74, 0x24, 0x08}, {0xE9, 0, 0, 0, 0, 0x90}
    PATCH_D32 0x012EBC, 0, ld_slp - (0x012EBB + 5)
    PATCH_D32 0x1873A9, 0x187330 - (0x1873A8 + 5), at_flush - (0x1873A8 + 5)     ; A2 alpha test
    PATCH_D32 0x1846D3, 0x187330 - (0x1846D2 + 5), at_flush - (0x1846D2 + 5)
    PATCH_D32 0x184E3C, 0x187330 - (0x184E3B + 5), at_restore - (0x184E3B + 5)
    ; OWNER shadows (src/features/shadows.c through the L0 thunks src/stock/thunks_shadows.asm; dropped the asm
    ; shadow module): receiver walk, blur skip, texture select, receiver draw (CHAIN: shadows -> culler o3_sub -> 0x7A3D0)
    PATCH_D32 0x05B152, 0x054430 - (0x05B151 + 5), shd_t_walk - (0x05B151 + 5)     ; owner shadows
    PATCH_D32 0x06AB71, 0x06A630 - (0x06AB70 + 5), shd_t_blur - (0x06AB70 + 5)     ; owner shadows
    PATCH 0x06AB78, {0xB9}, {0xE8}                                                  ; owner shadows: MOV ECX,3 ->
    PATCH_D32 0x06AB79, 3, shd_t_texsel - (0x06AB78 + 5)                            ; owner shadows: CALL shd_t_texsel
    PATCH_D32 0x06B04C, 0x07A3D0 - (0x06B04B + 5), shd_t_rdraw - (0x06B04B + 5)     ; owner shadows, next culler (o3_sub)
    ; OWNER shadows, round batch (src/shd_batch.c; knob shb_on 0 = one compare each, then the stock call): the walk call,
    ; the caster's RT 2 bind, the blur's RT 3 bind, the caster draw (shd_pre's tail -> shb_t_setup is the chain culler -> shadows)
    PATCH_D32 0x05D513, 0x05B710 - (0x05D512 + 5), shb_t_walk - (0x05D512 + 5)     ; owner shadows
    PATCH_D32 0x06AAD3, 0x07E8A0 - (0x06AAD2 + 5), shb_t_cbind - (0x06AAD2 + 5)    ; owner shadows
    PATCH_D32 0x06A887, 0x07E8A0 - (0x06A886 + 5), shb_t_bbind - (0x06A886 + 5)    ; owner shadows
    PATCH_D32 0x05B60D, 0x05B190 - (0x05B60C + 5), shb_t_cdraw - (0x05B60C + 5)    ; owner shadows
    PATCH_D32 0x05B72D, 0x05B4A0 - (0x05B72C + 5), shb_t_obj - (0x05B72C + 5)      ; owner shadows (round members only)
    PATCH_D32 0x0663E6, 0x07A2F0 - (0x0663E5 + 5), o2_sub - (0x0663E5 + 5)    ; env passes:
    PATCH_D32 0x0769BB, 0x07A2F0 - (0x0769BA + 5), o2_sub - (0x0769BA + 5)    ; compact index lists
    PATCH_D32 0x075770, 0x07A2F0 - (0x07576F + 5), o2_sub - (0x07576F + 5)
    PATCH_D32 0x0761EE, 0x07A2F0 - (0x0761ED + 5), o2_sub - (0x0761ED + 5)
    PATCH_D32 0x05A98F, 0x06A910 - (0x05A98E + 5), shd_pre - (0x05A98E + 5)   ; shadow caster cull
    PATCH_D32 0x05A825, 0x052D50 - (0x05A824 + 5), obj_grp - (0x05A824 + 5)   ; objects
    PATCH_D32 0x05E32F, 0x066510 - (0x05E32E + 5), fx_wrap - (0x05E32E + 5)   ; transparents (measure)
    PATCH_D32 0x0A2964, 0x0A2380 - (0x0A2963 + 5), mdl_ctx - (0x0A2963 + 5)   ; per-part
    PATCH_D32 0x0A250A, 0x06EFC0 - (0x0A2509 + 5), fx_sub - (0x0A2509 + 5)    ; transparent parts
    PATCH_D32 0x07C1BF, 0x184230 - (0x07C1BE + 5), dec_wrap - (0x07C1BE + 5)  ; decals
    ; DROPPED: PATCH_D32 0x05B786 -> fp_wrap (first-person occluder: ~1.5 ms for 0-7 tris hidden; code kept)
    PATCH_D32 0x05A35C, 0x059550 - (0x05A35B + 5), ptl_s0 - (0x05A35B + 5)   ; particle sprite cull (per site)
    ; the 7 other 0x59550 sites (ptl_s1..7, /66 measure-only sprite test) call it stock again
    PATCH_D32 0x0A25F0, 0x070110 - (0x0A25EF + 5), part_wrap - (0x0A25EF + 5) ; culling
    PATCH_D32 0x0D8DFB, 0x0A26B0 - (0x0D8DFA + 5), fp_wpn - (0x0D8DFA + 5)    ; SEAM first-person weapon model call
    PATCH_D32 0x0D8E6D, 0x0A26B0 - (0x0D8E6C + 5), fp_arm - (0x0D8E6C + 5)    ; SEAM first-person arms model call
    PATCH_D32 0x05B776, 0x05A7B0 - (0x05B775 + 5), obj_sortw - (0x05B775 + 5) ; front to back
    PATCH_D32 0x078655, 0x07A2F0 - (0x078654 + 5), o2_bsp1 - (0x078654 + 5)  ; BSP1 (range check)
    PATCH_D32 0x05B6F7, 0x05B190 - (0x05B6F6 + 5), obj_wrap - (0x05B6F6 + 5)  ; object draw: occlusion cull
    PATCH_D32 0x0BD984, 0x0BB060 - (0x0BD983 + 5), lim_wrap - (0x0BD983 + 5)  ; frame limiter
    PATCH_D32 0x0FAB12, 0x109760 - (0x0FAB11 + 5), ip_tick_wrap - (0x0FAB11 + 5)  ; INTERPOLATION: snapshot before each tick
    ; FRAME-TIME ATTRIBUTION (src/pf.c): coarse buckets in every flavour (TICK = ip_tick_wrap's tail, SEAM = gm_post's call)
    PATCH_D32 0x109794, 0x14A162 - (0x109793 + 5), OCC_fa_s_ai - (0x109793 + 5)     ; AI: ai_update
    PATCH_D32 0x1097EA, 0x900E0 - (0x1097E9 + 5), OCC_fa_s_obj - (0x1097E9 + 5)     ; OBJ: objects_update
    PATCH_D32 0x0FAB5E, 0x108FD0 - (0x0FAB5D + 5), OCC_fa_s_fxf - (0x0FAB5D + 5)    ; FXF: per-frame effects / particles
%ifdef TELEM
    ; (ea_skin, src/dev/ea_skin.c): 0x70110's base-pass blend enable / alpha test pushes (CALL 0x1820A0) go through ea_blh / ea_ath
    PATCH_D32 0x07039B, 0x1820A0 - (0x07039A + 5), ea_blh - (0x07039A + 5)
    PATCH_D32 0x07040B, 0x1820A0 - (0x07040A + 5), ea_ath - (0x07040A + 5)
    ; Fine buckets (telem / study / ptagent)
    PATCH_D32 0x10976C, 0x1AD88 - (0x10976B + 5), OCC_fa_s_c87 - (0x10976B + 5)
    PATCH_D32 0x109774, 0x108A10 - (0x109773 + 5), OCC_fa_s_ofl - (0x109773 + 5)
    PATCH_D32 0x109779, 0x108810 - (0x109778 + 5), OCC_fa_s_tmr - (0x109778 + 5)
    PATCH_D32 0x109799, 0xF73F0 - (0x109798 + 5), OCC_fa_s_plyb - (0x109798 + 5)
    PATCH_D32 0x1097C0, 0x1138B0 - (0x1097BF + 5), OCC_fa_s_fxt - (0x1097BF + 5)
    PATCH_D32 0x1097CB, 0xF7C40 - (0x1097CA + 5), OCC_fa_s_pctl - (0x1097CA + 5)
    PATCH_D32 0x1097D0, 0xD8BC0 - (0x1097CF + 5), OCC_fa_s_fp - (0x1097CF + 5)
    PATCH_D32 0x1097DB, 0x107CB0 - (0x1097DA + 5), OCC_fa_s_eng - (0x1097DA + 5)
    PATCH_D32 0x1097E0, 0xE7140 - (0x1097DF + 5), OCC_fa_s_hs - (0x1097DF + 5)
    PATCH_D32 0x1097E5, 0x119460 - (0x1097E4 + 5), OCC_fa_s_olst - (0x1097E4 + 5)
    PATCH_D32 0x1097EF, 0xF5BF0 - (0x1097EE + 5), OCC_fa_s_plya - (0x1097EE + 5)
    PATCH_D32 0x1097F4, 0xE2A00 - (0x1097F3 + 5), OCC_fa_s_hud - (0x1097F3 + 5)
%ifndef TICKSTUDY                             ; (study: ob_typeupd owns the type-update site)
    PATCH_D32 0x08FBE7, 0x90950 - (0x08FBE6 + 5), OCC_fa_s_otyp - (0x08FBE6 + 5)
%endif
    PATCH_D32 0x0BCB44, 0x28320 - (0x0BCB43 + 5), OCC_fa_s_snd - (0x0BCB43 + 5)    ; sound update: gameplay (render_frame_windows; 153 F3)
    PATCH_D32 0x0BC8E6, 0x28320 - (0x0BC8E5 + 5), OCC_fa_s_snd - (0x0BC8E5 + 5)    ; sound update: no game time (q_render_frame_nogame)
    PATCH_D32 0x0FAAE0, 0x9D980 - (0x0FAADF + 5), OCC_fa_s_netg - (0x0FAADF + 5)   ; network game update (before the ticks)
    PATCH_D32 0x0BD868, 0x9EAE0 - (0x0BD867 + 5), OCC_fa_s_netf - (0x0BD867 + 5)   ; per-frame network
    PATCH_D32 0x0BD910, 0x120160 - (0x0BD90F + 5), OCC_fa_s_dir - (0x0BD90F + 5)   ; director
    PATCH_D32 0x0BD92E, 0x11DD30 - (0x0BD92D + 5), OCC_fa_s_obsv - (0x0BD92D + 5)  ; observer cameras
%endif
    PATCH_D32 0x0BD978, 0x0BCB30 - (0x0BD977 + 5), ip_render_wrap - (0x0BD977 + 5) ; INTERPOLATION: blend around render
    PATCH     0x0BB4E0, {0xA1}, {0xE9}                                        ; vblank callback -> vbl_hook
    PATCH_D32 0x0BB4E1, 0x1F8C80, vbl_hook - (0x0BB4E0 + 5)
    PATCH_D32 0x0BCA57, 0x0BB060 - (0x0BCA56 + 5), lim_wrap - (0x0BCA56 + 5)  ; frame limiter
    PATCH_D32 0x109294, 0x0BB060 - (0x109293 + 5), lim_wrap - (0x109293 + 5)  ; frame limiter
    PATCH_D32 0x1093C8, 0x0BB060 - (0x1093C7 + 5), lim_wrap - (0x1093C7 + 5)  ; frame limiter
    PATCH_D32 0x0663FB, 0x07A3D0 - (0x0663FA + 5), rd_any - (0x0663FA + 5)  ; light receivers
    PATCH_D32 0x07A995, 0x07A3D0 - (0x07A994 + 5), rd_any - (0x07A994 + 5)  ; light receivers
    PATCH_D32 0x0624EE, 0x07A3D0 - (0x0624ED + 5), rd_any - (0x0624ED + 5)  ; light receivers
    PATCH_D32 0x062298, 0x07A3D0 - (0x062297 + 5), rd_any - (0x062297 + 5)  ; light receivers
    PATCH_D32 0x076773, 0x07A3D0 - (0x076772 + 5), rd_any - (0x076772 + 5)  ; light receivers
    PATCH_D32 0x076F44, 0x07A3D0 - (0x076F43 + 5), rd_any - (0x076F43 + 5)  ; light receivers
    PATCH_D32 0x077915, 0x07A3D0 - (0x077914 + 5), rd_any - (0x077914 + 5)  ; light receivers
    PATCH_D32 0x077A5D, 0x07A3D0 - (0x077A5C + 5), rd_any - (0x077A5C + 5)  ; light receivers
    PATCH_D32 0x0737F3, 0x07A3D0 - (0x0737F2 + 5), rd_any - (0x0737F2 + 5)  ; light receivers
    PATCH_D32 0x073A79, 0x07A3D0 - (0x073A78 + 5), rd_any - (0x073A78 + 5)  ; light receivers
    PATCH     0x07E9AB, {0xB8}, {0xE8}
    PATCH_D32 0x07E9AC, 0x000000F3, clr_hook - (0x07E9AB + 5)
    PATCH     0x06C460, {0x8B}, {0xE9}            ; screen effect entry -> scope_wrap (markers 8/9)
    PATCH_D32 0x06C461, 0x83042444, scope_wrap - (0x06C460 + 5)
    PATCH     0x181950, {0x51}, {0xE9}
    PATCH_D32 0x181951, 0x245C8B53, settex_hook - (0x181950 + 5)
    PATCH     0x181955, {0x0C}, {0x90}
    PATCH_D32 0x063E81, 0x83082444, flare_ana_hook - (0x063E80 + 5)
    PATCH     0x063E85, {0xEC, 0x18}, {0x90, 0x90}
    PATCH_D32 0x071F62, 0x001F0CB8, g_sun_hx      ; sun box half-width (x)
    PATCH_D32 0x071F95, 0x001F0CB8, g_sun_hx
    PATCH     0x072448, {0xD9, 0x5C, 0x24, 0x18}, {0x90, 0x90, 0x90, 0x90}
    PATCH_D32 0x07244D, 0x1846C0 - (0x07244C + 5), sun_ray_stub - (0x07244C + 5)
    PATCH     0x07248F, {0xD8, 0x64, 0x24, 0x18}, {0xD8, 0x64, 0x24, 0x20}
    PATCH     0x0724AE, {0xD9, 0x44, 0x24, 0x14}, {0xD9, 0x44, 0x24, 0x1C}
    PATCH_D32 0x06BC92, 0x183F90 - (0x06BC91 + 5), zoom_vsc_hook - (0x06BC91 + 5)
    PATCH_D32 0x07E40C, 0x183F90 - (0x07E40B + 5), vsm_hook - (0x07E40B + 5)   ; hw 0..7 mirror
    PATCH_D32 0x07E5CA, 0x183F90 - (0x07E5C9 + 5), nup_hook - (0x07E5C9 + 5)   ; node-row upload stamp (sem_record capture)
    PATCH_D32 0x07B743, 0x183F90 - (0x07B742 + 5), OCC_c36_hook - (0x07B742 + 5)   ; 0x7B4E0's c-36 upload copied (hw 60.. mirror, semk_rest)
    PATCH_D32 0x07E98D + 1, D3D_SetViewport - (0x07E98D + 5), vp_halo_hook - (0x07E98D + 5)   ; ANA UI viewport map
    PATCH_D32 0x18544C + 1, 0x184D80 - (0x18544C + 5), aa1x_setup_hook - (0x18544C + 5)   ; governor Present_aa source -> 1x composite
    PATCH_D32 0x18546E + 1, D3D_AA_QUAD - (0x18546E + 5), aa_copy_hook - (0x18546E + 5)
    PATCH_D32 0x18550A + 1, D3D_AA_QUAD - (0x18550A + 5), aa_copy_hook - (0x18550A + 5)
    PATCH_D32 0x185525 + 1, D3D_AA_QUAD - (0x185525 + 5), aa_copy_hook - (0x185525 + 5)
    ; frame buffer pool: InitFB 'call [MmAllocateContiguousMemoryEx]' x3 -> call fb_pool_alloc; nop
    PATCH     0x188B45, {0xFF}, {0xE8}
    PATCH_D32 0x188B46, 0x1D672815, fb_pool_alloc - (0x188B45 + 5)
    PATCH     0x188B4A, {0x00}, {0x90}
    PATCH     0x188C37, {0xFF}, {0xE8}
    PATCH_D32 0x188C38, 0x1D672815, fb_pool_alloc - (0x188C37 + 5)
    PATCH     0x188C3C, {0x00}, {0x90}
    PATCH     0x188D0F, {0xFF}, {0xE8}
    PATCH_D32 0x188D10, 0x1D672815, fb_pool_alloc - (0x188D0F + 5)
    PATCH     0x188D14, {0x00}, {0x90}
    ; FreeFB 'mov ebx,[MmFreeContiguousMemory]' -> mov ebx, fb_pool_free; nop
    PATCH     0x188970, {0x8B}, {0xBB}
    PATCH_D32 0x188971, 0x1D66DC1D, fb_pool_free
    PATCH     0x188975, {0x00}, {0x90}
    PATCH     0x07E790, {0x51}, {0xE9}            ; rasterizer_set_texture_target -> screen_tex_hook (MSAA resolve)
    PATCH_D32 0x07E791, 0xC9BF0F56, screen_tex_hook - (0x07E790 + 5)
    PATCH_D32 0x0604DB, 0x063460 - (0x0604DA + 5), vis_result_hook - (0x0604DA + 5)   ; flare visibility / AA samples
    PATCH_D32 0x0BD747, 0x0E3750 - (0x0BD746 + 5), input_update_hook - (0x0BD746 + 5)   ; captive key capture
    PATCH_D32 HUD_DRAW_CALL + 1, HUD_DRAW - (HUD_DRAW_CALL + 5), hud_draw_hook - (HUD_DRAW_CALL + 5)   ; anamorphic HUD
    PATCH_D32 CREATEDEVICE_CALL + 1, D3D_CREATEDEVICE - (CREATEDEVICE_CALL + 5), createdevice_hook - (CREATEDEVICE_CALL + 5)
    ; --- SP ON MP MAPS (from JMP patch, for testing MP resolution) ---------
    ; 2 defaults 'min players' byte 2 -> 1, 3 compares 'cmp ...,2' -> 1
    PATCH 0x09C4C7, {0x02}, {0x01}
    PATCH 0x09E27B, {0x02}, {0x01}
    PATCH 0x0C74E4, {0x02}, {0x01}
    PATCH 0x0C7557, {0x02}, {0x01}
    PATCH 0x0C8ED6, {0x02}, {0x01}

%ifdef TELEM
    ; TELEMETRY (debug builds). Halo's XNet (2001, system-link only) has no plain-UDP path:
    ; udp_input drops plain datagrams, sendto refuses broadcast without SO_BROADCAST (setsockopt is not
    ; linked), and ip_output either drops a non-secure packet or (-9's 0x1B2BCA patch) wraps it in
    ; the secure system-link broadcast (0.0.0.1:3074 -> 255.255.255.255:3074, encrypted) - why the PC never
    ; heard the console. the console's own datagrams (UDP source port 7720) bypass ip_output in
    ; tl_ipout (62_telem.asm) as a plain unicast frame to the PC; everything else stays stock.
    PATCH 0x1B2592, {0xF6, 0xC1, 0x02, 0x75, 0x32}, {0xE9, 0, 0, 0, 0}   ; udp_input -> tl_udpin (port 7720: deliver + learn the PC's MAC/IP)
    PATCH_D32 0x1B2593, 0, tl_udpin - (0x1B2592 + 5)
    PATCH 0x1B2BAD, {0x56, 0x57, 0x8B, 0x7C, 0x24, 0x0C}, {0xE9, 0, 0, 0, 0, 0x90}   ; ip_output entry -> tl_ipout
    PATCH_D32 0x1B2BAE, 0, tl_ipout - (0x1B2BAD + 5)
    PATCH 0x1B134C, {0x75, 0x07}, {0xEB, 0x07}   ; sendto: broadcast destination allowed (no WSAEACCES)
    PATCH 0x1842D0, {0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x08}, {0xE9, 0, 0, 0, 0, 0x90}   ; governor draw-call counter
    PATCH_D32 0x1842D1, 0, tl_dc_dip - (0x1842D0 + 5)
    PATCH_D32 0x08FC08, 0x8DDF0 - (0x8FC07 + 5), nm_wrap - (0x8FC07 + 5)    ; governor tick study: node matrices
    PATCH_D32 0x08FC47, 0x8D760 - (0x8FC46 + 5), nm_rwrap - (0x8FC46 + 5)   ; governor tick study: map reconnect
    PATCH_D32 0x0BCCCA, 0x05DBC0 - (0x0BCCC9 + 5), t0d_rw - (0x0BCCC9 + 5)  ; governor T0d: candidate (b) point
%ifdef FLIGHTREC
    ; (trap, 62_telem.asm t163_*; telem / study only): the camera-cluster snapshot / compare sites and the six
    ; stock writers of [0x2FEDC4] / [0x39BE58] (each store moves into its stub; inert unless t163_on)
    PATCH_D32 0x05D9A9, 0x0531B0 - (0x05D9A8 + 5), t163_ccu - (0x05D9A8 + 5)   ; render_player_window: CALL render_camera_cluster_update
    PATCH_D32 0x05D4AC, 0x0539C0 - (0x05D4AB + 5), t163_vis - (0x05D4AB + 5)   ; render_window: CALL render_visibility_build
    PATCH 0x0531E1, {0xC7, 0x05, 0xC4, 0xED, 0x2F, 0x00, 0xFF, 0xFF, 0xFF, 0xFF}, {0xE8, 0, 0, 0, 0, 0x90, 0x90, 0x90, 0x90, 0x90}
    PATCH_D32 0x0531E2, 0, t163_w1 - (0x0531E1 + 5)
    PATCH 0x053210, {0xA3, 0xC4, 0xED, 0x2F, 0x00}, {0xE8, 0, 0, 0, 0}
    PATCH_D32 0x053211, 0, t163_w2 - (0x053210 + 5)
    PATCH 0x05DB5F, {0xA3, 0xC4, 0xED, 0x2F, 0x00}, {0xE8, 0, 0, 0, 0}
    PATCH_D32 0x05DB60, 0, t163_w3 - (0x05DB5F + 5)
    PATCH 0x05DB7F, {0x89, 0x15, 0xC4, 0xED, 0x2F, 0x00}, {0xE8, 0, 0, 0, 0, 0x90}
    PATCH_D32 0x05DB80, 0, t163_w4 - (0x05DB7F + 5)
    PATCH 0x058D87, {0xA3, 0x58, 0xBE, 0x39, 0x00}, {0xE8, 0, 0, 0, 0}
    PATCH_D32 0x058D88, 0, t163_w5 - (0x058D87 + 5)
    PATCH 0x058492, {0x89, 0x1D, 0x58, 0xBE, 0x39, 0x00}, {0xE8, 0, 0, 0, 0, 0x90}
    PATCH_D32 0x058493, 0, t163_w6 - (0x058492 + 5)
%endif
%ifdef TICKSTUDY
    ; governor tick study thunks (63_tick_study.asm; build.py --telem --study)
    PATCH_D32 0x14E3A6, 0x14E1A0 - (0x14E3A5 + 5), ai_actor - (0x14E3A5 + 5)
    PATCH_D32 0x14E1BC, 0x14D340 - (0x14E1BB + 5), ai_14d340 - (0x14E1BB + 5)
    PATCH_D32 0x14E1CC, 0x14A500 - (0x14E1CB + 5), ai_14a500 - (0x14E1CB + 5)
    PATCH_D32 0x14E1D2, 0x14C260 - (0x14E1D1 + 5), ai_14c260 - (0x14E1D1 + 5)
    PATCH_D32 0x14E1D8, 0x156770 - (0x14E1D7 + 5), ai_perception - (0x14E1D7 + 5)
    PATCH_D32 0x14E1DE, 0x152A00 - (0x14E1DD + 5), ai_152a00 - (0x14E1DD + 5)
    PATCH_D32 0x14E1E4, 0x1560E0 - (0x14E1E3 + 5), ai_1560e0 - (0x14E1E3 + 5)
    PATCH_D32 0x14E21C, 0x14B230 - (0x14E21B + 5), ai_14b230 - (0x14E21B + 5)
    PATCH_D32 0x14E26E, 0x14A460 - (0x14E26D + 5), ai_14a460 - (0x14E26D + 5)
    PATCH_D32 0x14E275, 0x164090 - (0x14E274 + 5), ai_164090 - (0x14E274 + 5)
    PATCH_D32 0x14E27C, 0x143240 - (0x14E27B + 5), ai_143240 - (0x14E27B + 5)
    PATCH_D32 0x14E282, 0x16EAE0 - (0x14E281 + 5), ai_16eae0 - (0x14E281 + 5)
    PATCH_D32 0x14E289, 0x15ABC0 - (0x14E288 + 5), ai_15abc0 - (0x14E288 + 5)
    PATCH_D32 0x14E290, 0x15C820 - (0x14E28F + 5), ai_15c820 - (0x14E28F + 5)
    PATCH_D32 0x14E296, 0x15AF50 - (0x14E295 + 5), ai_15af50 - (0x14E295 + 5)
    PATCH_D32 0x14E29C, 0x15CE90 - (0x14E29B + 5), ai_15ce90 - (0x14E29B + 5)
    PATCH_D32 0x14E2A2, 0x162A90 - (0x14E2A1 + 5), ai_162a90 - (0x14E2A1 + 5)
    PATCH_D32 0x08FBE7, 0x90950 - (0x8FBE6 + 5), ob_typeupd - (0x8FBE6 + 5)
    PATCH_D32 0x08FBF2, 0x96430 - (0x8FBF1 + 5), ob_96430 - (0x8FBF1 + 5)
    PATCH_D32 0x08FBF9, 0x90900 - (0x8FBF8 + 5), ob_90900 - (0x8FBF8 + 5)
    PATCH_D32 0x08FC0F, 0x8BD50 - (0x8FC0E + 5), ob_8bd50 - (0x8FC0E + 5)
    PATCH_D32 0x08FC16, 0x8C0F0 - (0x8FC15 + 5), ob_8c0f0 - (0x8FC15 + 5)
    PATCH_D32 0x08FC77, 0x8C570 - (0x8FC76 + 5), ob_8c570 - (0x8FC76 + 5)
%endif
    PATCH 0x184230, {0x53, 0x8B, 0x1D, 0x90, 0x23, 0x19, 0x00}, {0xE9, 0, 0, 0, 0, 0x90, 0x90}
    PATCH_D32 0x184231, 0, tl_dc_dv - (0x184230 + 5)
    PATCH 0x07E8A0, {0x83, 0xEC, 0x34, 0x0F, 0xBF, 0xCF}, {0xE9, 0, 0, 0, 0, 0x90}   ; rasterizer_set_render_target -> rt74_rt
    PATCH_D32 0x07E8A1, 0, rt74_rt - (0x07E8A0 + 5)
    PATCH 0x1812C0, {0x83, 0xEC, 0x20, 0x53, 0x55}, {0xE9, 0, 0, 0, 0}   ; D3DDevice_SetRenderTarget -> rt74_srt
    PATCH_D32 0x1812C1, 0, rt74_srt - (0x1812C0 + 5)
    PATCH 0x18A630, {0x83, 0xEC, 0x08, 0x53, 0x55}, {0xE9, 0, 0, 0, 0}   ; D3D's PGRAPH error path -> gown_dpc_stub
    PATCH_D32 0x18A631, 0, gown_dpc_stub - (0x18A630 + 5)
    PATCH_D32 0x0E3992, 0x1D138D - (0x0E3991 + 5), tl_xin - (0x0E3991 + 5)   ; input_update's XInputGetState -> record / playback
    PATCH_D32 0x0E376F, 0x1D129F - (0x0E376E + 5), tl_xgdc - (0x0E376E + 5)  ; virtual controller 1 (XGetDeviceChanges)
    PATCH_D32 0x0E37C2, 0x1D130C - (0x0E37C1 + 5), tl_xopen - (0x0E37C1 + 5) ; XInputOpen
    PATCH_D32 0x0E37A5, 0x1D1381 - (0x0E37A4 + 5), tl_xclose - (0x0E37A4 + 5); XInputClose (device changes)
    PATCH_D32 0x0E3648, 0x1D1381 - (0x0E3647 + 5), tl_xclose - (0x0E3647 + 5); XInputClose (all pads)
    PATCH_D32 0x0E36F8, 0x1D13FE - (0x0E36F7 + 5), tl_xset - (0x0E36F7 + 5)  ; XInputSetState (rumble off / fake pad)
    PATCH_D32 0x0E370C, 0x1D13FE - (0x0E370B + 5), tl_xset - (0x0E370B + 5)
%endif
%ifdef PLAYTEST
    ; main-loop events for the playtest event log (64_playtest.asm)
    PATCH_D32 0x0BD5B9, 0x031250 - (0x0BD5B8 + 5), pt_ckpt_hook - (0x0BD5B8 + 5)      ; checkpoint save
    PATCH_D32 0x0BD537, 0x031AA0 - (0x0BD536 + 5), pt_revert_hook - (0x0BD536 + 5)    ; revert (death timer)
    PATCH_D32 0x0BD5F5, 0x031AA0 - (0x0BD5F4 + 5), pt_revert_hook - (0x0BD5F4 + 5)    ; revert (0x2E369E)
    PATCH_D32 0x0BD61C, 0x031AA0 - (0x0BD61B + 5), pt_revert_hook - (0x0BD61B + 5)    ; revert (0x2E369F)
    PATCH_D32 0x0BD6A0, 0x031160 - (0x0BD69F + 5), pt_coresave_hook - (0x0BD69F + 5)  ; core_save
    PATCH_D32 0x0BD6BA, 0x031A10 - (0x0BD6B9 + 5), dw_rs_load_hook - (0x0BD6B9 + 5)   ; core_load -> #716 S17 D: the full-path name, then pt_coreload_hook (the load is counted as before), then the resume's pause
    PATCH_D32 0x0BD468, 0x0BD120 - (0x0BD467 + 5), dw_rs_boot_hook - (0x0BD467 + 5)   ; #716 S17 D: q_main_loop's prologue (CALL 0xBD120 q_map_load_init) -> the resume boot decision
    PATCH_D32 0x0310EE, 0x001F7118, dw_rs_fmt                                         ; #716: core_load_file's header half formats "%s" (was "d:\core\%s"): every name now carries its directory (dw_rs_name)
    PATCH_D32 0x03107D, 0x001F7124, dw_rs_fmt                                         ; (the body half)
%ifndef TELEM
    PATCH_D32 0x0E3992, 0x1D138D - (0x0E3991 + 5), dw_xin - (0x0E3991 + 5)            ; #682: input_update's XInputGetState -> the input log (TELEM builds log through tl_xin / telem_input)
%endif
%elifdef TELEM
    PATCH_D32 0x0BD6A0, 0x031160 - (0x0BD69F + 5), dw_cs_hook - (0x0BD69F + 5)        ; core_save -> the rolling snapshot's RAM copy (#681)
    PATCH_D32 0x0BD6BA, 0x031A10 - (0x0BD6B9 + 5), hg_coreload_hook - (0x0BD6B9 + 5)  ; core_load -> boot guard healthy mark
%endif
%ifdef HANGG
    PATCH 0x0FAAA6, {0x85, 0xED, 0x0F, 0x8E, 0xA1, 0x00, 0x00, 0x00}, {0xE9, 0, 0, 0, 0, 0x90, 0x90, 0x90}   ; #682: game_time_update's tick count -> the input log's tick schedule
    PATCH_D32 0x0FAAA7, 0, dw_tk_hook - (0x0FAAA6 + 5)
    PATCH_D32 0x0BD802, 0x0BB5D0 - (0x0BD801 + 5), dw_thr_hook - (0x0BD801 + 5)   ; #682: the frame throttle -> the input log's frame dt (record / replay)
%endif
    dd  0                               ; end of table



; ############################################################################
