/* pf_cal.h - the boot measurement of the CPU's cycle counter rate (#789, D-arch-264 / D-arch-265 / D-arch-269). Included by pf.c (the console) and compiled on the PC by
 * tools/h7/pf_cal_test.go, which runs THIS file against a simulated clock pair at 733, 1000, 1400 and 2000 MHz. So it is pure: no kernel call, no global, no include;
 * u32 comes from the includer, and so do the clocks and the interrupt switch it uses:
 *   CAL_PM()      the ACPI PM timer, port 0x8008, 3.375 MHz, 24 or 32 bits wide (the loader's clock, loader/probe0/hw.c; it does not depend on the CPU)
 *   CAL_TSC()     the low 32 bits of the CPU's cycle counter, read with the instruction the game's own code reads it with (rdtsc)
 *   CAL_IRQ_OFF() clears the interrupt flag and returns the flags as they were; CAL_IRQ_ON(f) puts the interrupt flag back as it was in f (it never turns it on if it was off)
 * Method: wait for the PM counter to change (so the window starts on a tick edge), wait until 6750 PM ticks (2 ms) have passed, and read the TSC next to each PM read.
 * Both clocks run on wall time, so an interrupt between two PM reads lengthens both and changes nothing. An interrupt BETWEEN a PM read and the TSC read next to it would
 * move one clock and not the other, and the result is kept for the whole session: so each such pair of reads runs with interrupts off (a few instructions, not the window).
 * Cycles per us = TSC delta * 3.375 / PM delta, rounded: (tsc * 27 + pm * 4) / (pm * 8), all in u32 (a 2 ms window at 4 GHz is 8e6 cycles; 8e6 * 27 fits). Error: one PM tick
 * of 6750 (0.015 %), under 1 MHz at 2 GHz. What the counter reads is what is measured; the design also holds when a BIOS treats single rdtsc places differently (profiling.md). */
#ifndef PF_CAL_H
#define PF_CAL_H

#define CAL_PM_MASK  0xFFFFFFu     /* the low 24 bits: a 24-bit and a 32-bit counter both work (every difference is masked) */
#define CAL_WIN      6750u         /* PM ticks of the window: 2 ms */
#define CAL_SPIN     (1u << 14)    /* port reads both waits together may take before the timer counts as stopped (a port read is about 1 us: about 16 ms; the window needs about 2000) */
#define CAL_LO       300u          /* cycles per us accepted: the same bounds as the 1 s measurement in pf_cal_tick */
#define CAL_HI       4000u

/* the cycles per us (an integer, 300..4000), or 0 when a clock did not run or the result is not a CPU; *dt and *dp get the raw deltas (TSC cycles, PM ticks) for the dev readout */
static u32 cal_measure(u32 *dt, u32 *dp)
{
    u32 p0, p, d = 0, t0 = 0, t1 = 0, n, r, f;
    f = CAL_IRQ_OFF(); p0 = CAL_PM() & CAL_PM_MASK; CAL_IRQ_ON(f);
    for (n = 0; n < CAL_SPIN; n++) {
        f = CAL_IRQ_OFF(); p = CAL_PM() & CAL_PM_MASK; t0 = CAL_TSC(); CAL_IRQ_ON(f);   /* one pair: the TSC is read next to the PM value it is paired with */
        if (p != p0) break;
    }
    if (n == CAL_SPIN) return 0;                                  /* the PM timer does not run: the caller keeps its default */
    p0 = p;
    for (; n < CAL_SPIN; n++) {
        f = CAL_IRQ_OFF(); p = CAL_PM() & CAL_PM_MASK; t1 = CAL_TSC(); CAL_IRQ_ON(f);
        d = (p - p0) & CAL_PM_MASK;
        if (d >= CAL_WIN) break;
    }
    t1 -= t0;
    *dt = t1; *dp = d;
    if (n == CAL_SPIN || t1 > 150000000u) return 0;               /* (t1 <= 150 M keeps t1 * 27 under 2^32; a real window is 4 to 8 M) */
    r = (t1 * 27u + d * 4u) / (d * 8u);
    return r >= CAL_LO && r <= CAL_HI ? r : 0;
}

#endif
