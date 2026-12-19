; GOVERNOR GLUE / A/B: the C side (#55, No-Contract-Change)
; The frame glue, the stats tier, the PERF OPTS mask and all of this file's state are
; src/gov_glue.c (governor module, #included by occ.c after gov.c). C owns the storage and
; the logic; this file keeps the `equ` aliases for the asm readers, the register-preserving
; entry stubs, the ab_slots table and stats_rec_free (the kernel-import free). State owned
; by other asm files reaches C through the gg_in_* snapshots below; the height C returns
; goes to dyn_set_level here, and gg_out_gm_sel lands in g_gm_sel here.
GOV_MAX     equ 4
g_dyn_force equ OCC_g_dyn_force
gov_t       equ OCC_gov_t
gov_cpu_tsc equ OCC_gov_cpu_tsc
gov_gw_prev equ OCC_gov_gw_prev
g_gw_gpu    equ OCC_g_gw_gpu
g_gpu_fr_us equ OCC_g_gpu_fr_us
gov_wl      equ OCC_gov_wl
gov_ema     equ OCC_gov_ema
gov_busy    equ OCC_gov_busy
gov_cap     equ OCC_gov_cap
g_wait_all  equ OCC_g_wait_all
gov_dev_fr  equ OCC_gov_dev_fr
g_gmark     equ OCC_g_gmark
g_gm_samp   equ OCC_g_gm_samp
g_gm_cheap_set equ OCC_g_gm_cheap_set
g_gm_cheap  equ OCC_g_gm_cheap
g_gm_kick   equ OCC_g_gm_kick
g_gm_t0     equ OCC_g_gm_t0
g_gm_cyc    equ OCC_g_gm_cyc
g_gov_en    equ OCC_g_gov_en
g_popts_on  equ OCC_g_popts_on
g_popts_last equ OCC_g_popts_last
g_popts_mask equ OCC_g_popts_mask
g_popts_dis equ OCC_g_popts_dis
g_popts_eff equ OCC_g_popts_eff
g_wb_flag   equ OCC_g_wb_flag
g_clr_n     equ OCC_g_clr_n
g_clr_skip  equ OCC_g_clr_skip
g_clr_last_n equ OCC_g_clr_last_n
g_clr_last_s equ OCC_g_clr_last_s

; per-frame governor tick (dbg_present_tick); every register kept. The C call is bracketed
; by occ_xsave / occ_xrest (the bracket the asm put around gov_frame alone; the rest of the
; C is integer-only). EAX back from C is the dyn_set_level height, or -1 for no change.
gov_tick:
    pushad
%ifdef DEVFLAV
    call    OCC_dev_frame
    mov     [gov_dev_fr], eax
%endif
    mov     eax, [g_ovl_fr]
    mov     [OCC_gg_in_ovl_fr], eax
    mov     eax, [g_dyn_H]
    mov     [OCC_gg_in_dyn_H], eax
    mov     eax, [g_dyn_maxH]
    mov     [OCC_gg_in_dyn_maxH], eax
    mov     eax, [g_dyn_minH]
    mov     [OCC_gg_in_dyn_minH], eax
    mov     eax, [g_dyn_test]
    mov     [OCC_gg_in_dyn_test], eax
    mov     eax, [g_lgt_last_us]
    mov     [OCC_gg_in_lgt_last_us], eax
    mov     al, [g_lgt_mr]
    mov     [OCC_gg_out_lgt_mr], al
    call    occ_xsave
    call    OCC_gov_glue_tick
    push    eax
    call    occ_xrest
    mov     al, [OCC_gg_out_lgt_mr]
    mov     [g_lgt_mr], al
    pop     eax
    test    eax, eax
    js      .x
    call    dyn_set_level                 ; EAX = height (clamps; no D3D reset)
.x: popad
    ret

; stats_tier: pf_ov_sync, then the GPU marker tier (inside popts_hotkey's pushad frame;
; every register kept here too). C decides, the stub drops the DEV sums / frees the pool
; and lands g_gm_sel, in the asm's order.
stats_tier:
    pushad
    mov     eax, [OCC_occ_rec]
    mov     [OCC_gg_in_occ_rec], eax
    call    OCC_gov_glue_stats_pre        ; AL bit 0: zero the sums, bit 1: free the pool
    mov     ebx, eax
    test    bl, 1
    jz      .z
    mov     dword [g_xs_cull], 0          ; drop the culler / upscale CPU sums (DEV only)
    mov     dword [g_xs_upsc], 0
.z: test    bl, 2
    jz      .p
    call    stats_rec_free
.p: call    OCC_gov_glue_stats_post
    mov     eax, [OCC_gg_out_gm_sel]
    mov     [g_gm_sel], eax
    popad
    ret
; stats_rec_free : stop the recorder, then ExFreePool the pool (kernel import slot 0x1D677C = ordinal 17;
; the allocation is occ_active .b2, which makes a new one when FULL comes back). Keeps every register.
%define KIMP_EXFREEPOOL 0x1D677C
stats_rec_free:
    pushad
    mov     dword [OCC_occ_rec_on], 0     ; (the C side tests rec_on, then rec: both cleared before the free)
    xor     eax, eax
    xchg    eax, [OCC_occ_rec]
    test    eax, eax
    jz      .x
    push    eax
    call [KIMP_EXFREEPOOL]                ; stdcall (1)
.x: popad
    ret

; popts_update: AL = the effective PERF OPT mask; every other register kept, as the asm did
popts_update:
    push    edx
    push    ecx
    push    eax
    call    OCC_gov_glue_popts
    pop     ecx                           ; the caller's EAX, with AL replaced by the mask
    mov     cl, al
    mov     eax, ecx
    pop     ecx
    pop     edx
    ret
; live A/B slots (2 since ): BACK+RIGHT, BACK+LEFT -> (on/off byte, overlay name). Point them at the
; feature under test in each build (0 = unused). The FPS line shows 'R:name ON/OFF L:name ON/OFF'.
ALIGN 4
%ifdef DETCTR                                 ; (#796: the contrast mode switch is a --det-ctr build's; a normal dev build has the playtest slots)
ab_slots:     dd OCC_seam_ctr_rb, OCC_seam_ctr_lbl ; BACK+RIGHT  cycle the SEAM contrast mode (C resets the byte; the name is C's)
              dd OCC_seam_ctr_lb, s_ab_outl   ; BACK+LEFT   magenta outlines on SEAM objects ranked down by contrast (PC sets OCC_telem_play_on / _rec_on by symbol)
%else
ab_slots:     dd 0, 0                       ; BACK+RIGHT unused
              dd g_gov_en, s_ab_gov           ; BACK+LEFT   governor on / off (every lever at 0)
%endif                                        ; (no BACK+L3 TELEM toggle, no slots 3 / 4: the PC starts / stops capture with its commands, telem_on by symbol)
%ifdef DETCTR
s_ab_outl:    db 'OUTLINE', 0                 ; (--det-ctr only: release asm unchanged)
%endif
s_ab_gov:     db 'GOV', 0
POPT_ALL    equ 0xFE                          ; every PERF OPT (LSC, SKY, AT, CONE, LTRI, GOV; 0x01 CLR gone with #592, 0x20 unused since )
POPT_ALWAYS equ 0x5E                          ; governor LSC SKY AT CONE LTRI (no visual change; SHD 0x20 gone)
POPT_ADAPT  equ 0x80                          ; governor GOV (light lever; ADAPTIVE QUALITY only)
