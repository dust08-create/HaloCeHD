/* dev/cov_pc.c - dev-only branch coverage sink for -fsanitize-coverage=trace-pc
 * (#1099 slice 2a, dev only).
 *
 * tools/h7 compiles this file as its own object (never instrumented itself) and
 * links it only when a dev build asks for branch coverage (--cov-branch /
 * --cov-files); it passes -fsanitize-coverage=trace-pc -g1 -DDEV_COV_BRANCH to
 * the targeted objects only. Release and playtest never define DEV_COV_BRANCH
 * and never link this object, so they stay 0 B. The guard below also keeps the
 * file empty if it is ever included from src/occ.c in a non-coverage build.
 *
 * GCC emits a 5-byte `call __sanitizer_cov_trace_pc` (E8 rel32) at every
 * basic-block entry of an instrumented object. The stub records the call site
 * (return address - 5) in dv_cov_tbl and rewrites those 5 bytes to NOPs, so
 * each site fires at most once per boot: append is O(1), no dedup scan, and
 * the steady-state cost after warm-up is five 1-byte NOPs. After the run xbx
 * peeks dv_cov_tbl by symbol and resolves the PCs against occ.elf (-g1 line
 * tables; DWARF is not loaded into the cave) with addr2line.
 *
 * dv_cov_tbl is 16,392 B of .bss (NOLOAD): 0 B in occ.bin, zero-filled by the
 * cave loader over [RawSize, VirtualSize) and bounded by _occ_bss_end like
 * every other .bss resident. xbx peeks live RAM, so unlike dv_hit (filled in
 * the file by xbx) it needs no .data sentinel.
 *
 * The stub preserves every general register and the flags (an instrumented
 * block may read CF from its predecessor, or take regparm/fastcall arguments),
 * and cli covers the record+patch on the single-core console; popfl puts IF
 * back. HOSTTEST drops the cli so the real stub can run in a 32-bit user-mode
 * host test, mirroring src/dev/hit.c.
 *
 * Self-contained on purpose: no occ.c types, so the separate-object build and
 * a unity include both work. */
#ifdef DEV_COV_BRANCH

#define DV_COV_N 4096

/* Layout is the contract with xbx (cmd_bench.go): n, overflow, then n PCs. */
struct dv_cov_tbl {
	unsigned int n;
	unsigned int overflow;
	unsigned int pcs[DV_COV_N];
};
struct dv_cov_tbl dv_cov_tbl __attribute__((used));
_Static_assert(sizeof(unsigned int) == 4, "dv_cov_tbl word size");
_Static_assert(sizeof(struct dv_cov_tbl) == 8 + DV_COV_N * 4, "dv_cov_tbl size");
_Static_assert(__builtin_offsetof(struct dv_cov_tbl, pcs) == 8, "dv_cov_tbl pcs offset");

/* Integer-only (no x87/MMX/SSE state to save) and small, like dv_hit_fire.
 * regparm(1): pc arrives in eax from the stub. The call site is disarmed
 * before recording, and only a verified E8 is ever rewritten: a site that is
 * not a direct call is left untouched and unrecorded, so it can neither be
 * corrupted nor fill the table with duplicates. On overflow the site is
 * still disarmed (no repeated cost) and overflow counts the dropped site. */
#if defined(__i386__)
__attribute__((used, regparm(1), target("no-sse,no-mmx"), optimize("Os")))
#else
__attribute__((used, optimize("Os")))
#endif
void dv_cov_record(unsigned int pc)
{
	volatile unsigned char *site = (volatile unsigned char *)(unsigned long)pc;
	if (site[0] != 0xE8)
		return;
	site[0] = 0x90;
	site[1] = 0x90;
	site[2] = 0x90;
	site[3] = 0x90;
	site[4] = 0x90;
#if defined(__i386__) && !defined(HOSTTEST)
	/* #1499: serialize Pentium III prefetch/I-cache after self-modifying 5-byte NOP patch. */
	{
		unsigned int a = 0u, b, c, d;
		__asm__ volatile("cpuid" : "+a"(a), "=b"(b), "=c"(c), "=d"(d) :: "memory");
	}
#endif
	if (dv_cov_tbl.n < DV_COV_N)
		dv_cov_tbl.pcs[dv_cov_tbl.n++] = pc;
	else
		dv_cov_tbl.overflow++;
}

#if defined(__i386__)
/* Entry: the return address on the stack is pc + 5 (the call GCC planted).
 * pushfl + pushal move it to 36(%esp); the return address itself is left
 * alone, so ret resumes at the instruction after the (now NOP) call. */
__asm__(".text\n"
	".globl __sanitizer_cov_trace_pc\n"
	"__sanitizer_cov_trace_pc:\n"
	"\tpushfl\n"
#ifndef HOSTTEST
	"\tcli\n"
#endif
	"\tcld\n"
	"\tpushal\n"
	"\tmovl 36(%esp),%eax\n"
	"\tsubl $5,%eax\n"
	"\tcall dv_cov_record\n"
	"\tpopal\n"
	"\tpopfl\n"
	"\tret\n");
#else
/* Host-only fallback (64-bit test builds): same record+disarm semantics
 * without the register-preserving stub. Never compiled for the console. */
__attribute__((used))
void __sanitizer_cov_trace_pc(void)
{
	dv_cov_record((unsigned int)(unsigned long)__builtin_return_address(0) - 5u);
}
#endif

#endif /* DEV_COV_BRANCH */
