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
                      ; what stays is conditional (%ifdef/%ifndef), in [0x170000, 0x180E40), or a data-table slot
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
%ifndef TELEM                                 ; (dev builds: the draw counter's JMP at the same entry chains to div_hook)
    PATCH 0x1842D0, {0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x08}, {0xE9, 0, 0, 0, 0, 0x90}   ; governor push-buffer index cache
    PATCH_D32 0x08FC08, 0x8DDF0 - (0x8FC07 + 5), nmx_wrap - (0x8FC07 + 5)   ; governor node-matrix skip (telem: via nm_wrap)
    PATCH_D32 0x08FC47, 0x8D760 - (0x8FC46 + 5), att_wrap - (0x8FC46 + 5)   ; governor tick-detail attachments (telem: via nm_rwrap)
%endif
%ifndef TELEM
    PATCH_D32 0x1842D1, 0, div_hook - (0x1842D0 + 5)
%endif
    ; OWNER shadows (src/features/shadows.c through the L0 thunks src/stock/thunks_shadows.asm; dropped the asm
    ; shadow module): receiver walk, blur skip, texture select, receiver draw (CHAIN: shadows -> culler o3_sub -> 0x7A3D0)
    ; OWNER shadows, round batch (src/shd_batch.c; knob shb_on 0 = one compare each, then the stock call): the walk call,
    ; the caster's RT 2 bind, the blur's RT 3 bind, the caster draw (shd_pre's tail -> shb_t_setup is the chain culler -> shadows)
    ; DROPPED: PATCH_D32 0x05B786 -> fp_wrap (first-person occluder: ~1.5 ms for 0-7 tris hidden; code kept)
    ; the 7 other 0x59550 sites (ptl_s1..7, /66 measure-only sprite test) call it stock again
    ; FRAME-TIME ATTRIBUTION (src/pf.c): coarse buckets in every flavour (TICK = ip_tick_wrap's tail, SEAM = gm_post's call)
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
    ; ANA UI viewport map (0x07E98D) and the Present AA quad calls (0x18546E / 0x18550A / 0x185525):
    ; build-time rel32 rows in src/recipe/image.tsv (task-186)
    ; frame buffer pool: InitFB 'call [MmAllocateContiguousMemoryEx]' x3 -> call fb_pool_alloc; nop
    ; FreeFB 'mov ebx,[MmFreeContiguousMemory]' -> mov ebx, fb_pool_free; nop
    ; anamorphic HUD (HUD_DRAW_CALL) and CreateDevice (CREATEDEVICE_CALL):
    ; build-time rel32 rows in src/recipe/image.tsv (task-186)
    ; --- SP ON MP MAPS (from JMP patch, for testing MP resolution): 2 defaults 'min players' byte 2 -> 1,
    ; 3 compares 'cmp ...,2' -> 1: build-time patch rows in src/recipe/image.tsv (#847 S5)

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
    PATCH_D32 0x18014D, 0x0A26B0 - (0x18014C + 5), sky_draw_hook - (0x18014C + 5)
    ; #1101 child 1 (task-241): batch the per-bitmap NtYieldExecution in
    ; q_predict_model_textures (0x17A750). Both sites are in [0x170000,
    ; 0x180E40), so they stay runtime rows. PTEX_CALL is the precache
    ; (0x17A840) call instruction VA targeting 0x17A750; it is not in the
    ; clean-room bundle (only the caller function VA is), so assembly stops
    ; until the PM fills it from local RE -- the in-loop yield suppression
    ; must never apply without the ptex_wrap flush.
%define PTEX_CALL 0x17A864
%if PTEX_CALL == 0
%error "task-241: set PTEX_CALL to the q_predicted_resources_precache call VA for 0x17A750"
%endif
    PATCH_D32 0x17A800, 0x12AA3 - (0x17A7FF + 5), ptex_yield - (0x17A7FF + 5)
    PATCH_D32 PTEX_CALL + 1, 0x17A750 - (PTEX_CALL + 5), ptex_wrap - (PTEX_CALL + 5)
    ; #1101 child 2 (task-247): patch the 6 hot per-material call sites in
    ; rasterizer_pixel_shader_apply (0x0007E5D0) to rs_shadow_hook (safe
    ; PATCH_D32 rel32 redirects; leaves d3d_reset_default_states untouched!).
    PATCH_D32 0x07E6DC, 0x1820F0 - (0x07E6DB + 5), rs_shadow_hook - (0x07E6DB + 5)
    PATCH_D32 0x07E6E9, 0x1820F0 - (0x07E6E8 + 5), rs_shadow_hook - (0x07E6E8 + 5)
    PATCH_D32 0x07E6F2, 0x1820F0 - (0x07E6F1 + 5), rs_shadow_hook - (0x07E6F1 + 5)
    PATCH_D32 0x07E6FF, 0x1820F0 - (0x07E6FE + 5), rs_shadow_hook - (0x07E6FE + 5)
    PATCH_D32 0x07E715, 0x1820F0 - (0x07E714 + 5), rs_shadow_hook - (0x07E714 + 5)
    PATCH_D32 0x07E72F, 0x1820F0 - (0x07E72E + 5), rs_shadow_hook - (0x07E72E + 5)
    dd  0                               ; end of table



; ############################################################################
