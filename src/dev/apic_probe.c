/* apic_probe.c - #599 (#593 S5a): READ-ONLY probe of the local APIC / NMI facts for the NMI watchdog. TELEM builds only (telem / study / ptagent); the release has none of it (0 B).
 * Once (ap_run, from disk_sim.c dk_tick) it fills the globals below; read them with hw.py peek (docs/modules/crash.md). No wrmsr, no APIC MMIO, no IDT write. */
u32 ap_done, ap_cpuid1_eax, ap_cpuid1_edx, ap_msr1b_lo, ap_msr1b_hi, ap_msrfe_lo, ap_msrfe_hi, ap_msr2ff_lo, ap_msr2ff_hi, ap_msr186;
u32 ap_idt2_lo, ap_idt2_hi, ap_idt_base, ap_idt_lim;   /* IDT[2] gate (8 B) and the sidt result; ap_done bits: 1 CPUID, 2 IDT, 4 MSR 0x1B, 8 MTRR MSRs, 16 MSR 0x186 */

static inline u32 ap_rd(u32 msr, u32 *hi) { u32 lo, h; __asm__ volatile("rdmsr" : "=a"(lo), "=d"(h) : "c"(msr)); *hi = h; return lo; }
void ap_run(void)
{
    u32 a, b, c, d, hi, ok = 0;
    struct { u16 lim; u32 base; } __attribute__((packed)) r;
    if (ap_done) return;
    __asm__ volatile("cpuid" : "=a"(a), "=b"(b), "=c"(c), "=d"(d) : "a"(1u));
    ap_cpuid1_eax = a; ap_cpuid1_edx = d; ok |= 1u;
    __asm__ volatile("sidt %0" : "=m"(r));
    ap_idt_base = r.base; ap_idt_lim = r.lim; ok |= 2u;
    if (r.base && r.lim >= 23u) { const u32 *g = (const u32 *)(r.base + 16u); ap_idt2_lo = g[0]; ap_idt2_hi = g[1]; }
    if ((d & 0x20u) && (d & 0x200u)) { ap_msr1b_lo = ap_rd(0x1Bu, &hi); ap_msr1b_hi = hi; ok |= 4u; }   /* MSR (bit 5) and APIC (bit 9) */
    if ((d & 0x20u) && (d & 0x1000u)) {                                                                   /* MSR and MTRR (bit 12) */
        ap_msrfe_lo = ap_rd(0xFEu, &hi); ap_msrfe_hi = hi; ap_msr2ff_lo = ap_rd(0x2FFu, &hi); ap_msr2ff_hi = hi; ok |= 8u;
    }
    if (d & 0x20u) { ap_msr186 = ap_rd(0x186u, &hi); ok |= 16u; }
    ap_done = ok | 0x80000000u;
}
