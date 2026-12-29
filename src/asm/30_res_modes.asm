; PART 3  DISPLAY & RENDER
; Everything that changes how frames are produced: runtime resolution
; switching and the per-mode site table, dynamic resolution, MSAA resolve,
; 480P WIDE / ANA paths, texture filtering, GPU timing for PERF STATS,
; the frame buffer pool and the loading screen override.
; ############################################################################

; ============================================================================
; RESOLUTION SWITCHING
; ============================================================================
; Runtime display-mode switch without D3DDevice_Reset (not linked in Halo):
;   KickOff + wait idle -> CDevice_FreeFrameBuffers -> CDevice_InitializeFrame-
;   Buffers(pp) -> CMiniport SetVideoMode -> SetRenderTarget -> Clear
; then Halo-side fixups (window/title-safe globals, 3 framebuffer-alias surface
; descriptors, quarter-size effect texture) and the RESOLUTION SITE TABLE
; (code/data constants that depend on W/H; stock bytes in 480P mode).
; Hooks in PART 1 test g_hd and pass straight through when 0 (stock).
; Applied from present_hook (right after Halo's D3DDevice_Present, between
; frames). Requested by: map load (SP vs MP from cache header type) and the
; mod menu Accept.  Boot mode = 720P (static boot-only sites + device creation).
; RE (retail NTSC 1.0):
;   0x18F800 CDevice (static; g_pDevice @0x192390), miniport = dev+0x2308
;   0x188180 CDevice_KickOff(ECX=dev)        0x187F50 wait step (no args)
;   idle when ([dev] ^ [[dev+0x2304]+0x44]) & 0x0FFFFFFF == 0
;   0x1888F0 CDevice_FreeFrameBuffers(ECX=dev)
;   0x1889F0 CDevice_InitializeFrameBuffers(ECX=dev, pp) ret 4
;   0x1811E0 surface helper(surf) ret 4  (arg dev+0x2168)
;   0x18A018 SetVideoMode(ECX=dev+0x2308; W,H,refresh,flags,fmt,interval,x) ret 1C
;   0x1812C0 D3DDevice_SetRenderTarget(color=dev+0x2150, depth=dev+0x219C|0)
;   0x188830 = reset ALL render states -> deliberately NOT called
;   pp (D3DPRESENT_PARAMETERS): +0 W +4 H +8 fmt +C bbcount +10 MS +14 swap
;     +20 auto-depth +24 depth fmt +28 flags +2C refresh +30 interval
;   Halo globals: 0x1F8C5C window bounds (x0,y0 / H@0x1F8C60 W@0x1F8C62)
;     title-safe y0@0x1F8C64 x0@0x1F8C66 y1@0x1F8C68 x1@0x1F8C6A
;     0x2E35A4 backbuffer surf*, 0x2E35A8 depth surf*, 0x2E359C/0x2E35A0 alias
;     descs (data@+4, size@+0x10), 0x2E35F0 depth alias, 0x2E35F4 bb copy (6dw)
;     0x2E35AC quarter tex, 0x2E35B4 its surface
;   cache header copy 0x2DE9C4, map type @+0x60 (0x2DEA24): 0 SP 1 MP 2 UI
; ============================================================================

%define D3D_DEV                 0x18F800
%define D3D_MINIPORT            (D3D_DEV + 0x2308)
%define D3D_KICKOFF             0x188180
%define D3D_ISFLIPPENDING       0x18A1A0  ; fastcall ECX=miniport (D3D waits on it before FreeFB @0x189327)
%define D3D_BLOCKVBLANK         0x181170
%define D3D_WAITSTEP            0x187F50
%define D3D_FREEFB              0x1888F0
%define D3D_INITFB              0x1889F0
%define D3D_SURFHELP            0x1811E0
%define D3D_SETVIDEOMODE        0x18A018
%define D3D_SETRT               0x1812C0
%define D3D_CLEAR               0x1830A0
%define D3D_RELEASE             0x1849D0
%define D3D_SETRS_MSAA          0x183000  ; stdcall(BOOL) MULTISAMPLEANTIALIAS, NV097 0x1D7C
%define D3D_CREATETEX           0x180E60
%define D3D_GETSURFLEVEL        0x184B60
%define MAP_TYPE_ADDR           0x2DEA24

; ---------------------------------------------------------------------------
; mode table (index = resolution list index in the menu)
;   physW, physH, present flags, hd, effective, logW, logH, ir, capbit
;   phys* = video signal / frame buffers.  log* = what Halo renders (window
;   bounds, UI space...). ir=1 -> Halo renders log* into the top-left of the
;   phys back buffer and ir_upscale stretches it to full screen before Present.
;   flags: 0x01 lockable, 0x10 widescreen, 0x20 interlaced, 0x40 progressive
;   capbit: dashboard HD-mode enable bit (CMiniport caps, HDTV pack only):
;           0x20000 720p, 0x40000 1080i, 0x80000 480p. Forced on if missing.
;   ana: 1 = anamorphic (non-square pixels): Widescreen-Nemesis aspect sites.
;   UI 4:3 region width: UIw = (flags & 0x10 widescreen) ? logW*3/4 : logW
; ---------------------------------------------------------------------------
RM_SIZE equ 40
res_modes:
    dd  640,  480, 0x41, 0, 0,  640,  480, 0, 0x80000, 0   ; 0 480P (stock)
    dd  640,  480, 0x51, 1, 1,  640,  480, 0, 0x80000, 1   ; 1 480P ANA (anamorphic 16:9)
    dd 1280,  720, 0x51, 1, 2,  854,  480, 1, 0x20000, 0   ; 2 480P WIDE (854x480 -> 720p)
    dd 1280,  720, 0x51, 1, 3, 1280,  720, 0, 0x20000, 0   ; 3 720P
    dd 1920, 1080, 0x31, 1, 4, 1920, 1080, 0, 0x40000, 0   ; 4 1080I (experimental)
RES_MODE_COUNT equ ($ - res_modes) / RM_SIZE
    times (RES_MODE_COUNT == 5) - 1 db 0              ; (a build error when the count changes: src/ui_menu.c UI_RES_MODES mirrors it)
    ; internal UI-state entry (not selectable): 480P ANA HUD/UI drawn in a
    ; 16:9 854x480 layout, squeezed onto the 640x480 surface by the viewport
    dd  640,  480, 0x51, 1, 1,  854,  480, 0, 0x80000, 0   ; 5 ANA UI state
%define ANA_UI_MODE 5
    ; 6 = DYNAMIC RESOLUTION (not selectable in RESOLUTION lists): 720p
    ; signal, 3D at a variable logical W x H (written here by dyn_set_level)
    ; in the top-left of the 1280x720 back buffer, upscaled before the HUD
    ; exactly like 480P WIDE (hybrid), HUD/UI at 720p.
res_mode_dyn:
    dd 1280,  720, 0x51, 1, 6, 1280,  720, 1, 0x20000, 0   ; 6 DYNAMIC
    ; 7 = 1080I FIELD (#1189): 1920x540 @ 60 Hz field-rendered into standard SMPTE 274M 1080i signal
    ; (ana=2 -> 2:1 vertical stretch, 0x1EE700=0.25f 16:9 FOV, 1x CRTC stride, 60 FPS + VSYNC ON locked)
res_mode_1080f:
    dd 1920,  540, 0x31, 1, 7, 1920,  540, 0, 0x40000, 2   ; 7 1080I FIELD
    ; 8 = 1080I FIELD UI state (#1189, internal, not selectable): HUD/UI laid out
    ; in 16:9 960x540 space, stretched 2x X onto the 1920x540 surface by vp_halo
    dd 1920,  540, 0x31, 1, 7,  960,  540, 0, 0x40000, 0   ; 8 1080F UI state
%define ANA_MODE    1
%define RES_FALLBACK_MODE 3
%define D3D_GETDISPCAPS 0x189F80
%define D3D_CAPS_CACHE  0x18F150
%define D3D_COPYRECTS   0x181560
%define D3D_SETVIEWPORT 0x1817F0
%define D3D_SETTEXTURE  0x181950
%define HALO_TEXT_BEGIN 0x069AB0
%define HALO_DRAW_QUAD  0x0697C0

ALIGN 4
g_res_switches: dd 0
g_res_last_hr:  dd 0
g_res_site_mismatch: dd 0
g_hd:           db 1
ALIGN 4
g_res_W         equ OCC_g_res_W
g_res_H         equ OCC_g_res_H
g_res_physW     equ OCC_g_res_physW
g_res_physH     equ OCC_g_res_physH
g_res_flags:    dd 0x51
g_cur_physW     equ OCC_g_cur_physW   ; currently allocated frame buffers (src/gpu_res.c)
g_cur_physH     equ OCC_g_cur_physH
g_cur_flags:    dd 0x51
g_ir:           dd 0                  ; internal-resolution (backbuffer scale) active
g_res_ms:       dd 0                  ; pp MultiSampleType for current request
g_res_bbcount:  dd 0                  ; pp BackBufferCount (2 = triple buffering)
g_res_pitchW:   dd 1280               ; alias descriptor pitch (pixels) = physW * MS x-factor
g_bbscale_x:    dd 1.0                ; logical/physical (applied to AA-copy texcoords)
g_bbscale_y:    dd 1.0
g_res_forced:   dd 0                  ; times a dashboard caps bit was forced on
g_uv_inset_on:  dd 1
g_uv_inset_u:   dd 0.4
g_uv_inset_v:   dd 0.4
k_1_01:         dd 1.01
k_0_99:         dd 0.99
k_0_45:         dd 0.45
k_0_15:         dd 0.15
k_0_5:          dd 0.5
k_343_u:        dd 0.625
k_343_v:        dd 1.125
g_res_343:      dd 1                  ; 720p-tuned cutscene overlay fix on
g_ana:          dd 0                  ; anamorphic aspect patches active
g_res_UIw:      dd 960                ; 4:3 UI area width (square pixels: H*4/3)
g_res_xoff:     dd 160                ; (W-UIw)/2
g_boot_pp:      times 16 dd 0
g_pp:           times 16 dd 0
g_res_tmp:      dd 0

; ---------------------------------------------------------------------------
; RESOLUTION SITE TABLE  (runtime constants that depend on W/H)
; RSITE addr, kind, {stock bytes}   ; RSITE_FIX addr, {stock}, {hd bytes}
; ---------------------------------------------------------------------------
%define RK_FIX      1   ; fixed bytes when hd
%define RK_HW32     2   ; dword W/2
%define RK_HH32     3   ; dword H/2
%define RK_W16      4   ; word W
%define RK_H16      5   ; word H
%define RK_DESC     6   ; surface size descriptor for W x H (32bpp)
%define RK_FHW      7   ; float W/2
%define RK_FHH      8   ; float H/2
%define RK_FINVW    9   ; float 1/W
%define RK_FINVH    10  ; float 1/H
%define RK_F4W      11  ; float 4/W
%define RK_FN12W    12  ; float -(1+2/W)
%define RK_FN4H     13  ; float -4/H
%define RK_F12H     14  ; float 1+2/H
%define RK_CODE2CE  15  ; 19-byte pillarbox rect code (xoff, xoff+UIw, H)
%define RK_FIXANA   16  ; fixed bytes when anamorphic

%macro RSITE 3
    dd  %1
    db  %2
    db  %%e - %%o
%%o: db %3
%%e:
%endmacro
%macro RSITE_ANA 3
    dd  %1
    db  RK_FIXANA
    db  %%n - %%o
%%o: db %2
%%n: db %3
    times -((%%n - %%o) - ($ - %%n)) * ((%%n - %%o) - ($ - %%n)) db 0
%endmacro
%macro RSITE_FIX 3
    dd  %1
    db  RK_FIX
    db  %%n - %%o
%%o: db %2
%%n: db %3
    times -((%%n - %%o) - ($ - %%n)) * ((%%n - %%o) - ($ - %%n)) db 0
%endmacro

res_site_table:
    ; surface descriptors in code (built per use)
    RSITE 0x07E7EB, RK_DESC, {0x7F, 0xF2, 0x1D, 0x27}
    RSITE 0x0D3986, RK_DESC, {0x7F, 0xF2, 0x1D, 0x27}
    RSITE 0x0D4F90, RK_DESC, {0x7F, 0xF2, 0x1D, 0x27}   ; loading screen fb copy
    ; full-screen rects
    RSITE 0x0BC6B6, RK_W16, {0x80, 0x02}
    RSITE 0x0BC6C2, RK_H16, {0xE0, 0x01}
    RSITE 0x107868, RK_W16, {0x80, 0x02}
    RSITE 0x107874, RK_H16, {0xE0, 0x01}
    ; half-screen floats
    RSITE 0x06885E, RK_FHW, {0x00, 0x00, 0xA0, 0x43}
    RSITE 0x06886F, RK_FHH, {0x00, 0x00, 0x70, 0x43}
    RSITE 0x075F4A, RK_FHW, {0x00, 0x00, 0xA0, 0x43}
    RSITE 0x075F52, RK_FHH, {0x00, 0x00, 0x70, 0x43}
    RSITE 0x076502, RK_FHW, {0x00, 0x00, 0xA0, 0x43}
    RSITE 0x07650A, RK_FHH, {0x00, 0x00, 0x70, 0x43}
    RSITE 0x07DA52, RK_FHW, {0x00, 0x00, 0xA0, 0x43}
    RSITE 0x07DA5E, RK_FHH, {0x00, 0x00, 0x70, 0x43}
    ; quarter-size effect buffer (planar reflections / cloak) quad + VS consts
    RSITE 0x07D3F3, RK_HW32, {0x40, 0x01, 0x00, 0x00}
    RSITE 0x07D418, RK_HH32, {0xF0, 0x00, 0x00, 0x00}
    RSITE 0x07D41D, RK_HW32, {0x40, 0x01, 0x00, 0x00}
    RSITE 0x07D443, RK_HH32, {0xF0, 0x00, 0x00, 0x00}
    RSITE 0x07D2EE, RK_F4W,  {0xCD, 0xCC, 0xCC, 0x3B}
    RSITE 0x07D2FE, RK_FN12W,{0x66, 0x66, 0x80, 0xBF}
    RSITE 0x07D30A, RK_FN4H, {0x89, 0x88, 0x08, 0xBC}
    RSITE 0x07D316, RK_F12H, {0x89, 0x88, 0x80, 0x3F}
    ; .rdata reciprocals (cloak)
    RSITE 0x1F0C10, RK_FINVH,{0x89, 0x88, 0x08, 0x3B}
    RSITE 0x1F0C14, RK_FINVW,{0xCD, 0xCC, 0xCC, 0x3A}
    ; pillarbox rect code rewrite
    RSITE 0x02CE44, RK_CODE2CE, {0x74, 0x23, 0xA1, 0x5C, 0x8C, 0x1F, 0x00, 0x89, 0x44, 0x24, 0x18, 0x8B, 0x5C, 0x24, 0x18, 0x66, 0x8B, 0x6C, 0x24}
    ; split screen divider skip (JLE -> JMP) only in HD
    RSITE_FIX SPLITSCREEN_DIVIDER_PATCH, {0x7E}, {0xEB}
    ; anamorphic aspect (#1189: patch 0x05C69F fdivr [0x1f0a78] -> [0x1ee700] instead of 0x05C651
    ; so portal hx & shear [esp+0x10] at 0x05C666 stay exact while proj_x scales by g_ana_k:
    ; ana==1 480P ANA -> 0.75f, ana==2 1080I FIELD -> 2.0f, ana==0 -> stock 0x1F0A78 = 1.0f).
    RSITE_ANA 0x10E32B, {0x00, 0xE7, 0x1E}, {0xA0, 0xA0, 0x1F}
    RSITE_ANA 0x10E337, {0x00, 0xE7, 0x1E}, {0xA0, 0xA0, 0x1F}
    RSITE_ANA 0x1EE700, {0x00, 0x00, 0x00, 0x3F}, {0x00, 0x00, 0x40, 0x3F}
    RSITE_ANA 0x05C69F, {0x78, 0x0A, 0x1F}, {0x00, 0xE7, 0x1E}
    ; (Nemesis' 0x11A463 letterbox 0.125 -> ~0 dropped: cinematic bars wanted)
    dd  0

; ---------------------------------------------------------------------------
; Ctx-Bridge table for src/res_modes.c (field order MUST match struct rm_ctx)
; ---------------------------------------------------------------------------
ALIGN 4
rm_ctx:
    dd res_modes
    dd res_site_table
    dd ms_types
    dd ms_ss
    dd RES_MODE_COUNT
    dd RES_BOOT_MODE
    dd MS_IDX_COUNT
    dd SEAM_IDX
    dd g_res_W
    dd g_res_H
    dd g_res_physW
    dd g_res_physH
    dd g_res_flags
    dd g_hd
    dd g_ir
    dd g_ana
    dd g_res_UIw
    dd g_res_xoff
    dd g_res_343
    dd g_res_msidx
    dd g_res_ms
    dd g_res_pitchW
    dd g_res_bbcount
    dd g_res_forced
    dd g_res_caps
    dd g_res_pending
    dd g_res_site_mismatch
    dd g_req_msaa
    dd g_force_plain
    dd g_ir_flip
    dd g_bbscale_x
    dd g_bbscale_y
    dd scale_factor
    dd loading_scale
    dd x_offset
    dd loading_x_off
    dd scale_x
    dd g_uv_inset_u
    dd g_uv_inset_v
    dd g_uv_inset_on
    dd OCC_g_ana_k
    dd OCC_g_ana_ik
    dd OCC_g_ana_1mik
    dd OCC_g_sun_hx
    dd viewport_scaled
    dd viewport_loading
    dd viewport_full
    dd viewport_phys
    dd viewport_sniper
    dd viewport_sniper_numbers
    dd constants_vec23_2x
    dd OCC_g_seam_on
    dd OCC_g_seam_menu
%ifdef TELEM
    dd OCC_g_seam_force
%else
    dd 0
%endif
    dd D3D_CAPS_CACHE
%ifdef TELEM
    dd 1
%else
    dd 0
%endif

; ---------------------------------------------------------------------------
; res_compute: EAX = effective mode index -> OCC_rm_compute_c(rm_ctx, eax)
; ---------------------------------------------------------------------------
res_compute:
    pushad
    push    eax
    push    rm_ctx
    call    OCC_rm_compute_c
    add     esp, 8
    popad
    ret

ALIGN 4
viewport_phys:  dd 0, 0, 1280, 720, 0, 0x3F800000
; MSAA setting index -> D3DMULTISAMPLE type (0 = none)
; + 2X QUINCUNX, 4X GAUSSIAN (filter nibble 0x100 / 0x200)
; + 2X SS HORIZONTAL (0x2021), 4X SS LINEAR (0x2022), 4X SS GAUSSIAN (0x2222). APPEND ONLY: the index is the
; halo_hd.ini value (msaa_* keys). Types are the XDK D3DMULTISAMPLE_TYPE values: 0x1000 multisample / 0x2000 supersample,
; 0x100 quincunx / 0x200 gaussian, bits 4-7 x samples, bits 0-3 y samples. The 9-sample types (0x1233 / 0x2233) are NOT
; offered (720P would need 2 x 42 MiB of AA surfaces).
; Index 9 = SEAM_IDX (saved TFAA settings also select SEAM): no D3D multisample
; type (0, exactly as OFF, so OFF <-> SEAM needs no frame-buffer reset); res_compute sets OCC_g_seam_on for it and gm_post
; (40_gpu_timing.asm) runs SEAM (src/seam.c) after sun glow. Offered in every mode, 1080I included (the 1080-class clamp is
; for the D3D types' frame-buffer pool; SEAM allocates none of it; at 1080I it skips until + ).
; index 10 (SEAM ADAPTIVE, ) is retired; ini value 10 loads as 9 (SEAM_RETIRED_IDX below).
ms_types:       dd 0, 0x1021, 0x1022, 0x1121, 0x1222, 0x2012, 0x2021, 0x2022, 0x2222, 0
ms_samples:     db 1, 2, 4, 2, 4, 2, 2, 4, 4, 1
ms_ss:          db 0, 0, 0, 0, 0, 1, 1, 1, 1, 0  ; supersample types (direct modes only, see ui_aa_ok in src/ui_menu.c)
MS_IDX_COUNT equ 10
    times (MS_IDX_COUNT == 10) - 1 db 0               ; (a build error when the count changes: src/ui_menu.c UI_AA_N mirrors it)
SEAM_RETIRED_IDX equ 10                     ; Reserved SEAM ADAPTIVE compatibility setting: an ini
                                            ; value 10 loads as SEAM_IDX (ini_load, 60_debug_tools.asm); a new AA type takes 11 (fill 10 in the tables)
SEAM_IDX   equ 9                            ; post-AA SEAM (src/seam.c), not a D3D type
ALIGN 4

; ---------------------------------------------------------------------------
; res_site_value: EBX = kind, ESI = record orig bytes, EDI = dest buffer
; ---------------------------------------------------------------------------
res_site_value:
    pushad
    push    edi
    push    ebx
    push    rm_ctx
    call    OCC_rm_site_value_c
    add     esp, 12
    popad
    ret

; ---------------------------------------------------------------------------
; res_apply_sites: write every site for the current mode (WP must be off).
;   EAX != 0 -> verify stock/expected bytes first (boot), count mismatches
; ---------------------------------------------------------------------------
res_apply_sites:
    pushad
    push    eax
    push    rm_ctx
    call    OCC_rm_apply_sites_c
    add     esp, 8
    popad
    ret

; boot: called from kernel_init (WP handled here)
res_boot_init:
    pushad
    pushfd
    cli
    mov     eax, cr0
    push    eax
    and     eax, 0xFFFEFFFF
    mov     cr0, eax
    mov     eax, RES_BOOT_MODE
    call    res_compute                   ; cli-bounded: fixed-size boot mode table
    mov     eax, 1
    call    res_apply_sites               ; cli-bounded: fixed-size site table
    pop     eax
    mov     cr0, eax
    popfd
    popad
    ret

; ---------------------------------------------------------------------------
; res_request_for_map: pick MENU/SP/MP setting by current map type -> pending
; ---------------------------------------------------------------------------
res_request_for_map:
    cmp     dword [g_loading_override], 0
    je      .go
    mov     dword [g_loading_req], 1      ; apply when the loading screen ends
    ret
.go:
    pushad
    call    OCC_ui_map_pick               ; src/ui_opts.c: res | msaa << 8
    push    eax
    push    rm_ctx
    call    OCC_rm_pick_mode_c
    add     esp, 8
    mov     ebx, eax
    call    dyn_request                   ; register-in/out EBX
    call    D3D_GETDISPCAPS
    push    eax
    push    ebx
    push    rm_ctx
    call    OCC_rm_finish_req_c
    add     esp, 12
    popad
    ret
g_ir_flip:       db 1                     ; governor IR modes without MSAA present by flip (see res_compute)
ALIGN 4
g_res_caps:      dd 0
g_res_msidx:     dd 0
ALIGN 4
g_req_msaa:      dd 0
g_res_fallbacks: dd 0

; AA/backbuffer-copy quad builder hook (3 CALL sites in Present's AA path).
aa_copy_hook:
    pop     dword [aa_copy_ret]
    mov     eax, [esp]
    mov     [aa_copy_p1], eax
    cmp     byte [g_aa1x_pres], 0
    je      .n1
    mov     dword [esp + 4], 1
    mov     dword [esp + 8], 1
    call    D3D_AA_QUAD
    jmp     .x
.n1:call    D3D_AA_QUAD
    pushad
    push    eax
    push    dword [aa_copy_p1]
    push    rm_ctx
    call    OCC_rm_aa_copy_scale_c
    add     esp, 12
    popad
.x:
    jmp [aa_copy_ret]
aa_copy_ret: dd 0
g_ovl_t0:    dd 0
g_ovl_iss:   db 0, 0, 0, 0
OVL_SLOT0   equ 0x700  ; report slot registry: 40_gpu_timing.asm
g_ovl_w0:    dd 0
g_ovl_fr    equ OCC_g_ovl_fr
aa_copy_p1:  dd 0

; #1189: q_check_view_frustum_culling (0x05C03A) portal X-aspect hook — multiply (H/W)/tan_y by g_ana_k
; (1.0 normal, 0.75 480P ANA, 2.0 1080I FIELD) so portal NDC X bounds match 0x05C69F 16:9 PROJ_X.
ana_portal_rect_hook:
    fmul    st0, st1
    fmul    dword [OCC_g_ana_k]
    fld     st0
    fmul    dword [edx]
    ret

; CreateDevice call hook (0x7FB7A): capture Halo's present parameters
