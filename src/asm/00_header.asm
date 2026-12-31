; PART 0  HEADER
; Constants and macros used everywhere below.
; ############################################################################

; ============================================================================
; CONSTANTS
; ============================================================================

; Xbox Kernel
%define KERNEL_BASE             0x80010000
%define OCC_HYB                         ; #1206 Slice A: culler hybrid V1 in all flavours (src/occ_hyb.c; occ.c defines the same)
%define ORDINAL_HalWriteSMBusValue      0x32
%define ORDINAL_MmAllocateContiguous    0xA6
%define ORDINAL_HalReturnToFirmware     0x31   ; 49 (v1 misnamed this MmQueryStatistics)
%define ORDINAL_MmQueryStatistics       0xB5   ; 181

; DEVFLAV: the dev-flavours switch (playtest and dev): it gates the dev-cost accounting and the dev overlay lines
%ifdef PLAYTEST
%define DEVFLAV 1
%endif
%ifdef TELEM
%define DEVFLAV 1
%endif

; Memory Expansion

; ---------------------------------------------------------------------------
; PATCH addr, {orig bytes}, {new bytes}
; Table record: dd addr / dw len / db orig[len] / db new[len]. Table ends with
; dd 0. Assembly fails (negative TIMES) if orig/new lengths differ.
; ---------------------------------------------------------------------------
%macro PATCH 3
    dd  %1
    dw  %%new - %%orig
%%orig:
    db  %2
%%new:
    db  %3
    times -((%%new - %%orig) - ($ - %%new)) * ((%%new - %%orig) - ($ - %%new)) db 0
%endmacro

; PATCH_D32 addr, orig_dword, new_dword  (same record format, len 4; lets the
; assembler compute pointers / CALL rel32 to cave labels)
%macro PATCH_D32 3
    dd  %1
    dw  4
    dd  %2
    dd  %3
%endmacro

; DETONLY <one line>: the line exists only in a --det-ctr build (#796; D-arch-259), as DET_ONLY in src/pf.h does for C
%macro DETONLY 1+
%ifdef DETCTR
    %1
%endif
%endmacro


; ---------------------------------------------------------------------------
; Mod options menu: ui.map tag constants (used by PART 2)
; ---------------------------------------------------------------------------
; mod options menu constants (see PART 2)
%define G_TAG_ARRAY             0x39CE24
%define MAP_LOAD_FUNC           0x353B0
%define MAP_LOAD_CALL           0x58DD4
%define EVT_TABLE               0x209030
%define GDI_TABLE               0x208930
; (the tag constants of the injection live in src/ui_inject.c, #412)
%define PRESENT_CALL 0x07EF85
%define PRESENT_CALL2 0x0BC88C
%define BINK_PLAYING  0x2E3190   ; byte: Bink movie active (tested by 0x2CFA0 before drawing; )
%define BINK_HANDLE   0x2E3198   ; dword: Bink handle (0 = none)
%define D3D_AA_QUAD 0x185100
%define CREATEDEVICE_CALL 0x07FB7A
%define D3D_PRESENT 0x185670
%define D3D_CREATEDEVICE 0x184CE0

; Screen Values
%define BOUNDS_640x480          0x028001E0

; Game Addresses
%define g_screen_bounds_0       0x2FC6F4
%define g_screen_bounds_1       0x2FC6F8

; gpu_own.c regions from asm (values = src/gpu_own.c GOR_* / GO_*; the emu_gown.py check of each site's region id was deleted, D-proc-116).
; GOWN_B region / GOWN_E region, classes: every register and EFLAGS kept (gown_ab / gown_ae, 34_msaa_resolve.asm).
GOR_MARK    equ 5
GOR_RESOLVE equ 16
GOR_SHOT    equ 21
GOR_SKY     equ 22
GO_DEFER    equ 0x02
GO_RS       equ 0x04
GO_REPORT   equ 0x08
GO_PB       equ 0x10
GO_PS       equ 0x20
GO_VS       equ 0x40
GO_TEX      equ 0x80
GO_KEEPRT   equ 0x100
GO_COPY     equ GO_DEFER | GO_RS | GO_PS | GO_VS | GO_TEX     ; D3D's AA-copy protocol (save 0x184E50 .. restore 0x184FE0)
%macro GOWN_B 1
    push    %1
    call    gown_ab
%endmacro
%macro GOWN_E 2
    push    %2
    push    %1
    call    gown_ae
%endmacro

; D3D Functions
%define D3D_SetViewport         0x1817F0
%define d3d_draw_textured_quad  0x697C0

; Loading Screen Addresses
%define loading_texture_setup   0x0D4670   ; creates texture + RLE decompress
%define update_loading_screen   0x0D5120   ; called each frame during loading
%define LOADING_WRAPPER_SITE    0x05D30B   ; CALL update_loading_screen
%define D3D_LockRect            0x184BB0   ; D3DTexture_LockRect
%define SWEEP_UV_HELPER         0x0D3EE0   ; sweep texture coordinate helper
%define SWEEP_UV_CONTINUE       0x0D3EE6   ; after displaced 6-byte instruction
%define SetVertexData2f         0x184540   ; D3DDevice_SetVertexData2f

; Game Functions
%define widget_render_all       0x0D35A0
; Stock CRT, confirmed from retail decomp + bytes (docs/modules/stock.md).
; cdecl: void *memmove(void *dst, const void *src, u32 bytes); no FP / mutable globals.
; C mirror: src/game_helpers.h (included by src/helpers.h). Game-thread use only; critical paths keep local copies.
%define STOCK_MEMMOVE           0x0194D0

; Patch Targets
%define PATCH_MEM_HANDLER       0x15674
%define PATCH_ORIG_INIT         0x56960
%define HOOK_WIDGET             0x5D8D0

; Text UV Inset Hook
%define TEXT_GLYPH_CALL         0x5E964

; Cinematic Title Hook (v65j)
%define CINEMATIC_TITLE_HOOK    0x11A868
%define CINEMATIC_TITLE_AFTER   0x11A86F
%define TEXT_RENDER_STRING      0x5EAA0

; Split Screen Divider Patch (v66b)
%define SPLITSCREEN_DIVIDER_PATCH   0xD6A7A

; Element Render Hook (v87)
%define ELEMENT_RENDER_CALL     0xDBE9F
%define HUD_ELEMENT_RENDER      0x0E1830

; Meter/Number Render Hook (v105)
%define METER_RENDER_CALL_1     0xDC011
%define METER_RENDER_CALL_2     0xDC0F0
%define HUD_BITMAP_RENDER       0x0E1A60

; Return Addresses
%define RETURN_WIDGET_HOOK      0x05D8DD



; ############################################################################

; resolution mode index used by the menu and the mode table (30)
%define RES_BOOT_MODE 3           ; 720P
; ui_opts.c / ini layout constants + settings-byte aliases (src/ui_opts.c owns the data; retired 20_menu.asm kept these, #55 Wave 1)
%define MOD_OPT_COUNT  25         ; ui_opts.c UI_OPT_COUNT - 1 (ini-persisted rows)
%define OPT_SZ         20         ; sizeof(struct ui_opt)
%define AA_LIST_ID     2          ; mod_lists index of list_msaa
mod_lists       equ OCC_mod_lists
mod_options     equ OCC_mod_options
g_ip_en         equ OCC_g_ip_en
st_lv           equ OCC_pf_ov_lv
set_shot        equ OCC_set_shot
set_pstats      equ OCC_set_pstats
set_fps         equ OCC_set_fps
set_vsync       equ OCC_set_vsync
g_ui_scratch    equ OCC_g_ui_scratch
g_ui_bump       equ OCC_g_ui_bump

; task 215: the owner's shadow-batch pad switch + label (src/shd_batch.c shb_tick): OWNER-TEST builds only (review t215 F6: h7 build
; --owner-test, a dev flavour; normal playtest / dev builds keep BACK+RIGHT / BACK+LEFT); never in release (refused here and in C)
%ifdef OWNERTEST
%ifdef TELEM
%define SHB_DEV 1
%elifdef PLAYTEST
%define SHB_DEV 1
%else
%error "OWNERTEST (h7 build --owner-test) needs --playtest or --dev: never in release"
%endif
%endif
; integer-only C scopes; named slots are emitted once in 80_data.
; These game-thread asm sites are nonrecursive. DPC sites use C stack scopes.
%define DEV_SITES 0
%macro DEV_BEGIN 1
%ifdef DEVFLAV
    %xdefine DEV_SITES DEV_SITES, %1
    pushfd
    pushad
    cld
    push dword %1
    call OCC_dev_begin
    add esp, 4
    popad
    popfd
%endif
%endmacro
%macro DEV_END 1
%ifdef DEVFLAV
    pushfd
    pushad
    cld
    push dword %1
    call OCC_dev_end
    add esp, 4
    popad
    popfd
%endif
%endmacro

; the TSC read of a metered region's start / end (asm twin of helpers.h rt_tsc): TELEM first a slow-down
; region point (62_telem slow_rpt: all registers and EFLAGS kept). Never for waits or dev scopes.
%macro RT_RDTSC 0
%ifdef TELEM
    call    slow_rpt
%endif
    rdtsc
%endmacro

; A real wait can be interrupted by a measured dev DPC. Its wall interval then
; includes that dev CPU, already booked by dev_end: remove it from the wait.
%macro DEV_WAIT_BEGIN 1
%ifdef DEVFLAV
    %xdefine DEV_SITES DEV_SITES, %1
    push eax
    mov eax, [OCC_dev_total]
    mov [%1], eax
    pop eax
%endif
%endmacro
%macro DEV_WAIT_END 1
%ifdef DEVFLAV
    push edx
    mov edx, [OCC_dev_total]
    sub edx, [%1]
    sub eax, edx
    jae %%ok
    xor eax, eax
%%ok:
    pop edx
%endif
%endmacro
