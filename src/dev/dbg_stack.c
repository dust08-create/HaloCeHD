/* dbg_stack.c - opt-in Tier-2 stack canaries + hang EIP sampler
 * (#1023 T2-4, --dbg-stack).
 * Compiles to 0 bytes unless H7_DBG_STACK is defined with TELEM. */
#include "dbg_stack.h"

#ifdef H7_DBG_STACK

volatile uint32_t g_h7_stack_hang_ms = H7_STACK_HANG_MS_DEFAULT;

static struct h7_stack_sample *g_h7_stack_ring;
static uint32_t g_h7_stack_cap;   /* ring capacity, in samples */
static uint32_t g_h7_stack_head;  /* next write index */
static uint32_t g_h7_stack_count; /* valid samples, <= cap */

int h7_stack_init(uint32_t ring_bytes)
{
    uint32_t cap;
    void *ring;

    if (g_h7_stack_ring)
        return -1; /* already initialized; keep the existing ring */
    if (ring_bytes == 0 || ring_bytes > H7_STACK_RING_MAX)
        ring_bytes = H7_STACK_RING_MAX;
    cap = ring_bytes / (uint32_t)sizeof(struct h7_stack_sample);
    if (cap == 0)
        return -1;
    ring = h7_dbg_arena_alloc(H7_DBG_PROBE_STACK,
                              cap * (uint32_t)sizeof(struct h7_stack_sample),
                              H7_DBG_ALIGN_DEFAULT);
    if (!ring)
        return -1;
    g_h7_stack_ring = (struct h7_stack_sample *)ring;
    g_h7_stack_cap = cap;
    g_h7_stack_head = 0;
    g_h7_stack_count = 0;
    g_h7_stack_hang_ms = H7_STACK_HANG_MS_DEFAULT;
    return 0;
}

void h7_stack_canary_plant(uint32_t *base, uint32_t count)
{
    uint32_t i;

    if (!base)
        return;
    for (i = 0; i < count; i++)
        base[i] = H7_STACK_CANARY ^ i;
}

uint32_t h7_stack_canary_check(const uint32_t *base, uint32_t count)
{
    uint32_t i;

    if (!base)
        return count ? count + 1u : 0u;
    for (i = 0; i < count; i++) {
        if (base[i] != (H7_STACK_CANARY ^ i))
            return i + 1u;
    }
    return 0;
}

void h7_stack_sample_push(uint32_t ms, uint32_t eip, uint32_t esp,
                         uint32_t ebp, const uint32_t *words,
                         uint32_t nwords)
{
    struct h7_stack_sample *s;
    uint32_t i;

    if (!g_h7_stack_ring)
        return;
    if (nwords > H7_STACK_WORDS)
        nwords = H7_STACK_WORDS;
    s = &g_h7_stack_ring[g_h7_stack_head];
    s->ms = ms;
    s->eip = eip;
    s->esp = esp;
    s->ebp = ebp;
    for (i = 0; i < H7_STACK_WORDS; i++)
        s->words[i] = (words && i < nwords) ? words[i] : 0u;
    g_h7_stack_head++;
    if (g_h7_stack_head == g_h7_stack_cap)
        g_h7_stack_head = 0;
    if (g_h7_stack_count < g_h7_stack_cap)
        g_h7_stack_count++;
}

uint32_t h7_stack_snapshot(struct h7_stack_sample *out, uint32_t max_out)
{
    uint32_t n, start, i, j;

    if (!g_h7_stack_ring || !out || max_out == 0)
        return 0;
    n = g_h7_stack_count < max_out ? g_h7_stack_count : max_out;
    /* Index of the oldest sample being copied: the newest n samples
     * end just behind head, so walk back n slots from head. */
    start = g_h7_stack_head + g_h7_stack_cap - n;
    if (start >= g_h7_stack_cap)
        start -= g_h7_stack_cap;
    for (i = 0; i < n; i++) {
        const struct h7_stack_sample *s =
            &g_h7_stack_ring[(start + i) % g_h7_stack_cap];

        out[i].ms = s->ms;
        out[i].eip = s->eip;
        out[i].esp = s->esp;
        out[i].ebp = s->ebp;
        for (j = 0; j < H7_STACK_WORDS; j++)
            out[i].words[j] = s->words[j];
    }
    return n;
}

#endif /* H7_DBG_STACK */
