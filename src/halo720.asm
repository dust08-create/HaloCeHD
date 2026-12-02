; ############################################################################
; ##   HALO 720  -  Halo: Combat Evolved (Xbox, NTSC 1.0) HD / mod-menu XBE ##
; ############################################################################
; Root of the code cave that build.py appends to the stock XBE (section .cave,
; VA 0x3B5000). The source is split by subsystem into src/asm/*.asm and
; included below IN ORDER; the order defines the cave layout, so do not reorder.
; nasm %include is textual: the parts are one continuous assembly stream, and
; the C module (src/occ.c -> gen/occ.bin) is incbin'd at OCC_OFF by 80_data.asm.
; HOW IT GETS CONTROL: build.py rewrites ONE instruction in the stock image -
; the CALL 0x56960 at 0x15CB1 (early init) becomes CALL <cave entry>. The entry
; (10_core_hooks) applies the STATIC PATCH TABLE (11_patch_table; every record
; verifies the stock bytes it replaces), installs runtime hooks, then calls the
; original 0x56960.
; BUILD:  python3 tools/build.py <tag>      (from mod/; nasm + gcc -m32 on PATH)
; TESTS:  python3 tests/emu_*.py builds/<tag>.xbe builds/<tag>.map   (unicorn)
; ############################################################################
BITS 32
ORG 0x3B5000
%include "gen/occ_syms.inc"                   ; src/occ.c (tools/build_c.py)
%ifndef CAVE_SIZE
%define CAVE_SIZE 0x20000                     ; build.py --cave-size
%endif



; ############################################################################

%include "asm/00_header.asm"             ; PART 0  constants, PATCH macros, UI-tag constants
%include "asm/10_core_hooks.asm"         ; PART 1  entry point, memory expansion, HUD / text / loading hooks
%include "asm/11_patch_table.asm"        ; STATIC PATCH TABLE: every byte change to stock code, verified before write
%include "asm/20_menu.asm"               ; PART 2  MOD OPTIONS menu (runtime-injected native UI), settings bytes
%include "asm/30_res_modes.asm"          ; PART 3  resolution modes, res_compute, site table, requests
%include "asm/31_present_pacing.asm"     ; createdevice / present hooks, vsync, fixed frame target, vblank + throttle hooks, interpolation wraps
%include "asm/32_res_switch.asm"         ; res_switch / res_halo_apply: the runtime display-mode switch
%include "asm/33_dyn_res.asm"            ; dynamic resolution, TSC calibration, dyn_tick
%include "asm/34_msaa_resolve.asm"       ; MSAA resolve for screen effects
%include "asm/35_hybrid_480w.asm"        ; 480P WIDE hybrid, 480P ANA UI, anamorphic circles
%include "asm/36_tex_filter.asm"         ; texture filter (aniso / trilinear)
%include "asm/40_gpu_timing.asm"         ; GPU timing via visibility-test reports
%include "asm/41_clear.asm"              ; colour clear over open bands only (clr_hook / clr_fix)
%include "asm/42_gov_glue_ab.asm"        ; governor glue (gov_tick, popts), live A/B slots
%include "asm/43_lights.asm"             ; dynamic light scissor / cone / clip hooks
%include "asm/45_occ_glue.asm"           ; CPU occlusion culler glue: hooks into BSP / object / decal / particle draws, calls into occ.c
%include "stock/thunks_shadows.asm"      ; L0 thunks of features/shadows (src/features/shadows.c)
%include "asm/46_sky.asm"                ; sky bands from the culler buffer
%include "asm/47_waits_limiter.asm"      ; CPU wait probes (ld_*), frame limiter wrap (lim_wrap)
%include "asm/48_alpha_test.asm"         ; alpha test on blended draws
%include "asm/49_gpu_markers.asm"        ; GPU phase markers (gpu_mark / gpu_frame), calibration feed
%include "asm/50_zoom.asm"               ; scope zoom / blur hooks
%include "asm/51_fb_pool.asm"
%include "asm/52_cbsp.asm"
%include "asm/53_cpu_levers.asm"        ; governor CPU stage: particle thinning              ; governor SSE node test for the collision BSP vector recursion            ; frame-buffer pool, screen alias sync, loading screen override
%include "asm/60_debug_tools.asm"        ; PART 4  file helpers, present tick, screenshots, ini load/save
%include "asm/61_stats.asm"              ; stats overlay (FPS / LIGHT / FULL)
%ifdef TELEM
%include "dev/62_telem.asm"              ; TELEMETRY glue (debug builds only: --telem; empty otherwise)
%include "dev/65_psub.asm"               ; psub (#264): half-step biped update measurement (telem / study / ptagent only)
%endif
%ifdef PLAYTEST
%include "playtest/64_playtest.asm"           ; bug snapshots, crash folders, #UD gate (playtest builds only)
%endif
%ifdef TICKSTUDY
%include "dev/63_tick_study.asm"         ; governor tick study: RDTSC thunks (debug builds only)
%endif
%include "asm/70_crash.asm"              ; PART 5  crash log, exception filter, breadcrumbs
%include "asm/80_data.asm"               ; PART 6  shared data, cutscene clamp, scope overlay skip, pad + incbin occ.bin
