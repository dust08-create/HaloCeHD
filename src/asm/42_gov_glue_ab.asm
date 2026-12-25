; GOVERNOR GLUE / A/B: C-owned (#55, #1196, #1252).
; Frame glue, stats_tier (incl. test-recorder free), popts_update, ab_slots, and all
; governor glue state live in src/gov.c. This file keeps only `equ` aliases for
; sibling asm readers and the 10-instruction gov_tick XMM/dyn_set_level trampoline.
POPT_ALL    equ 0xFE                          ; every PERF OPT (60_debug_tools.asm ini_load)
ab_slots    equ OCC_ab_slots
%ifdef TELEM
g_dyn_force equ OCC_g_dyn_force
%endif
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

; per-frame governor tick (dbg_present_tick): brackets gov_glue_tick with occ_xsave /
; occ_xrest and forwards any requested dynamic-resolution height to dyn_set_level.
gov_tick:
    pushad
    call    occ_xsave
    call    OCC_gov_glue_tick
    push    eax
    call    occ_xrest
    pop     eax
    test    eax, eax
    js      .x
    call    dyn_set_level                 ; EAX = height (clamps; no D3D reset)
.x: popad
    ret
