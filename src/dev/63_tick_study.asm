; Included by study (TICKSTUDY) builds.
; RDTSC thunks time AI per-actor and object-update steps. src/pf.c times the tick.
; Sites 0x109802/0x109807 are in load-time function 0x109800, outside the tick.
; Preserve EAX/EDX around RDTSC, park the return address and call with the
; caller's stack arguments. tt_tab holds cycles/calls as two dwords per thunk.
%macro TTHUNK 2
%1:
    HOOK_ENTER %1
    DEV_BEGIN %1_dev_pre
    mov     [tt_eax], eax
    mov     [tt_edx], edx
    pop     dword [%1_r]
    rdtsc
    mov     [%1_t], eax
    mov     eax, [tt_eax]
    mov     edx, [tt_edx]
    DEV_END %1_dev_pre
    call    %2
    DEV_BEGIN %1_dev_post
    mov     [tt_eax], eax
    mov     [tt_edx], edx
    rdtsc
    sub     eax, [%1_t]
    add     [tt_tab + 8 * TT_%1], eax
    inc     dword [tt_tab + 8 * TT_%1 + 4]
    mov     eax, [tt_eax]
    mov     edx, [tt_edx]
    DEV_END %1_dev_post
    HOOK_EXIT %1
    jmp     dword [%1_r]
%1_r: dd 0
%1_t: dd 0
%endmacro
TT_ai_actor equ 0
TT_ai_14d340 equ 1
TT_ai_14a500 equ 2
TT_ai_14c260 equ 3
TT_ai_perception equ 4
TT_ai_152a00 equ 5
TT_ai_1560e0 equ 6
TT_ai_14b230 equ 7
TT_ai_14a460 equ 8
TT_ai_164090 equ 9
TT_ai_143240 equ 10
TT_ai_16eae0 equ 11
TT_ai_15abc0 equ 12
TT_ai_15c820 equ 13
TT_ai_15af50 equ 14
TT_ai_15ce90 equ 15
TT_ai_162a90 equ 16
TT_ob_typeupd equ 17
TT_ob_96430 equ 18
TT_ob_90900 equ 19
TT_ob_8bd50 equ 20
TT_ob_8c0f0 equ 21
TT_ob_8c570 equ 22
TTHUNK ai_actor, 0x14E1A0
TTHUNK ai_14d340, 0x14D340
TTHUNK ai_14a500, 0x14A500
TTHUNK ai_14c260, 0x14C260
TTHUNK ai_perception, aip_wrap
TTHUNK ai_152a00, 0x152A00
TTHUNK ai_1560e0, 0x1560E0
TTHUNK ai_14b230, 0x14B230
TTHUNK ai_14a460, 0x14A460
TTHUNK ai_164090, 0x164090
TTHUNK ai_143240, 0x143240
TTHUNK ai_16eae0, 0x16EAE0
TTHUNK ai_15abc0, 0x15ABC0
TTHUNK ai_15c820, 0x15C820
TTHUNK ai_15af50, 0x15AF50
TTHUNK ai_15ce90, 0x15CE90
TTHUNK ai_162a90, 0x162A90
TTHUNK ob_typeupd, tu_wrap
TTHUNK ob_96430, 0x96430
TTHUNK ob_90900, 0x90900
TTHUNK ob_8bd50, 0x8BD50
TTHUNK ob_8c0f0, 0x8C0F0
TTHUNK ob_8c570, 0x8C570
tt_eax: dd 0
tt_edx: dd 0
TT_N equ 23
    FR_GUARD_BEGIN tt_tab
tt_tab: times 2 * TT_N dd 0
    FR_GUARD_END tt_tab
tt_names: db "ai_actor ai_14d340 ai_14a500 ai_14c260 ai_perception ai_152a00 ai_1560e0 ai_14b230 ai_14a460 ai_164090 ai_143240 ai_16eae0 ai_15abc0 ai_15c820 ai_15af50 ai_15ce90 ai_162a90 ob_typeupd ob_96430 ob_90900 ob_8bd50 ob_8c0f0 ob_8c570", 0
; type-update study: 0x90950 (object type update dispatcher, stdcall handle) cycles by type x drawn x far -> OCC_tu_acc
tu_wrap:
    HOOK_ENTER tu_wrap
    rdtsc
    mov     [tu_t0], eax
    push    dword [esp + 4]
    call    0x90950
    DEV_BEGIN tu_dev
    pushad
    rdtsc
    sub     eax, [tu_t0]
    mov     ebx, eax
    call    occ_xsave
    push    ebx
    push    dword [esp + 32 + 4 + 4]
    call    OCC_tu_acc
    add     esp, 8
    call    occ_xrest
    popad
    DEV_END tu_dev
    HOOK_EXIT tu_wrap
    ret     4
tu_t0: dd 0
