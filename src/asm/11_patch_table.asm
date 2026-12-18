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
    PATCH     0x063E80, {0xD9}, {0xE9}            ; ANA flare aspect
    ; texture filter override: deferred TSS flush call + SetTexture entry
    ; GPU timing markers in render_window (PERF STATS)
    ; fine GPU phases (PERF STATS detail lines)
    ; every Clear, including retail callers reached from caves, shares the colour/zeta clamp.
    PATCH     0x1830A0, {0x83, 0xEC, 0x38, 0x53, 0x55}, {0xE9, 0, 0, 0, 0}
    PATCH_D32 0x1830A1, 0, OCC_gown_clear - (0x1830A0 + 5)
    ; A3: main-target colour clear (rasterizer_set_render_target 'mov eax,0xF3')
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
    PATCH_D32 0x14E1D8, 0x156770 - (0x14E1D7 + 5), aip_wrap - (0x14E1D7 + 5)   ; governor AI perception detail
%ifndef TELEM                                 ; (dev builds: the draw counter's JMP at the same entry chains to div_hook)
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
    ; OWNER shadows (src/features/shadows.c through the L0 thunks src/stock/thunks_shadows.asm; dropped the asm
    ; shadow module): receiver walk, blur skip, texture select, receiver draw (CHAIN: shadows -> culler o3_sub -> 0x7A3D0)
    PATCH 0x06AB78, {0xB9}, {0xE8}                                                  ; owner shadows: MOV ECX,3 ->
    PATCH_D32 0x06AB79, 3, shd_t_texsel - (0x06AB78 + 5)                            ; owner shadows: CALL shd_t_texsel
    ; OWNER shadows, round batch (src/shd_batch.c; knob shb_on 0 = one compare each, then the stock call): the walk call,
    ; the caster's RT 2 bind, the blur's RT 3 bind, the caster draw (shd_pre's tail -> shb_t_setup is the chain culler -> shadows)
    ; DROPPED: PATCH_D32 0x05B786 -> fp_wrap (first-person occluder: ~1.5 ms for 0-7 tris hidden; code kept)
    ; the 7 other 0x59550 sites (ptl_s1..7, /66 measure-only sprite test) call it stock again
    ; FRAME-TIME ATTRIBUTION (src/pf.c): coarse buckets in every flavour (TICK = ip_tick_wrap's tail, SEAM = gm_post's call)
    PATCH_D32 0x109794, 0x14A162 - (0x109793 + 5), OCC_fa_s_ai - (0x109793 + 5)     ; AI: ai_update
    PATCH_D32 0x1097EA, 0x900E0 - (0x1097E9 + 5), OCC_fa_s_obj - (0x1097E9 + 5)     ; OBJ: objects_update
    PATCH_D32 0x0FAB5E, 0x108FD0 - (0x0FAB5D + 5), OCC_fa_s_fxf - (0x0FAB5D + 5)    ; FXF: per-frame effects / particles
%ifdef TELEM
    ; (ea_skin, src/dev/ea_skin.c; --det-ctr only, #796): 0x70110's base-pass blend enable / alpha test pushes (CALL 0x1820A0) go through ea_blh / ea_ath
    DETONLY PATCH_D32 0x07039B, 0x1820A0 - (0x07039A + 5), ea_blh - (0x07039A + 5)
    DETONLY PATCH_D32 0x07040B, 0x1820A0 - (0x07040A + 5), ea_ath - (0x07040A + 5)
    ; Fine buckets (dev)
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
    PATCH_D32 0x08FBE7, 0x90950 - (0x08FBE6 + 5), OCC_fa_s_otyp - (0x08FBE6 + 5)
    PATCH_D32 0x0BCB44, 0x28320 - (0x0BCB43 + 5), OCC_fa_s_snd - (0x0BCB43 + 5)    ; sound update: gameplay (render_frame_windows; 153 F3)
    PATCH_D32 0x0BC8E6, 0x28320 - (0x0BC8E5 + 5), OCC_fa_s_snd - (0x0BC8E5 + 5)    ; sound update: no game time (q_render_frame_nogame)
    PATCH_D32 0x0FAAE0, 0x9D980 - (0x0FAADF + 5), OCC_fa_s_netg - (0x0FAADF + 5)   ; network game update (before the ticks)
    PATCH_D32 0x0BD868, 0x9EAE0 - (0x0BD867 + 5), OCC_fa_s_netf - (0x0BD867 + 5)   ; per-frame network
    PATCH_D32 0x0BD910, 0x120160 - (0x0BD90F + 5), OCC_fa_s_dir - (0x0BD90F + 5)   ; director
    PATCH_D32 0x0BD92E, 0x11DD30 - (0x0BD92D + 5), OCC_fa_s_obsv - (0x0BD92D + 5)  ; observer cameras
%endif
    PATCH     0x0BB4E0, {0xA1}, {0xE9}                                        ; vblank callback -> vbl_hook
    PATCH_D32 0x0BB4E1, 0x1F8C80, vbl_hook - (0x0BB4E0 + 5)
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
    PATCH     0x07248F, {0xD8, 0x64, 0x24, 0x18}, {0xD8, 0x64, 0x24, 0x20}
    PATCH     0x0724AE, {0xD9, 0x44, 0x24, 0x14}, {0xD9, 0x44, 0x24, 0x1C}
    PATCH_D32 0x07B743, 0x183F90 - (0x07B742 + 5), OCC_c36_hook - (0x07B742 + 5)   ; 0x7B4E0's c-36 upload copied (hw 60.. mirror, semk_rest)
    PATCH_D32 0x07E98D + 1, D3D_SetViewport - (0x07E98D + 5), vp_halo_hook - (0x07E98D + 5)   ; ANA UI viewport map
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
    PATCH_D32 0x08FC08, 0x8DDF0 - (0x8FC07 + 5), nm_wrap - (0x8FC07 + 5)    ; governor tick meter: node matrices
    PATCH_D32 0x08FC47, 0x8D760 - (0x8FC46 + 5), nm_rwrap - (0x8FC46 + 5)   ; governor tick meter: map reconnect
    PATCH_D32 0x0BCCCA, 0x05DBC0 - (0x0BCCC9 + 5), t0d_rw - (0x0BCCC9 + 5)  ; governor T0d: candidate (b) point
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
    ; main-loop event for the bug snapshot (64_playtest.asm)
    PATCH_D32 0x0BD6A0, 0x031160 - (0x0BD69F + 5), pt_coresave_hook - (0x0BD69F + 5)  ; core_save
%endif
    ; .d3d section hooks (VA >= 0x170000; outside .text file mapping of image.tsv)
    PATCH_D32 0x187367, 0x1862B0 - (0x187366 + 5), tex_filter_hook - (0x187366 + 5)
    PATCH_D32 0x18014D, 0x0A26B0 - (0x18014C + 5), sky_draw_hook - (0x18014C + 5)
    PATCH_D32 0x1873A9, 0x187330 - (0x1873A8 + 5), at_flush - (0x1873A8 + 5)
    PATCH_D32 0x1846D3, 0x187330 - (0x1846D2 + 5), at_flush - (0x1846D2 + 5)
    PATCH_D32 0x184E3C, 0x187330 - (0x184E3B + 5), at_restore - (0x184E3B + 5)
    PATCH_D32 0x18544D, 0x184D80 - (0x18544C + 5), aa1x_setup_hook - (0x18544C + 5)
    dd  0                               ; end of table



; ############################################################################
