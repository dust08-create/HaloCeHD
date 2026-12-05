; PART 0  HEADER
; Constants and macros used everywhere below.
; ############################################################################

; ============================================================================
; CONSTANTS
; ============================================================================

; Xbox Kernel
%define KERNEL_BASE             0x80010000
%ifdef TELEM
%define OCC_HYB                         ; culler hybrid V1 (src/dev/occ_hyb.c; occ.c defines the same for the C module)
%endif
%define ORDINAL_HalWriteSMBusValue      0x32
%define ORDINAL_MmAllocateContiguous    0xA6
%define ORDINAL_HalReturnToFirmware     0x31   ; 49 (v1 misnamed this MmQueryStatistics)
%define ORDINAL_MmQueryStatistics       0xB5   ; 181

; boot guard + hang watchdog (src/dev/hang.c) in the dev flavours only (release: none)
%ifdef PLAYTEST
%define HANGG 1
%endif
%ifdef TELEM
%define HANGG 1
%endif

; Memory Expansion
%define MEM_LIMIT_SIGNATURE     0x00003FDF
%define MEM_LIMIT_PATCHED       0x00007FCF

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


; ---------------------------------------------------------------------------
; Mod options menu: ui.map tag constants (used by PART 2)
; ---------------------------------------------------------------------------
; mod options menu constants (see PART 2)
%define G_TAG_HEADER            0x2DF1C4
%define G_TAG_ARRAY             0x39CE24
%define MAP_LOAD_FUNC           0x353B0
%define MAP_LOAD_CALL           0x58DD4
%define EVT_TABLE               0x209030
%define GDI_TABLE               0x208930
%define UI_TAG_COUNT            983
%define UI_SCRATCH_SIZE         0x30000
%define TAG_SALT                0xF000
%define DEF_SIZE                0x3EC
%define CHILD_SIZE              80
%define EVENT_SIZE              72
%define ROW_Y0                  73
%define ROW_DY                  27

; template tag indices (verified by name at runtime)
%define TI_COLOR_ITEM           0x1CC
%define TI_ADV_SCREEN           0x1B1
%define TI_ADV_MENU             0x1B2
%define TI_ROW                  0x1B5
%define TI_LABEL                0x1B6
%define TI_SPIN                 0x1B8
%define TI_EDIT_LIST            0x190
%define TI_SAVE_ITEM            0x1DC
%define TI_EDIT_OPTS            0x19A
%define TI_EDIT_DESC            0x193
%define TI_ADV_HELP             0x1B3
%define SPIN_L                  (-35)
%define SPIN_R                  85
%define TI_EDIT_SCREEN          0x18C
%define BLUELINE_TAG_ID         0xE35601E0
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
%define g_texture_cache_base    0x2E2D1C

; gpu_own.c regions from asm (values = src/gpu_own.c GOR_* / GO_*; the emu_gown.py check of each site's region id was deleted, D-proc-116).
; GOWN_B region / GOWN_E region, classes: every register and EFLAGS kept (gown_ab / gown_ae, 34_msaa_resolve.asm).
GOR_MARK    equ 5
GOR_RESOLVE equ 16
GOR_HYUP    equ 17
GOR_HYDIR   equ 18
GOR_HYRT    equ 19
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
%define g_loading_texture       0x2E40B8   ; pointer to loading screen texture
%define LOADING_CALL_SITE       0x0D490F   ; CALL loading_texture_setup in ui_rasterizer_init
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

; resolution mode indices used by the menu (20) and the mode table (30)
%define DYN_MODE 6                ; DYNAMIC RESOLUTION row of res_modes
%define RES_BOOT_MODE 3           ; 720P

; only the telem flavour (including study), never playtest+agent.
%ifdef TELEM
%ifndef PTAGENT
%define FLIGHTREC 1
%endif
%endif
; task 215: the owner's shadow-batch pad switch + label (src/shd_batch.c shb_tick): OWNER-TEST builds only (review t215 F6: build.py
; --owner-test, a dev flavour; normal playtest / telem builds keep BACK+RIGHT / BACK+LEFT); never in release (refused here and in C)
%ifdef OWNERTEST
%ifdef TELEM
%define SHB_DEV 1
%elifdef PLAYTEST
%define SHB_DEV 1
%else
%error "OWNERTEST (build.py --owner-test) needs --playtest or --telem: never in release"
%endif
%endif
; Preserve ALL integer registers, EFLAGS (including DF), and the original stack.
; fr_enter / fr_exit are integer-only; no FP state is touched.
%macro HOOK_ENTER 1
%ifdef FLIGHTREC
    pushfd
    pushad
    cld
    push dword %1
    call OCC_fr_enter
    add esp, 4
    popad
    popfd
%endif
%endmacro
%macro HOOK_EXIT 1
%ifdef FLIGHTREC
    pushfd
    pushad
    cld
    push dword %1
    call OCC_fr_exit
    add esp, 4
    popad
    popfd
%endif
%endmacro
; A conditional tail exit preserves the exact original branch in other flavours.
%macro HOOK_TAILCC 3
%ifdef FLIGHTREC
    j%1 %%taken
    jmp %%done
%%taken:
    HOOK_EXIT %3
    jmp %2
%%done:
%else
    j%1 %2
%endif
%endmacro

%macro HOOK_EXIT_CURRENT 0
%ifdef FLIGHTREC
    pushfd
    pushad
    cld
    push dword [OCC_fr_current]
    call OCC_fr_exit
    add esp, 4
    popad
    popfd
%endif
%endmacro

; Keep the original indirect instruction in release / playtest / ptagent.
%macro FR_KCALL 3
%ifdef FLIGHTREC
    %1 OCC_%3
%else
    %1 [%2]
%endif
%endmacro
; Load hooks can run with live integer, SSE and x87 state. Use local FX storage;
; the shared occ_xmm save area is deliberately not used by the recorder.
%macro FR_LOAD 1
%ifdef FLIGHTREC
    pushfd
    pushad
    sub esp, 528
    lea eax, [esp+15]
    and eax, -16
    fxsave [eax]
    push eax
    cld
    push dword %1
    call OCC_fr_load
    add esp, 4
    pop eax
    fxrstor [eax]
    add esp, 528
    popad
    popfd
%endif
%endmacro

%define FR_ASM_GUARDS 0, 0, 0
%macro FR_GUARD_BEGIN 1
%ifdef GUARD
    align 32
    times 7 dd 0
%1 %+ _fr_pre: dd 0xF17ECAFE
%endif
%endmacro
%macro FR_GUARD_END 1
%ifdef GUARD
%1 %+ _fr_post: dd 0xF17ECAFE
    %xdefine FR_ASM_GUARDS FR_ASM_GUARDS, %1 %+ _fr_pre, %1 %+ _fr_post, %1
%endif
%endmacro

; integer-only C scopes; named slots are emitted once in 80_data.
; These game-thread asm sites are nonrecursive. DPC sites use C stack scopes.
%define DEV_SITES 0
%macro DEV_BEGIN 1
%ifdef HANGG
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
%ifdef HANGG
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
%ifdef HANGG
    %xdefine DEV_SITES DEV_SITES, %1
    push eax
    mov eax, [OCC_dev_total]
    mov [%1], eax
    pop eax
%endif
%endmacro
%macro DEV_WAIT_END 1
%ifdef HANGG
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
