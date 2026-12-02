/* scall.c - #286 (#260 slice 2e): a dev-only, poke-driven call of the level-script commands the PC cannot otherwise reach: switch_bsp and a device's position.
 * TELEM builds only (telem / study / ptagent): #included at the end of psub.c (itself included by telem.c); release and playtest have none of it. No new asm: the engine functions are
 * called from inline asm (custom ABI, SI = argument) like camo.c calls 0x109A80, and the bytes of the game are never patched.
 *
 * PC: poke sc_arg (and sc_val, a float's bits), then poke sc_cmd; telem_net_tick (game thread, once per Present, between ticks) consumes it (sc_cmd back to 0) and
 * runs the call; peek sc_state (0 = never, 1 = done, 0xE000000n = refused with nothing called) and the result words.
 *   sc_cmd 1  switch_bsp: SI = bsp index sc_arg -> structure_bsp_switch 0x58CD0 (what the HS wrapper switch_bsp 0xF2F70 calls with the script's argument).
 *             Same index = early return (AL 0). sc_res = AL, sc_bsp = the index afterwards (word 0x1F845C).
 *   sc_cmd 2  device_set_position_immediate: sc_arg = the device's OBJECT index (low 16 bits of its handle: machine 7, control 8, light fixture 9), sc_val = position
 *             (float 0..1). The group is the word at device +0x1B4 (as the HS wrappers 0xF0B50 / 0xF3990 read it); SI = group -> 0x117A80 (stdcall(float), ret 4):
 *             writes the group's value [[0x2FAB28]+0x34 + 8 * group + 4] and puts it on every device of the group (+0x1B8).
 *   sc_cmd 3  device_set_position (the same, by the device's own motion): 0x118280, SI = group, stdcall(float), AL = result.
 *   sc_cmd 4 / 5  as 2 / 3 with sc_arg = the GROUP index (no device lookup; the group must be below the group array's max count).
 * Results: sc_tick (the game tick of the last call), sc_grp (s16, the group used), sc_gval (the group's value bits after the call), sc_res (AL), sc_cyc (RDTSC cycles of the call), sc_n (calls made).
 * A bsp switch is synchronous (structure_bsp_load spins on the disk read); nothing here touches the GPU and nothing allocates. Outside a level (no objects array) a
 * request is refused with 0xE4. Addresses: re/names.tsv (structure_bsp_switch, structure_bsp_index_current, device_group_set_position_immediate / _set_position,
 * device_groups, object_header_data), re/hs_functions.tsv (switch_bsp 0F2F70, device_set_position 0F3990, _immediate 0F0B50); recipe docs/modules/dev.md. */
#define SC_OBJECTS 0x2FC6ACu               /* object_header_data pointer: +0x20 s16 max, +0x34 elements, 12 B each: +0 salt, +3 type, +8 object */
#define SC_DGROUPS 0x2FAB28u               /* device group data array pointer: elements at +0x34, 8 B each, value (f32) at +4 */
#define SC_BSPCUR  0x1F845Cu               /* structure_bsp_index_current (s16) */
#define SC_BSPFN   0x58CD0u                /* custom ABI: SI = bsp index; AL = 1 when it switched */
#define SC_GRPIMM  0x117A80u               /* SI = device group, stdcall(float), ret 4 */
#define SC_GRPSET  0x118280u               /* SI = device group, stdcall(float), ret 4, AL */
#define SC_DEVGRP  0x1B4u                  /* device object: s16 position group */

u32 sc_cmd, sc_arg, sc_val, sc_state, sc_res, sc_gval, sc_cyc, sc_n, sc_tick;   /* sc_tick = the game tick the last call ran in (game time +0xC, psub.c PS_GTIME) */
s32 sc_grp = -1, sc_bsp = -1;

/* fn with ESI = si and, when fl_on, one stack argument fl (the callee pops it: ret 4); returns EAX. pushal / popal keep every register the callee may change. */
static u32 sc_call(u32 fn, u32 si, u32 fl, u32 fl_on)
{
    volatile u32 r = 0;
    __asm__ volatile("pushal\n\t"
                     "movl %%eax, %%esi\n\t"
                     "testl %%ebx, %%ebx\n\t"
                     "jz 1f\n\t"
                     "pushl %%edi\n"
                     "1:\n\t"
                     "call *%%ecx\n\t"
                     "movl 20(%%esp), %%edx\n\t"      /* the saved EDX (pushal order: EDI 0, ESI 4, EBP 8, ESP 12, EBX 16, EDX 20) = &r */
                     "movl %%eax, (%%edx)\n\t"
                     "popal"
                     :: "a"(si), "c"(fn), "b"(fl_on), "D"(fl), "d"(&r) : "memory", "cc");
    return r;
}

/* sc_service: telem_net_tick, game thread, once per Present (sc_cmd != 0). Refusals call nothing. */
static void sc_service(void)
{
    u32 cmd = sc_cmd, a = sc_arg, t0, oa, oe, e, ob, g, ga;
    sc_cmd = 0;
    if (cmd < 1u || cmd > 5u) { sc_state = 0xE00000FFu; return; }
    if (cmd == 1u) {
        if (a > 0x7FFFu) { sc_state = 0xE0000001u; return; }
        t0 = rdtsc32(); sc_res = sc_call(SC_BSPFN, a, 0, 0) & 0xFFu; sc_cyc = rdtsc32() - t0;
        sc_bsp = *(volatile s16 *)SC_BSPCUR; sc_tick = *(volatile u32 *)(*(volatile u32 *)PS_GTIME + 0xCu); sc_n++; sc_state = 1; return;
    }
    oa = *(volatile u32 *)SC_OBJECTS; ga = *(volatile u32 *)SC_DGROUPS;
    if (!oa || !ga) { sc_state = 0xE4000000u; return; }
    oe = *(volatile u32 *)(oa + 0x34u);
    if (cmd == 2u || cmd == 3u) {
        if (!oe || a >= (u32)*(volatile u16 *)(oa + 0x20u)) { sc_state = 0xE1000000u; return; }
        e = oe + a * 12u;
        if (!*(volatile u16 *)e || *(volatile u8 *)(e + 3u) < 7u || *(volatile u8 *)(e + 3u) > 9u) { sc_state = 0xE2000000u; return; }
        ob = *(volatile u32 *)(e + 8u);
        if (!ob) { sc_state = 0xE2000001u; return; }
        g = *(volatile u16 *)(ob + SC_DEVGRP);
        if (g == 0xFFFFu) { sc_state = 0xE3000000u; return; }
    } else g = a;
    if (g >= (u32)*(volatile u16 *)(ga + 0x20u)) { sc_state = 0xE3000001u; return; }    /* the data array's max count (+0x20, as for the objects array): never past its elements */
    if ((sc_val & 0x7F800000u) == 0x7F800000u && (sc_val & 0x007FFFFFu)) { sc_state = 0xE5000000u; return; }   /* NaN value */
    ga = *(volatile u32 *)(ga + 0x34u);
    if (!ga) { sc_state = 0xE4000001u; return; }
    sc_grp = (s32)g;
    t0 = rdtsc32();
    sc_res = sc_call((cmd == 2u || cmd == 4u) ? SC_GRPIMM : SC_GRPSET, g, sc_val, 1u) & 0xFFu;
    sc_cyc = rdtsc32() - t0;
    sc_gval = *(volatile u32 *)(ga + g * 8u + 4u); sc_tick = *(volatile u32 *)(*(volatile u32 *)PS_GTIME + 0xCu); sc_n++; sc_state = 1;
}
