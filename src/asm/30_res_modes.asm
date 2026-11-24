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
g_res_cur:      dd RES_BOOT_MODE
g_res_pending:  dd -1
g_res_switches: dd 0
g_res_last_hr:  dd 0
g_res_site_mismatch: dd 0
g_hd:           db 1
ALIGN 4
g_res_W:        dd 1280               ; logical (what Halo renders)
g_res_H:        dd 720
g_res_physW:    dd 1280               ; physical (signal / frame buffers)
g_res_physH:    dd 720
g_res_flags:    dd 0x51
g_cur_physW:    dd 1280               ; currently allocated frame buffers
g_cur_physH:    dd 720
g_cur_flags:    dd 0x51
g_ir:           dd 0                  ; internal-resolution (backbuffer scale) active
g_res_ms:       dd 0                  ; pp MultiSampleType for current request
g_res_bbcount:  dd 0                  ; pp BackBufferCount (2 = triple buffering)
g_cur_ms:       dd 0
g_cur_bbcount:  dd 0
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
    FR_GUARD_BEGIN g_boot_pp
g_boot_pp:      times 16 dd 0
    FR_GUARD_END g_boot_pp
    FR_GUARD_BEGIN g_pp
g_pp:           times 16 dd 0
    FR_GUARD_END g_pp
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
    ; anamorphic aspect (Widescreen patch by Nemesis2000, JMP in project dir):
    ;   0x1EE700 0.5 -> 0.6667 (0.5*4/3); its 2 original readers re-pointed to
    ;   0x1FA0A0; projection fmul @0x5C64E uses 0x1EE700 instead of 0x1F0AA0;
    ;   cutscene letterbox constant 0x1F0C20 -> 0x1F0D54.
    RSITE_ANA 0x10E32B, {0x00, 0xE7, 0x1E}, {0xA0, 0xA0, 0x1F}
    RSITE_ANA 0x10E337, {0x00, 0xE7, 0x1E}, {0xA0, 0xA0, 0x1F}
    RSITE_ANA 0x1EE700, {0x00, 0x00, 0x00}, {0xAA, 0xAA, 0x2A}
    RSITE_ANA 0x05C651, {0xA0, 0x0A, 0x1F}, {0x00, 0xE7, 0x1E}
    ; (Nemesis' 0x11A463 letterbox 0.125 -> ~0 dropped: cinematic bars wanted)
    dd  0

; ---------------------------------------------------------------------------
; res_compute: EAX = effective mode index -> fill g_res_* + hook variables
; ---------------------------------------------------------------------------
res_compute:
    pushad
    imul    esi, eax, RM_SIZE
    add     esi, res_modes
    mov     eax, [esi + 0]
    mov     [g_res_physW], eax
    mov     eax, [esi + 4]
    mov     [g_res_physH], eax
    mov     eax, [esi + 8]
    mov     [g_res_flags], eax
    mov     al, [esi + 12]
    mov     [g_hd], al
    mov     eax, [esi + 28]
    mov     [g_ir], eax
    mov     eax, [esi + 36]
    mov     [g_ana], eax
    ; anamorphic pixel aspect for screen-space circles (flares, sun glow,
    ; zoom masks): 640 px span 16:9 -> each pixel is 4/3 wide -> x extents * 3/4
    mov     dword [g_ana_k], 0x3F800000       ; 1.0
    mov     dword [g_ana_ik], 0x3F800000
    mov     dword [g_ana_1mik], 0
    mov     dword [g_sun_hx], 0x42000000      ; 32.0 (stock 0x1F0CB8)
    test    eax, eax
    jz      .noana
    mov     dword [g_ana_k], 0x3F400000       ; 0.75
    mov     dword [g_ana_ik], 0x3FAAAAAB      ; 1.3333334
    mov     dword [g_ana_1mik], 0xBEAAAAAB    ; -0.3333333
    mov     dword [g_sun_hx], 0x41C00000      ; 24.0
.noana:
    mov     eax, [esi + 20]
    mov     [g_res_W], eax
    mov     ebx, [esi + 24]
    mov     [g_res_H], ebx
    ; UIw = 4:3 region of the DISPLAY: widescreen signal -> W*3/4, else W
    ; (square-pixel 16:9 modes give H*4/3; anamorphic 640 -> 480), xoff=(W-UIw)/2
    mov     eax, [g_res_W]
    test    dword [g_res_flags], 0x10
    jz      .uiw
    lea     eax, [eax + eax*2]
    shr     eax, 2
.uiw:
    mov     [g_res_UIw], eax
    mov     edx, [g_res_W]
    sub     edx, eax
    sar     edx, 1
    mov     [g_res_xoff], edx
    ; viewports (logical): scaled = (xoff,0,UIw,H), full = (0,0,W,H)
    mov     [viewport_scaled + 0], edx
    mov     [viewport_scaled + 8], eax
    mov     [viewport_scaled + 12], ebx
    mov     [viewport_loading + 0], edx
    mov     [viewport_loading + 8], eax
    mov     [viewport_loading + 12], ebx
    mov     ecx, [g_res_W]
    mov     [viewport_full + 8], ecx
    mov     [viewport_full + 12], ebx
    ; physical full viewport for the upscale pass
    mov     ecx, [g_res_physW]
    mov     [viewport_phys + 8], ecx
    mov     ecx, [g_res_physH]
    mov     [viewport_phys + 12], ecx
    ; sniper viewports (720p tuned 272,100,640,480 at 1:1):
    ;   w = 640*UIw/(H*4/3) (anamorphic squeeze), x = (W-w)/2 - (W-640)*3/40,
    ;   y = (H-480)/2 - (H-480)/12
    mov     eax, [g_res_UIw]
    imul    eax, eax, 640*3
    mov     ecx, ebx
    shl     ecx, 2
    xor     edx, edx
    div     ecx                               ; w
    mov     [viewport_sniper + 8], eax
    mov     [viewport_sniper_numbers + 8], eax
    mov     ecx, [g_res_W]
    sub     ecx, eax
    sar     ecx, 1
    ; horizontal correction is 3/40 of the EXTRA WIDTH, not (H-480)/5:
    ; measured on hw the scope ticks/numbers sit (W-640)*0.075 right of the
    ; viewport x (720: 48 = the old value; 1080I: 96 not 120; ANA 854: 16 not 0)
    mov     eax, [g_res_W]
    sub     eax, 640
    imul    eax, eax, 3
    cdq
    mov     edi, 40
    idiv    edi                               ; (W-640)*3/40
    sub     ecx, eax
    mov     [viewport_sniper + 0], ecx
    mov     [viewport_sniper_numbers + 0], ecx
    mov     ecx, ebx
    sub     ecx, 480
    mov     eax, ecx
    sar     ecx, 1
    xor     edx, edx
    mov     edi, 12
    div     edi                               ; (H-480)/12 = 40*(s-1)
    sub     ecx, eax
    mov     [viewport_sniper + 4], ecx
    add     ecx, 2
    mov     [viewport_sniper_numbers + 4], ecx
    ; 343GS overlay (stage 1 bitmap) mapping for this W x H:
    ;   u = x * 0.625/W + 0.188, v = y * 1.125/H - 0.02 (V1 tuned 720p values)
    fld     dword [k_343_u]
    fidiv   dword [g_res_W]
    fstp    dword [constants_vec23_2x + 0]
    fld     dword [k_343_v]
    fidiv   dword [g_res_H]
    fstp    dword [constants_vec23_2x + 20]
    ; 343GS cutscene overlay constants are tuned for 720 only
    xor     eax, eax
    cmp     ebx, 720
    sete    al
    mov     [g_res_343], eax
    ; present params extras: MSAA setting, IR -> 1x1 AA copy path, triple buffering
    mov     eax, [g_req_msaa]                 ; MSAA setting for this map type
    cmp     eax, MS_IDX_COUNT
    jb      .msidx
    xor     eax, eax
.msidx:
    cmp     dword [g_force_plain], 0          ; loading screen override: no MSAA
    je      .noforce
    xor     eax, eax
.noforce:
    mov     [g_res_msidx], eax
    ; 1080-class: no MSAA (governor the boot pool is always FB_POOL_HUGE, so 720-class 4x always fits)
    cmp     dword [g_res_physH], 1080
    jb      .msclamped
    cmp     eax, SEAM_IDX                   ; (owner D3): SEAM kept at 1080I (no D3D type, no pool)
    je      .msclamped
    xor     eax, eax
.msclamped:
    cmp     dword [g_ir], 0                   ; supersample AA only in the
    je      .msnir                            ; direct modes (the hybrid / dynamic upscale
    cmp     byte [ms_ss + eax], 0             ; paths are built for multisample) -> 2X
    je      .msnir
    mov     eax, 1
.msnir:
    mov     [g_res_msidx], eax
    cmp     eax, SEAM_IDX                   ; SEAM kept (after the loading clamp; also at 1080I) ->
    sete    byte [OCC_g_seam_on]              ; SEAM (src/seam.c) after sun glow (gm_post), per frame, no reset
%ifdef TELEM
    push    ecx                               ; the telem override survives res_compute (hw.py seam on / off):
    mov     cl, [OCC_g_seam_force]            ; 0 = follow the menu, 1 = force on, 2 = force off (not in release / playtest)
    test    cl, cl
    jz      .nsfrc
    cmp     cl, 1
    sete    byte [OCC_g_seam_on]
.nsfrc:
    pop     ecx
%endif
    push    ecx                               ; g_seam_menu = what the menu (and the telem override) asks for; the governor
    mov     cl, [OCC_g_seam_on]               ; gates g_seam_on per frame from it at lever step 7 (gov_step, 42_gov_glue_ab.asm)
    mov     [OCC_g_seam_menu], cl
    pop     ecx
    mov     eax, [ms_types + eax*4]
    cmp     eax, 0
    jne     .msok
    cmp     dword [g_ir], 0
    je      .msok
    ; governor the hybrid / dynamic upscale already leaves a full 720p picture (HUD drawn after it) -> Present can
    ; Flip Present avoids the 1x1 copy cost (~3.3 ms GPU; Present-to-done 0.7 ms vs 4.0 ms).
    ; Split screen in an IR mode without MSAA has no hybrid and needs the copy's stretch: g_ir_flip 0 restores it.
    cmp     byte [g_ir_flip], 0
    jne     .msok
    ; 1x1 SUPERSAMPLE type = Present copy path (the 0x1000
    ; 'multisample' flag makes D3D halve the back buffer's logical width in
    ; SetRenderTarget/viewport (it assumes a 2x-wide AA buffer) -> 480P WIDE
    ; rendered at half horizontal resolution and broke zoom/screen effects)
    mov     eax, 0x2011                       ; linear copy
    cmp     byte [set_filter], 0
    je      .msok
    mov     eax, 0x2211                       ; ... gaussian filter on the copy
.msok:
    mov     [g_res_ms], eax
    mov     ecx, 1
    test    eax, eax
    jz      .px
    mov     ecx, eax
    shr     ecx, 4
    and     ecx, 0xF                          ; x sample factor
.px:imul    ecx, [g_res_physW]
    mov     [g_res_pitchW], ecx
    mov     eax, 2                            ; governor always triple buffered (BackBufferCount 2;
    cmp     dword [g_force_plain], 0          ; the pool is sized for 1080I TB, steady state)
    jne     .tboff
    ; AA / 1x1-copy Present (MS & 0x3000) ALWAYS gets BackBufferCount 2.
    ; With 0/1, D3D allocates a single 1x front and its Present (0x1853A0, path
    ; 'surfaces < 3') flips first and then copies into the front being scanned
    ; out -> stair-step tear. With 2 it alternates 2 fronts: FLIP_STALL, copy
    ; into the hidden one, flip on vblank = plain double buffering (the AA
    ; buffer is the only render target, so no extra queued frame / latency).
    ; (dbg17 forced that path with 1 front -> rotated in an empty surface ->
    ; black screen.)
    ; (1080I TB: 3 colour surfaces at pitch 10240 + Z = 42.2MiB = FB_POOL_HUGE)
    jmp     .tbok                             ; (never fall into .tboff - dbg21 bug)
.tboff:                                       ; loading-screen plain mode only
    xor     eax, eax
.tbok:
    mov     [g_res_bbcount], eax
    ; backbuffer scale factors
    fild    dword [g_res_W]
    fidiv   dword [g_res_physW]
    fstp    dword [g_bbscale_x]
    fild    dword [g_res_H]
    fidiv   dword [g_res_physH]
    fstp    dword [g_bbscale_y]
    ; float scale = H/480, x offset = xoff
    fild    dword [g_res_H]
    mov     dword [g_res_tmp], 480
    fidiv   dword [g_res_tmp]
    fst     dword [scale_factor]
    fstp    dword [loading_scale]
    fild    dword [g_res_xoff]
    fst     dword [x_offset]
    fstp    dword [loading_x_off]
    fild    dword [g_res_UIw]                 ; x scale = UIw/640
    mov     dword [g_res_tmp], 640
    fidiv   dword [g_res_tmp]
    fstp    dword [scale_x]
    ; glyph UV inset : per axis from the UI scale s (UIw/640, H/480):
    ;   s > 1 (magnified): 0.5 - 0.15/s  (0.4 @1.5 = the v1 value)
    ;   s < 1 (ANA x 0.75 squeeze): 0.45 (bilinear phase picks the next glyph)
    ;   multisample MSAA (0x1000 types) shades once per pixel - no extra
    ;   magnification - but D3D shifts the pixel centre by half a pixel on the
    ;   AA back buffer (0x183DB0) -> at least 0.45 on both axes.
    fld     dword [scale_x]
    mov     ecx, 4                            ; supersample x factor
    call    .ssf
    mov     edi, g_uv_inset_u
    call    .inset
    fld     dword [scale_factor]
    xor     ecx, ecx                          ; ... y factor
    call    .ssf
    mov     edi, g_uv_inset_v
    call    .inset
    mov     eax, [g_res_ms]
    test    eax, 0x1000
    jz      .noms
    mov     ecx, eax
    shr     ecx, 4
    and     ecx, 0xF
    and     eax, 0xF
    imul    eax, ecx
    cmp     eax, 1
    jbe     .noms
    mov     eax, [k_0_45]
    cmp     eax, [g_uv_inset_u]               ; positive floats compare as ints
    jbe     .msv
    mov     [g_uv_inset_u], eax
.msv:
    cmp     eax, [g_uv_inset_v]
    jbe     .noms
    mov     [g_uv_inset_v], eax
.noms:
    mov     eax, [g_uv_inset_u]
    or      eax, [g_uv_inset_v]
    setnz   al
    movzx   eax, al
    mov     [g_uv_inset_on], eax
    popad
    ret
.ssf:                                         ; st0 *= supersample factor (CL = shift)
    mov     eax, [g_res_ms]
    test    eax, 0x2000
    jz      .ssx
    shr     eax, cl
    and     eax, 0xF
    cmp     eax, 1
    jbe     .ssx
    mov     [g_res_tmp], eax
    fimul   dword [g_res_tmp]
.ssx:ret
.inset:                                       ; st0 = s -> [edi]
    fld     dword [k_1_01]
    fcomip  st0, st1
    jb      .ins
    fld     dword [k_0_99]
    fcomip  st0, st1
    jbe     .one
    fstp    st0                               ; s < 0.99: minified
    mov     eax, [k_0_45]
    mov     [edi], eax
    ret
.one:
    fstp    st0
    mov     dword [edi], 0
    ret
.ins:
    fdivr   dword [k_0_15]                    ; 0.15/s
    fsubr   dword [k_0_5]                     ; 0.5 - 0.15/s
    fstp    dword [edi]
    ret

ALIGN 4
    FR_GUARD_BEGIN viewport_phys
viewport_phys:  dd 0, 0, 1280, 720, 0, 0x3F800000
    FR_GUARD_END viewport_phys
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
    FR_GUARD_BEGIN ms_types
ms_types:       dd 0, 0x1021, 0x1022, 0x1121, 0x1222, 0x2012, 0x2021, 0x2022, 0x2222, 0
    FR_GUARD_END ms_types
    FR_GUARD_BEGIN ms_samples
ms_samples:     db 1, 2, 4, 2, 4, 2, 2, 4, 4, 1
    FR_GUARD_END ms_samples
    FR_GUARD_BEGIN ms_ss
ms_ss:          db 0, 0, 0, 0, 0, 1, 1, 1, 1, 0  ; supersample types (direct modes only, see aa_ok)
    FR_GUARD_END ms_ss
MS_IDX_COUNT equ 10
SEAM_RETIRED_IDX equ 10                     ; Reserved SEAM ADAPTIVE compatibility setting: an ini
                                            ; value 10 loads as SEAM_IDX (ini_load, 60_debug_tools.asm); a new AA type takes 11 (fill 10 in the tables)
SEAM_IDX   equ 9                            ; post-AA SEAM (src/seam.c), not a D3D type
ALIGN 4

; ---------------------------------------------------------------------------
; aa_ok : EAX = AA index (ms_types), EBX = effective mode (res_modes row) -> EAX = 1 if res_compute keeps
; that AA type in that mode, 0 if it would clamp it. The same rules as res_compute above: 1080-class physical
; height has no D3D AA (SEAM is valid there, ); supersample types only in the direct (non-IR) modes.
; Used by the menu to skip invalid entries. Preserves everything else.
; ---------------------------------------------------------------------------
aa_ok:
    push    ecx
    test    eax, eax
    jz      .y
    cmp     eax, MS_IDX_COUNT
    jae     .n
    cmp     eax, SEAM_IDX                   ; every mode, 1080I included
    je      .y
    imul    ecx, ebx, RM_SIZE
    cmp     dword [res_modes + ecx + 4], 1080
    jae     .n
    cmp     byte [ms_ss + eax], 0
    je      .y
    cmp     dword [res_modes + ecx + 28], 0   ; IR (hybrid / dynamic upscale)
    jne     .n
.y: mov     eax, 1
    pop     ecx
    ret
.n: xor     eax, eax
    pop     ecx
    ret

; ---------------------------------------------------------------------------
; res_site_value: EBX = kind, ESI = record orig bytes, EDI = dest buffer
;   writes the value for the current g_res_* into [EDI] (len per kind)
; ---------------------------------------------------------------------------
res_site_value:
    push    eax
    push    ecx
    push    edx
    mov     eax, [g_res_W]
    mov     edx, [g_res_H]
    cmp     ebx, RK_HW32
    jne     .k3
    shr     eax, 1
    mov     [edi], eax
    jmp     .x
.k3:cmp     ebx, RK_HH32
    jne     .k4
    shr     edx, 1
    mov     [edi], edx
    jmp     .x
.k4:cmp     ebx, RK_W16
    jne     .k5
    mov     [edi], ax
    jmp     .x
.k5:cmp     ebx, RK_H16
    jne     .k6
    mov     [edi], dx
    jmp     .x
.k6:cmp     ebx, RK_DESC
    jne     .k7
    ; (pitch/64-1)<<24 | (H-1)<<12 | (W-1) ; pitch = physW*4 (frame buffer)
    lea     ecx, [eax - 1]
    dec     edx
    shl     edx, 12
    or      ecx, edx
    mov     eax, [g_res_pitchW]
    shr     eax, 4                    ; pitchW*4/64
    dec     eax
    shl     eax, 24
    or      ecx, eax
    mov     [edi], ecx
    jmp     .x
.k7:cmp     ebx, RK_FHW
    jne     .k8
    shr     eax, 1
    mov     [g_res_tmp], eax
    fild    dword [g_res_tmp]
    fstp    dword [edi]
    jmp     .x
.k8:cmp     ebx, RK_FHH
    jne     .k9
    shr     edx, 1
    mov     [g_res_tmp], edx
    fild    dword [g_res_tmp]
    fstp    dword [edi]
    jmp     .x
.k9:cmp     ebx, RK_FINVW
    jne     .k10
    fld1
    fidiv   dword [g_res_W]
    fstp    dword [edi]
    jmp     .x
.k10:
    cmp     ebx, RK_FINVH
    jne     .k11
    fld1
    fidiv   dword [g_res_H]
    fstp    dword [edi]
    jmp     .x
.k11:
    cmp     ebx, RK_F4W
    jne     .k12
    mov     dword [g_res_tmp], 4
    fild    dword [g_res_tmp]
    fidiv   dword [g_res_W]
    fstp    dword [edi]
    jmp     .x
.k12:
    cmp     ebx, RK_FN12W                 ; -(1 + 2/W)
    jne     .k13
    mov     dword [g_res_tmp], 2
    fild    dword [g_res_tmp]
    fidiv   dword [g_res_W]
    fld1
    faddp   st1, st0
    fchs
    fstp    dword [edi]
    jmp     .x
.k13:
    cmp     ebx, RK_FN4H                  ; -4/H
    jne     .k14
    mov     dword [g_res_tmp], 4
    fild    dword [g_res_tmp]
    fidiv   dword [g_res_H]
    fchs
    fstp    dword [edi]
    jmp     .x
.k14:
    cmp     ebx, RK_F12H                  ; 1 + 2/H
    jne     .k15
    mov     dword [g_res_tmp], 2
    fild    dword [g_res_tmp]
    fidiv   dword [g_res_H]
    fld1
    faddp   st1, st0
    fstp    dword [edi]
    jmp     .x
.k15:
    cmp     ebx, RK_CODE2CE
    jne     .x
    mov     byte [edi + 0], 0xBB          ; mov ebx, xoff
    mov     eax, [g_res_xoff]
    mov     [edi + 1], eax
    mov     byte [edi + 5], 0xBF          ; mov edi, xoff+UIw
    add     eax, [g_res_UIw]
    mov     [edi + 6], eax
    mov     word [edi + 10], 0xED31       ; xor ebp, ebp
    mov     byte [edi + 12], 0xB8         ; mov eax, H
    mov     eax, [g_res_H]
    mov     [edi + 13], eax
    mov     word [edi + 17], 0x63EB       ; jmp +0x63 (-> 0x2CEBA)
.x: pop     edx
    pop     ecx
    pop     eax
    ret

; ---------------------------------------------------------------------------
; res_apply_sites: write every site for the current mode (WP must be off).
;   EAX != 0 -> verify stock/expected bytes first (boot), count mismatches
; ---------------------------------------------------------------------------
res_apply_sites:
    pushad
    mov     ebp, eax                      ; verify flag
    mov     esi, res_site_table
.next:
    mov     edx, [esi]                    ; target
    test    edx, edx
    jz      .done
    movzx   ebx, byte [esi + 4]           ; kind
    movzx   ecx, byte [esi + 5]           ; len
    add     esi, 6                        ; -> stock bytes
    test    ebp, ebp
    jz      .nover
    push    esi
    push    ecx
    mov     edi, edx
    repe    cmpsb
    pop     ecx
    pop     esi
    je      .nover
    inc     dword [g_res_site_mismatch]
    jmp     .adv                          ; leave unknown bytes alone
.nover:
    cmp     ebx, RK_FIXANA
    jne     .notana
    cmp     dword [g_ana], 0
    je      .stock
    push    esi
    push    ecx
    lea     esi, [esi + ecx]
    mov     edi, edx
    rep     movsb
    pop     ecx
    pop     esi
    jmp     .adv
.notana:
    cmp     byte [g_hd], 0
    jne     .hd
.stock:
    ; stock
    push    esi
    push    ecx
    mov     edi, edx
    rep     movsb
    pop     ecx
    pop     esi
    jmp     .adv
.hd:cmp     ebx, RK_FIX
    jne     .calc
    push    esi
    push    ecx
    lea     esi, [esi + ecx]
    mov     edi, edx
    rep     movsb
    pop     ecx
    pop     esi
    jmp     .adv
.calc:
    push    esi
    mov     edi, edx
    call    res_site_value
    pop     esi
.adv:
    add     esi, ecx
    cmp     ebx, RK_FIX
    je      .skipnew
    cmp     ebx, RK_FIXANA
    jne     .next
.skipnew:
    add     esi, ecx                      ; skip hd/ana bytes
    jmp     .next
.done:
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
    call    res_compute
    mov     eax, 1
    call    res_apply_sites
    pop     eax
    mov     cr0, eax
    popfd
    popad
    ret

; ---------------------------------------------------------------------------
; requests
; ---------------------------------------------------------------------------
; res_request_for_map: pick MENU/SP/MP setting by current map type -> pending
res_request_for_map:
    cmp     dword [g_loading_override], 0
    je      .go
    mov     dword [g_loading_req], 1      ; apply when the loading screen ends
    ret
.go:
    pushad
    movzx   ecx, byte [set_res_sp]
    movzx   edx, byte [set_msaa_sp]
    mov     bh, [set_vsync_sp]            ; vsync per map type (governor triple buffering always)
    mov     ax, [MAP_TYPE_ADDR]
    cmp     ax, 1
    jne     .notmp
    movzx   ecx, byte [set_res_mp]
    movzx   edx, byte [set_msaa_mp]
    mov     bh, [set_vsync_mp]
.notmp:
    cmp     ax, 2
    jne     .notui
    movzx   ecx, byte [set_res_menu]
    movzx   edx, byte [set_msaa_menu]
    mov     bh, [set_vsync_menu]
.notui:
    mov     [set_vsync], bh
    push    eax
    mov     al, [set_fps_sp]              ; frame rate target per map type
    cmp     word [MAP_TYPE_ADDR], 1
    jne     .f1
    mov     al, [set_fps_mp]
.f1:cmp     word [MAP_TYPE_ADDR], 2
    jne     .f2
    mov     al, [set_fps_menu]
.f2:mov     [set_fps], al
    ; TEXTURE FILTER per map type
    mov     al, [set_texf_sp]
    cmp     word [MAP_TYPE_ADDR], 1
    jne     .t1
    mov     al, [set_texf_mp]
.t1:cmp     word [MAP_TYPE_ADDR], 2
    jne     .t2
    mov     al, [set_texf_menu]
.t2:mov     [set_texfilt], al
    pop     eax
    mov     [g_req_msaa], edx
    cmp     ecx, RES_MODE_COUNT
    jb      .ok
    mov     ecx, RES_BOOT_MODE
.ok:imul    ecx, ecx, RM_SIZE
    mov     ebx, [res_modes + ecx + 16]   ; effective (implemented) mode
    call    dyn_request                   ; SP/MP dynamic resolution overrides
    ; HDTV pack: if the dashboard has this HD mode disabled, force the bit in
    ; D3D's cached caps (RAM only) so SetVideoMode finds the AV mode.
    call    D3D_GETDISPCAPS
    mov     [g_res_caps], eax
    cmp     al, 4
    jne     .set
    imul    ecx, ebx, RM_SIZE
    mov     edx, [res_modes + ecx + 32]
    test    eax, edx
    jnz     .set
    or      [D3D_CAPS_CACHE], edx
    inc     dword [g_res_forced]
.set:
    mov     [g_res_pending], ebx
    movzx   edx, word [MAP_TYPE_ADDR]
    mov     ecx, ebx
    mov     eax, BC_MAPLOAD
    call    bc_add
    popad
    ret
g_ir_flip:       db 1                     ; governor IR modes without MSAA present by flip (see res_compute)
ALIGN 4
g_res_caps:      dd 0
g_res_msidx:     dd 0
ALIGN 4
g_force_plain:   dd 0                     ; loading override: 720P, no MSAA, no TB
g_req_msaa:      dd 0
g_res_fallbacks: dd 0

; AA/backbuffer-copy quad builder hook (3 CALL sites in Present's AA path).
; FUN_185100(push, sx, sy, rect) stdcall: writes a 3-vertex quad {pos,tex}
; at push+0x18..0x23 dwords and returns push+0x26*4. In IR modes the texcoords
; are scaled by logical/physical -> the copy stretches the logical region
; to the whole front buffer (= SetBackBufferScale of later XDKs).
aa_copy_hook:
    HOOK_ENTER aa_copy_hook
    pop     dword [aa_copy_ret]
    mov     eax, [esp]
    mov     [aa_copy_p1], eax
    cmp     byte [g_aa1x_pres], 0         ; governor source = the 1x composite: factors 1, no texcoord scaling
    je      .n1
    mov     dword [esp + 4], 1
    mov     dword [esp + 8], 1
    call    D3D_AA_QUAD
    jmp     .x
.n1:call    D3D_AA_QUAD
    cmp     dword [g_hd_skip], 0          ; governor hy_direct already filled this front buffer -> empty quad
    je      .nd
    mov     dword [g_hd_skip], 0
    mov     edx, [aa_copy_p1]
    lea     ecx, [edx + 0x26*4]
    cmp     eax, ecx
    jne     .x
    xor     ecx, ecx
    mov     [edx + 0x18*4], ecx           ; all 3 positions = (0,0): no pixels
    mov     [edx + 0x19*4], ecx
    mov     [edx + 0x1C*4], ecx
    mov     [edx + 0x1D*4], ecx
    mov     [edx + 0x20*4], ecx
    mov     [edx + 0x21*4], ecx
    jmp     .x
.nd:
    cmp     dword [g_ir], 0
    je      .x
    mov     edx, [aa_copy_p1]
    lea     ecx, [edx + 0x26*4]
    cmp     eax, ecx
    jne     .x
    fld     dword [g_bbscale_x]
    fld     dword [edx + 0x1A*4]
    fmul    st0, st1
    fstp    dword [edx + 0x1A*4]
    fld     dword [edx + 0x1E*4]
    fmul    st0, st1
    fstp    dword [edx + 0x1E*4]
    fld     dword [edx + 0x22*4]
    fmul    st0, st1
    fstp    dword [edx + 0x22*4]
    fstp    st0
    fld     dword [g_bbscale_y]
    fld     dword [edx + 0x1B*4]
    fmul    st0, st1
    fstp    dword [edx + 0x1B*4]
    fld     dword [edx + 0x1F*4]
    fmul    st0, st1
    fstp    dword [edx + 0x1F*4]
    fld     dword [edx + 0x23*4]
    fmul    st0, st1
    fstp    dword [edx + 0x23*4]
    fstp    st0
.x:
    HOOK_EXIT aa_copy_hook
    jmp [aa_copy_ret]
aa_copy_ret: dd 0
g_ovl_t0:    dd 0
g_ovl_gus:   dd 0                             ; overlay GPU us (sum) / n
g_ovl_gn:    dd 0
    FR_GUARD_BEGIN g_ovl_iss
g_ovl_iss:   db 0, 0, 0, 0
    FR_GUARD_END g_ovl_iss
OVL_SLOT0   equ 0x700  ; report slot registry: 40_gpu_timing.asm
g_ovl_w0:    dd 0
g_ovl_fr:    dd 0
aa_copy_p1:  dd 0

; CreateDevice call hook (0x7FB7A): capture Halo's present parameters
