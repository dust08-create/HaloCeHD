/* i303.c - #303 (#218 B1): the stage split of ip_tick / ip_begin / ip_end, on hardware. TELEM builds only: #included by telem.c before s291.c, whose rows it rides on (same
 * recording window, same Present: the #291 frame close calls i303_row, its zeroing calls i303_zero). The laps are the I3_* macros in src/interp.c (empty without TELEM, which also
 * defines the stage enum and the i3_* arrays); this file is the row buffer and the PMC1 event.
 * Row (I3_REC words, 4 B each, at *i303_buf, one per s291 row): [0] Present counter, then i3_n[I3_N], i3_c[I3_N] (native TSC cycles), i3_m0[I3_N] (PMC0 = L2_LINES_IN),
 * i3_m1[I3_N] (PMC1 = DCU_LINES_IN, L1 data lines in; set to event 0x45 while s291 is armed, back to 0x60 BUS_REQ_OUTSTANDING when disarmed), then i3_x[I3X_N].
 * Cost: off one load + branch per lap site; on, three counter reads and one rdtsc pair per lap (outside every stage). Game thread only. */
#define I3_REC (1u + 4u * I3_N + I3X_N)

u32 *i303_buf;                              /* S9_CAP rows of I3_REC words (extended pool) */

static void i303_zero(void)
{
    u32 i;
    for (i = 0; i < I3_N; i++) { i3_n[i] = 0; i3_c[i] = 0; i3_m0[i] = 0; i3_m1[i] = 0; }
    for (i = 0; i < I3X_N; i++) i3_x[i] = 0;
}
static void i303_pmc1(u32 ev)               /* PerfEvtSel1 (EvtSel0's enable bit serves both counters) */
{
    __asm__ volatile("wrmsr" : : "c"(0x187u), "a"(0x00030000u | ev), "d"(0u));
}
static void i303_row(u32 nf)
{
    u32 *r, i;
    if (!i303_buf) return;
    r = i303_buf + nf * I3_REC;
    r[0] = telem_presents;
    for (i = 0; i < I3_N; i++) { r[1u + i] = i3_n[i]; r[1u + I3_N + i] = i3_c[i]; r[1u + 2u * I3_N + i] = i3_m0[i]; r[1u + 3u * I3_N + i] = i3_m1[i]; }
    for (i = 0; i < I3X_N; i++) r[1u + 4u * I3_N + i] = i3_x[i];
}
