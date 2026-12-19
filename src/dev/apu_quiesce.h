/* apu_quiesce.h - safe MCPX APU warm-quiesce helper (#763 task-275 PR 1).
 * TELEM-only (0 B release/playtest). New header: zero merge conflicts.
 *
 * SAFETY RULE (Muse task-275):
 *   NEVER assert AC'97 codec cold reset (0xFEC00000..0xFEC001FF) on a running
 *   codec — that freezes the Xbox requiring a physical cold power-cycle.
 *
 * Sequence (via injectable rd/wr callbacks):
 *   1. Disable APU host IRQ enable (0xFE801004 <- 0).
 *   2. Mask front-end DMA/run gates without touching AC'97 codec reset.
 *   3. Bounded drain poll (max_iters, <= 20 ms caller budget; never infinite).
 *   4. Halt EPRST = 0 (0xFE85FFFC <- 0) and GPRST = 0 (0xFE83FFFC <- 0)
 *      ONLY after drain settles. */
#ifndef H7_APU_QUIESCE_H
#define H7_APU_QUIESCE_H
#ifdef TELEM

/* Verified MCPX APU registers */
#define APU_REG_IRQ_ENABLE   0xFE801004u /* host IRQ enable (write 0 to disable) */
#define APU_REG_EP_RST       0xFE85FFFCu /* EPRST (0 = halt EP) */

/* Unverified offsets — TODO(silicon): confirm on hardware in task-275 PR 2 */
#define APU_REG_FEIR         0xFE801000u /* TODO(silicon): verify FEIR offset */
#define APU_REG_FEMR         0xFE801008u /* TODO(silicon): verify FEMR offset */
#define APU_REG_FEOI         0xFE80100Cu /* TODO(silicon): verify FEOI offset */
#define APU_REG_GP_RST       0xFE83FFFCu /* silicon-verified = 3 while running */

/* Guard range: AC'97 codec MMIO — NEVER written by warm quiesce */
#define APU_AC97_MMIO_BASE   0xFEC00000u
#define APU_AC97_MMIO_END    0xFEC001FFu

#define APU_FEIR_BUSY_MASK   0xFFFFFFFFu /* conservative: wait until 0; refine in PR 2 */
#define APU_QUIESCE_OK       0u
#define APU_QUIESCE_TIMEOUT  1u
#define APU_QUIESCE_BAD_OPS  2u

struct apu_quiesce_ops {
    u32  (*rd)(void *ctx, u32 addr);
    void (*wr)(void *ctx, u32 addr, u32 val);
    void *ctx;
};

static inline int apu_addr_is_ac97(u32 addr)
{
    return addr >= APU_AC97_MMIO_BASE && addr <= APU_AC97_MMIO_END;
}

/* Executes the safe warm-quiesce sequence with bounded drain polling.
 * Returns APU_QUIESCE_OK if drain settled and EP/GP were halted,
 * APU_QUIESCE_TIMEOUT if max_iters elapsed (leaves EP/GP unhalted),
 * or APU_QUIESCE_BAD_OPS if ops/callbacks are null. */
static inline u32 apu_warm_quiesce(const struct apu_quiesce_ops *ops,
                                   u32 max_iters, u32 *out_iters)
{
    u32 i;
    if (!ops || !ops->rd || !ops->wr) {
        if (out_iters) *out_iters = 0u;
        return APU_QUIESCE_BAD_OPS;
    }

    /* 1. Disable APU host IRQ enable */
    ops->wr(ops->ctx, APU_REG_IRQ_ENABLE, 0u);

    /* 2. Mask front-end DMA/run gates (zero AC'97 codec writes) */
    ops->wr(ops->ctx, APU_REG_FEMR, 0u);

    /* 3. Bounded drain poll */
    for (i = 0u; i < max_iters; i++) {
        if ((ops->rd(ops->ctx, APU_REG_FEIR) & APU_FEIR_BUSY_MASK) == 0u) {
            if (out_iters) *out_iters = i + 1u;
            /* 4. Halt EP then GP ONLY after drain settles */
            ops->wr(ops->ctx, APU_REG_EP_RST, 0u);
            ops->wr(ops->ctx, APU_REG_GP_RST, 0u);
            return APU_QUIESCE_OK;
        }
    }

    if (out_iters) *out_iters = max_iters;
    return APU_QUIESCE_TIMEOUT;
}

#endif /* TELEM */
#endif /* H7_APU_QUIESCE_H */
