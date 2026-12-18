/* dbg_stack.h - opt-in Tier-2 stack canaries + hang EIP sampler
 * (#1023 T2-4, --dbg-stack).
 *
 * Fail-closed: defining H7_DBG_STACK without TELEM is a compile error.
 * When H7_DBG_STACK is unset (release, playtest, and baseline dev),
 * every macro below collapses to a no-op and dbg_stack.c compiles to
 * an empty TU: 0 bytes, 0 cycles, macro arguments unevaluated.
 *
 * When enabled, this header is standalone: it takes its fixed-width
 * types from <stdint.h> and needs no includer typedefs. The sample
 * ring lives in the Tier-2 debug arena (dbg_arena.h, region
 * H7_DBG_PROBE_STACK); definitions live in src/dev/dbg_stack.c. */
#if defined(H7_DBG_STACK) && !defined(TELEM)
#error "Tier-2 debug probes are dev-only (TELEM required)"
#endif

#ifndef H7_DBG_STACK_H
#define H7_DBG_STACK_H

#ifdef H7_DBG_STACK

#include <stddef.h>
#include <stdint.h>

#include "dbg_arena.h"

#define H7_STACK_RING_MAX        (1u * 1024u * 1024u) /* 1.0 MB cap */
#define H7_STACK_WORDS           12u
#define H7_STACK_HANG_MS_DEFAULT 250u
#define H7_STACK_CANARY          0x48375354u /* 'H7ST' little-endian */

/* One hang sample: fixed 64-byte layout, naturally aligned on 32-bit
 * and 64-bit. words[] is a raw stack snapshot starting at esp (the
 * caller decides how many words are safe to read; see push below). */
struct h7_stack_sample {
    uint32_t ms;                  /* 0x00 sample timestamp, ms */
    uint32_t eip;                 /* 0x04 instruction pointer */
    uint32_t esp;                 /* 0x08 stack pointer */
    uint32_t ebp;                 /* 0x0C frame pointer */
    uint32_t words[H7_STACK_WORDS]; /* 0x10 stack words from esp */
};

_Static_assert(sizeof(struct h7_stack_sample) == 64,
               "h7_stack_sample must be 64 B");
_Static_assert(offsetof(struct h7_stack_sample, ms) == 0x00, "ms offset");
_Static_assert(offsetof(struct h7_stack_sample, eip) == 0x04, "eip offset");
_Static_assert(offsetof(struct h7_stack_sample, esp) == 0x08, "esp offset");
_Static_assert(offsetof(struct h7_stack_sample, ebp) == 0x0C, "ebp offset");
_Static_assert(offsetof(struct h7_stack_sample, words) == 0x10,
               "words offset");

/* Hang threshold in ms: a sampler caller pushes a sample when no
 * progress has been seen for this long. Runtime-pokeable by symbol
 * (xbx peek/poke); h7_stack_init resets it to the 250 ms default. */
extern volatile uint32_t g_h7_stack_hang_ms;

/* Allocate the sample ring from the debug arena (region
 * H7_DBG_PROBE_STACK). ring_bytes is capped at H7_STACK_RING_MAX and
 * floored to whole 64-byte samples; 0 selects the full 1.0 MB.
 * Returns 0 on success, -1 on refusal: arena not initialized or
 * sealed, ring under one sample, arena out of room, or already
 * initialized (the arena is a bump allocator, so a second ring would
 * leak the first; a refused init leaves any existing ring intact). */
int h7_stack_init(uint32_t ring_bytes);

/* Plant per-index canaries in base[0..count): base[i] gets
 * H7_STACK_CANARY ^ i, so a shifted or repeated overwrite is caught,
 * not just a changed value. A null base or zero count is a no-op;
 * h7_stack_canary_check reports a null base, so a bad plant cannot
 * pass a later check silently. */
void h7_stack_canary_plant(uint32_t *base, uint32_t count);

/* Check canaries planted by h7_stack_canary_plant. Returns 0 when
 * intact, index+1 of the first corrupted word, or count+1 for a null
 * base with a nonzero count. A zero count checks clean. */
uint32_t h7_stack_canary_check(const uint32_t *base, uint32_t count);

/* Push one hang sample into the ring, overwriting the oldest sample
 * once full. O(1): at most H7_STACK_WORDS words are copied, nwords is
 * clamped to that, missing words are zero-filled, and a null words
 * pointer records all zeros. Before a successful h7_stack_init the
 * sample is dropped: the sampler never faults the game thread. */
void h7_stack_sample_push(uint32_t ms, uint32_t eip, uint32_t esp,
                         uint32_t ebp, const uint32_t *words,
                         uint32_t nwords);

/* Copy samples into out oldest-to-newest and return how many were
 * copied. When max_out is smaller than the number of valid samples,
 * the newest max_out are copied (still oldest-to-newest among them),
 * so a small buffer keeps the latest hang evidence. Returns 0 before
 * init, for a null out, or for max_out == 0. */
uint32_t h7_stack_snapshot(struct h7_stack_sample *out, uint32_t max_out);

#define H7_STACK_INIT(ring_bytes)        h7_stack_init((ring_bytes))
#define H7_STACK_CANARY_PLANT(base, n)   h7_stack_canary_plant((base), (n))
#define H7_STACK_CANARY_CHECK(base, n)   h7_stack_canary_check((base), (n))
#define H7_STACK_SAMPLE_PUSH(ms, eip, esp, ebp, words, nwords) \
    h7_stack_sample_push((ms), (eip), (esp), (ebp), (words), (nwords))
#define H7_STACK_SNAPSHOT(out, max_out)  h7_stack_snapshot((out), (max_out))

#else /* !H7_DBG_STACK: zero-cost in release, playtest, baseline dev */

#define H7_STACK_INIT(ring_bytes)        (0)
#define H7_STACK_CANARY_PLANT(base, n)   ((void)0)
#define H7_STACK_CANARY_CHECK(base, n)   (0u)
#define H7_STACK_SAMPLE_PUSH(ms, eip, esp, ebp, words, nwords) ((void)0)
#define H7_STACK_SNAPSHOT(out, max_out)  (0u)

#endif /* H7_DBG_STACK */
#endif /* H7_DBG_STACK_H */
