/* dev/hit.c - one-shot entry probes for changed functions (#964 slice 1, dev only).
 *
 * Included from src/occ.c under TELEM; the guard below keeps release and playtest at
 * 0 bytes even if the include ever moves. Before boot, xbx arms a dev .xbe offline:
 * the first 5 bytes of each listed function become `call dv_hit_stub` (0xE8 rel32)
 * and the original bytes are written into dv_hit below. The first entry to such a
 * function marks it hit, restores its 5 bytes and re-enters it; every later call
 * runs the original code untouched. After the run xbx peeks dv_hit by symbol.
 *
 * dv_hit is filled in the file, never on the console, so there is no insert path
 * and no hash table: the scan in dv_hit_fire runs once per function per boot.
 * The stub preserves every general register and the flags (a probed function may
 * read CF from its caller, or take regparm/fastcall arguments), and cli covers
 * the lookup and restore on the single-core console; popfl puts IF back. The ret
 * into the rewritten bytes is the jump the CPU requires after self-modifying code.
 * HOSTTEST drops the cli so the real stub can run in a 32-bit user-mode host test
 * (tools/hosttest/hit_test.go); nothing else differs.
 *
 * Types u8/u16/u32 come from src/occ.c, as with the other dev includes. */
#ifdef TELEM

#define DV_HIT_N 160

/* 12 bytes; va/o4/o1 are written by xbx, hit is set on the console. The layout is
 * the contract with xbx (slice 2), so pin it here rather than by convention.
 * Non-zero pad on the last slot keeps dv_hit in .data (not NOLOAD .bss, #988) and
 * stops .cave RawSize zero-tail trimming (#843) from cutting it out of the file. */
struct dv_hit_ent { u32 va, o4; u8 o1, hit; u16 pad; };
struct { u32 n; struct dv_hit_ent e[DV_HIT_N]; } dv_hit __attribute__((used)) = {
	.e = { [DV_HIT_N - 1] = { .pad = 1 } },
};
_Static_assert(sizeof(struct dv_hit_ent) == 12, "dv_hit_ent layout");
_Static_assert(__builtin_offsetof(struct dv_hit_ent, hit) == 9, "dv_hit_ent hit offset");
_Static_assert(sizeof(dv_hit) == 4 + DV_HIT_N * 12, "dv_hit size");

void dv_hit_stub(void);

/* Integer-only (no x87/MMX/SSE state to save) and small: the target/optimize
 * attributes are on this function only, so the rest of the unity TU keeps its
 * own code generation. regparm(1): va arrives in eax from the stub. An unknown
 * va restores nothing; arming is xbx's side of the contract, and a site with no
 * table entry cannot be repaired from here. */
__attribute__((used, regparm(1), target("no-sse,no-mmx"), optimize("Os")))
void dv_hit_fire(u32 va)
{
	for (u32 i = 0; i < dv_hit.n; i++) {
		struct dv_hit_ent *p = &dv_hit.e[i];
		if (p->va != va)
			continue;
		*(volatile u32 *)va = p->o4;
		((volatile u8 *)va)[4] = p->o1;
		p->hit = 1;
		return;
	}
}

/* Entry: the return address on the stack is va + 5 (the call xbx planted).
 * pushfl + pushal move it to 36(%esp); rewrite it to va, restore the bytes,
 * put every register and flag back, and ret into the original entry. */
__asm__(".text\n"
	".globl dv_hit_stub\n"
	"dv_hit_stub:\n"
	"\tpushfl\n"
#ifndef HOSTTEST
	"\tcli\n"
#endif
	"\tcld\n"
	"\tpushal\n"
	"\tmovl 36(%esp),%eax\n"
	"\tsubl $5,%eax\n"
	"\tmovl %eax,36(%esp)\n"
	"\tcall dv_hit_fire\n"
	"\tpopal\n"
	"\tpopfl\n"
	"\tret\n");

#endif /* TELEM */
