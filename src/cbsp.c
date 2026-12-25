/* cbsp.c - governor collision-BSP node tests (culler module; #included by occ.c
 * after gov.c, was src/asm/52_cbsp.asm, #55). The asm file keeps only the two
 * hook stubs: they replay the displaced stock instructions when cbsp_sse is 0
 * and otherwise call here, then jump to the stock exit this returns.
 * Float order and NaN behaviour match the SSE asm exactly (no fast-math in
 * this TU): dp/dv accumulate z, then y, then x, minus d; a NaN endpoint is
 * neither negative nor non-negative, so it takes the one-sided child. */
#pragma GCC push_options
#pragma GCC optimize("Os")              /* hot recursion, but #55 size target first; SSE math unchanged */

typedef u8 (__attribute__((fastcall)) *cbsp_rec_fn)(void *ctx, s32 node, float t0, float t1);
#define CBSP_REC ((cbsp_rec_fn)0x088B80)   /* collision_bsp_test_vector recursion (fastcall ctx, node; t0/t1 on stack) */

static float cbsp_neg(float f) { union { float f; u32 u; } x; x.f = f; x.u ^= 0x80000000u; return x.f; }   /* fchs, no sign-mask rodata */

/* node test for the vector recursion. ctx: +4 bsp (+4 nodes, +0x10 planes),
 * +0x10 point, +0x14 vector, +0x18 result fraction, +0x24 last plane.
 * Returns the stock exit: 0 = 0x88E76 (no hit), 1 = 0x88E27 (near-child hit),
 * 2 = 0x88CDA (far / one-sided child hit). */
u32 __attribute__((fastcall)) cbsp_node_c(u32 *ctx, s32 node, float t0, float t1)
{
    const u32 *bsp = (const u32 *)ctx[1];
    const s32 *nd = (const s32 *)bsp[1] + 3 * node;          /* +0 plane, +4/+8 children */
    const float *pl = (const float *)bsp[4] + 4 * nd[0];     /* plane: n, d */
    const float *p = (const float *)ctx[4], *v = (const float *)ctx[5];
    float dp = p[2] * pl[2] + p[1] * pl[1] + p[0] * pl[0] - pl[3];
    float dv = v[2] * pl[2] + v[1] * pl[1] + v[0] * pl[0];
    float a = dv * t0 + dp, b = dv * t1 + dp;
    u32 neg = (a < 0.0f) | (b < 0.0f), pos = (a >= 0.0f) | (b >= 0.0f);
    if (neg & pos) {                                         /* straddles: split at t, near side first */
        u32 front = dv > 0.0f;
        float t = cbsp_neg(dp / dv);
        if (CBSP_REC(ctx, nd[1 + (front ^ 1u)], t0, t)) return 1;
        if (*(const float *)ctx[6] <= t) return 0;           /* nothing nearer (NaN: fall through to far) */
        ctx[9] = (u32)nd[0];                                 /* plane crossed */
        return CBSP_REC(ctx, nd[1 + front], t, t1) ? 2 : 0;
    }
    return CBSP_REC(ctx, nd[1 + pos], t0, t1) ? 2 : 0;       /* one side: child[pos], same span */
}

#pragma GCC pop_options
#pragma GCC push_options
/* sphere descent. ctx: +0 bsp, +0xC centre, +0x10 radius. Loops while the
 * sphere is one-sided; returns (last node << 32) | (u32)exit node, where a
 * non-negative exit node is the straddled node (stock 0x87F9B, edi = node)
 * and a negative one is the leaf / none child (stock 0x87F1A, edx = child).
 * The stub rebuilds the register state those exits saw from the asm. */
u64 __attribute__((fastcall)) cbsp_sph_c(u32 *ctx, s32 node)
{
    const u32 *bsp = (const u32 *)ctx[0];
    const float *c = (const float *)ctx[3];
    float r = *(const float *)&ctx[4], nr = cbsp_neg(r);
    for (;;) {
        const s32 *nd = (const s32 *)bsp[1] + 3 * node;
        const float *pl = (const float *)bsp[4] + 4 * nd[0];
        float dist = pl[2] * c[2] + pl[1] * c[1] + pl[0] * c[0] - pl[3];
        s32 child;
        if (!(dist > nr)) child = nd[1];                     /* back: dist <= -r, or NaN (comiss/jbe in the asm) */
        else if (dist < r) return ((u64)(u32)node << 32) | (u32)node;
        else child = nd[2];                                  /* front: dist >= r */
        if (child < 0) return ((u64)(u32)node << 32) | (u32)child;
        node = child;
    }
}
#pragma GCC pop_options

/* #55 Wave 2A: retired src/asm/52_cbsp.asm hook stubs into owning cbsp.c. */
__asm__(".section .rodata\n"
        ".align 16\n"
        "k_cbsp_sign:\n"
        "    .long 0x80000000, 0, 0, 0\n"
        ".text\n"
        ".globl cbsp_node\n"
        "cbsp_node:\n"
        "    cmpl $0, cbsp_sse\n"
        "    jne  1f\n"
        "    movl 4(%ebp), %ecx\n"
        "    leal (%edx,%edx,2), %eax\n"
        "    jmp  0x088B97\n"
        "1:  pushl 0x24(%esp)\n"
        "    pushl 0x24(%esp)\n"
        "    movl %ebp, %ecx\n"
        "    call cbsp_node_c\n"
        "    testl %eax, %eax\n"
        "    jz   0x088E76\n"
        "    cmpl $2, %eax\n"
        "    movl $1, %eax\n"
        "    je   0x088CDA\n"
        "    jmp  0x088E27\n"
        ".globl cbsp_sph\n"
        "cbsp_sph:\n"
        "    cmpl $0, cbsp_sse\n"
        "    jne  2f\n"
        "    flds 0x10(%esi)\n"
        "    movl (%esi), %eax\n"
        "    jmp  0x087EB2\n"
        "2:  movl %esi, %ecx\n"
        "    call cbsp_sph_c\n"
        "    pushl %eax\n"
        "    movl (%esi), %eax\n"
        "    movl 4(%eax), %ebx\n"
        "    movl 0x10(%eax), %ebp\n"
        "    leal (%edx,%edx,2), %ecx\n"
        "    leal (%ebx,%ecx,4), %edi\n"
        "    movl (%edi), %eax\n"
        "    shll $4, %eax\n"
        "    addl %ebp, %eax\n"
        "    movl 0xC(%esi), %ecx\n"
        "    movss 0x10(%esi), %xmm7\n"
        "    movss %xmm7, %xmm6\n"
        "    xorps k_cbsp_sign, %xmm6\n"
        "    movss %xmm6, 0x14(%esp)\n"
        "    movss (%ecx), %xmm3\n"
        "    movss 4(%ecx), %xmm4\n"
        "    movss 8(%ecx), %xmm5\n"
        "    popl %edx\n"
        "    testl %edx, %edx\n"
        "    js   0x087F1A\n"
        "    jmp  0x087F9B\n");
