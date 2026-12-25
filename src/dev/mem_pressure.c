/* dev/mem_pressure.c - #1294 artificial memory-pressure & low-watermark harness
 * (dev-only: #ifdef TELEM -> 0 release bytes, 0 playtest bytes, 0 waivers).
 *
 * Exposes live poke `dev_mem_pin_kb` (or `dev_mem_pin_mb`) to drain src/memory.c
 * in 256 KiB FIXED chunks at safe Present boundaries while recording minimum
 * arena free KiB, system free KiB, and per-elastic-client low watermarks in
 * `g_mp_stat` (readable via `xbx peek OCC_g_mp_stat`).
 */
#if defined(TELEM) || defined(H7_MEM_PRESSURE_HOSTTEST)

#ifndef H7_MEM_PRESSURE_HOSTTEST
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os", "no-tree-vectorize")
#endif

#define MP_MAX_CHUNKS    24u
#define MP_CHUNK_BYTES   (256u * 1024u)
#define MP_MAX_CLIENTS   16u

typedef struct mem_pressure_stat_s {
    uint32_t target_chunks;
    uint32_t pinned_chunks;
    uint32_t min_free_kb;
    uint32_t oom_trips;
    uint32_t samples;
    uint32_t client_lo_kb[MP_MAX_CLIENTS];
} mem_pressure_stat_t;

volatile uint32_t   dev_mem_pin_mb;
mem_pressure_stat_t g_mp_stat;

#ifndef H7_MEM_PRESSURE_HOSTTEST
static mem_handle_t mp_handles[MP_MAX_CHUNKS];
#endif

uint32_t mp_clamp_chunks(uint32_t req_mb)
{
    uint32_t chunks = req_mb * 4u;
    return chunks > MP_MAX_CHUNKS ? MP_MAX_CHUNKS : chunks;
}

void mp_record_sample(mem_pressure_stat_t *st, uint32_t cur_free_kb,
                      const uint32_t *cli_kb, uint32_t n_cli)
{
    uint32_t i;
    st->samples++;
    if (st->samples == 1u || cur_free_kb < st->min_free_kb)
        st->min_free_kb = cur_free_kb;
    if (n_cli > MP_MAX_CLIENTS) n_cli = MP_MAX_CLIENTS;
    for (i = 0u; i < n_cli; i++) {
        if (st->client_lo_kb[i] == 0u || cli_kb[i] < st->client_lo_kb[i])
            st->client_lo_kb[i] = cli_kb[i];
    }
}

void mp_step_ex(mem_pressure_stat_t *st, uint32_t req_mb,
                uint32_t (*alloc_fn)(uint32_t idx), void (*free_fn)(uint32_t idx),
                uint32_t cur_free_kb, const uint32_t *cli_kb, uint32_t n_cli)
{
    uint32_t want = mp_clamp_chunks(req_mb);
    st->target_chunks = want;
    while (st->pinned_chunks < want) {
        if (!alloc_fn(st->pinned_chunks)) {
            st->oom_trips++;
            break;
        }
        st->pinned_chunks++;
    }
    while (st->pinned_chunks > want) {
        st->pinned_chunks--;
        free_fn(st->pinned_chunks);
    }
    mp_record_sample(st, cur_free_kb, cli_kb, n_cli);
}

#ifndef H7_MEM_PRESSURE_HOSTTEST
static uint32_t mp_alloc_chunk(uint32_t idx)
{
    mem_contract_t c = {
        .req = { 0xD940u + idx, 64u, MP_CHUNK_BYTES, MP_CHUNK_BYTES, MP_CHUNK_BYTES, 0u,
                 (uint8_t)MEM_LIFE_DEV, (uint8_t)MEM_CLASS_CPU, (uint8_t)MEM_OOM_REFUSE, 0u },
        .step_bytes = 0u, .profile = (uint8_t)MEM_PROFILE_FIXED,
        .zone = (uint8_t)MEM_ZONE_GENERAL, .reserved = 0u
    };
    return mem_acquire(&c, &mp_handles[idx]) == (uint32_t)MEM_ST_GRANTED ? 1u : 0u;
}

static void mp_free_chunk(uint32_t idx)
{
    mem_release(&mp_handles[idx]);
}

#include "wkdm_p3.c"

void dev_mem_pressure_tick(void)
{
    mem_elastic_stat_t snap[MP_MAX_CLIENTS];
    uint32_t cli_kb[MP_MAX_CLIENTS];
    uint32_t n, i, free_kb;
    if (dev_wkdm_req) dev_wkdm_run();
    if (!dev_mem_pin_mb && !g_mp_stat.pinned_chunks) return;
    n = mem_elastic_snapshot(snap, MP_MAX_CLIENTS);
    for (i = 0u; i < n; i++) cli_kb[i] = snap[i].granted_bytes >> 10;
    free_kb = mem_arena_free_bytes() >> 10;
    mp_step_ex(&g_mp_stat, dev_mem_pin_mb, mp_alloc_chunk, mp_free_chunk, free_kb, cli_kb, n);
}
#pragma GCC pop_options
#endif

#endif /* TELEM || H7_MEM_PRESSURE_HOSTTEST */
