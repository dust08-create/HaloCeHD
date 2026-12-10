/* dw_snap.c - the rolling scene snapshot on Z: (#659 design, S12 #681 phase 2). TELEM and PLAYTEST builds only (D-arch-176: release carries none, 0 bytes).
 * #included by occ.c after dw_boot.c (it uses the fx_* file layer and fz_init of fsx.c). dw_frame calls dw_snap_tick once per governed frame; the asm hook dw_cs_hook
 * (10_core_hooks.asm, the call to core_save_file 0x31160 at 0xBD69F) calls dw_snap_cs.
 *
 * What it does (D-arch-182: two generations; D-arch-183: fixed slots on Z:, overwritten in place, never growing):
 *   every dw_snap_period_s seconds (ini snap=, poke dwsn_period; 0 = off, the default) in stable gameplay the tick sets a private "want" flag and Halo's own core_save request byte
 *   (0x2E36B5). Halo's main loop calls core_save_file(name, base = [0x2E2D40]) with EDI = 0x345000: it writes the LIVE game state straight to d:\core\core.bin (3.4 MB, about 145 ms
 *   of the 150-190 ms hitch of phase 1). The hook sees the flag, copies the 3.4 MB into a RAM buffer (one memcpy, a few ms), and returns "saved" WITHOUT the D: write. Every other
 *   core_save (a tester's scene save, the playtest bug snapshot, xbx scene save) has no flag and runs stock: the player's own saves still write D:.
 *   The buffer is then dripped to the OLDER slot, SN_CHUNK (64 KB) per frame: Z:\h720\snap0.bin / snap1.bin (outside the seam table: fz_init only scans seam, so they are never evicted).
 *   A slot file is one 4 KB header page + the 0x345000 payload. Write order: header "writing" (state 0), the payload, flush, then the header page again with the crc and the
 *   "complete" mark LAST, flush. A power cut or crash at any point leaves the other generation valid.
 *   First use admits once: fz_init() (Z: mounted, Halo's own slots intact), Z:\h720 made, and when a slot file is missing the free space must hold the missing files + FZ_FLOOR.
 *   A slot file is created by its first write (its size is then fixed at SN_FILE: FILE_OPEN_IF never truncates, the later writes overwrite in place and the file never grows).
 *   crc = a word-wise multiply-rotate checksum over the payload (a torn write shows; not the CRC-32 polynomial, which costs 8x more cycles per word on this CPU).
 *   SIMD: the drip is kernel I/O from the immutable buffer (no copy). The one memcpy (hook) is dwsn_simd 0 = rep movsl, 1 = SSE (prefetch + movups load + movntps store, sfence, SSE1 only); MMX
 *   rejected (it needs an emms and would clobber the game's x87 state at that call site). The numbers decided which one stays: see docs/modules/crash.md (rolling snapshot).
 *
 * Control (xbx poke, game thread, taken in the tick): dwsn_period (u32 s), dwsn_simd (0 / 1), dwsn_cmd:
 *   1 snapshot now (any time the game runs, no 60 s wait; the gameplay test still applies)   4 stock core_save (the SAME trigger, the hook lets it through: the "before" spike)
 *   2 / 3 restore slot 0 / 1 (verify the checksum, write D:\core\core.bin, poke core_load 0x2E36B6: what xbx scene load does after its copy)   5 delete both slot files (test cleanup)
 * Results dwsn_r[]: 0 state (0 idle 1 want 2 open 3 drip 4 close 5 error, 6 restore read 7 restore write 8 restore wait 9 admit)  1 error code  2 NTSTATUS of the last failure  3 snapshots done
 *   4 newest seq  5 newest slot  6 hook copy us  7 spike frame us (ours)  8 baseline frame us (mean of 128 before)  9 drip frames  10 drip max frame us  11 drip frames > 50 ms  12 drip sum us
 *   13 drip wall ms  14 max single write us  15 flush us  16 Z: free MiB before the last snapshot  17 Z: free MiB after it  18 / 19 slot 0 / 1 file size  20 / 21 slot 0 / 1 seq (0 = none / invalid)
 *   22 hook swallowed  23 hook passed (stock)  24 restore result (0 ok)  25 restore wall ms  26 the checksum seen  27 stock core_save spike frame us (cmd 4)  28 hook copy us of the last
 *   sampled simd mode 0  29 ... mode 1  30 / 31 Z: free MiB before / after cmd 5
 * errors (r1): 1 no buffer  2 Z: not usable  3 mkdir  4 not enough free space  5 open  6 write  7 flush  8 header  9 core_save not served  10 read  11 slot invalid  12 checksum  13 stock write ran
 *              14 busy (a core byte pending)  15 not in gameplay */
#if defined(TELEM) || defined(PLAYTEST)
#pragma GCC push_options
#pragma GCC optimize("no-tree-vectorize")
#define SN_SIZE   0x345000u
#define SN_HDR    0x1000u
#define SN_FILE   (SN_HDR + SN_SIZE)
#define SN_CHUNK  0x10000u
#define SN_MAGIC  0x4E533748u                              /* 'H','7','S','N' */
#define SN_DONE   0xC0DE5A17u                              /* the "complete" mark (header state word) */
extern u32 hg_hold;
extern u32 g_loading_override;
extern u8 g_loading_seen;
u32 dwsn_period, dwsn_cmd, dwsn_simd = 1;
u32 dwsn_r[32];
u32 dw_snap_sw;                                            /* asm reads it right after dw_snap_cs: 1 = the D: write is skipped */
static u32 sn_swal, sn_st, sn_want, sn_mode, sn_hooked, sn_adm, sn_seq, sn_nslot;
static u32 sn_off, sn_crc, sn_t0ms, sn_tlast, sn_play, sn_req_fr, sn_slot, sn_base_us, sn_simd_cur, sn_rest, sn_rt;
static u32 sn_ring[128], sn_rn, sn_sl_seq[2], sn_sl_ok[2];
static u32 *sn_pg;                                         /* the one header page (admit, open, close, restore never overlap): the 4 KB after the payload in the buffer, no BSS */
static u8 *sn_buf;
static u32 sn_ensure(void)                                 /* the buffer: payload + the header page, one dev-memory block, page aligned. 1 = there */
{
    u32 a;
    if (sn_buf) return 1;
    a = (u32)dv_pool_alloc(SN_SIZE + SN_HDR + 4096u);
    if (!a) return 0;
    sn_buf = (u8 *)((a + 4095u) & ~4095u); sn_pg = (u32 *)(sn_buf + SN_SIZE);
    return 1;
}
static void *sn_h, *sn_hd;
static char sn_pb[40];
static u32 sn_ms(void) { return *(volatile u32 *)kx_export(156); }
static u32 sn_hash(u32 h, const u32 *w, u32 n)
{
    while (n--) { h = ((h << 5) | (h >> 27)) ^ *w++; h *= 0x9E3779B1u; }
    return h;
}
static u32 sn_path(u32 slot)
{
    u32 k = str_cat(sn_pb, 0, "\\??\\Z:\\h720\\snap"); sn_pb[k++] = (char)('0' + slot); return str_cat(sn_pb, k, ".bin");
}
static void sn_fail(u32 e)
{
    if (sn_h) { fx_close(sn_h); sn_h = 0; }
    if (sn_hd) { fx_unlink(sn_hd); fx_close(sn_hd); sn_hd = 0; }   /* the restore's temp file: gone, core.bin untouched */
    dwsn_r[1] = e; dwsn_r[2] = fx_last; sn_st = 5; dwsn_r[0] = 5; sn_want = 0;
    if (fx_last == ST_DISKFULL) sn_adm = 2;               /* a full volume: no retry this boot */
}
static void sn_hdr_fill(u32 *w, u32 state, u32 seq, u32 crc)
{
    u32 i;
    for (i = 0; i < SN_HDR / 4u; i++) w[i] = 0;
    w[0] = SN_MAGIC; w[1] = 1u; w[2] = state; w[3] = seq; w[4] = SN_SIZE; w[5] = crc; w[6] = sn_ms();
    w[7] = sn_hash(0x5A17C0DEu, w, 7u);
}
static u32 sn_hdr_ok(const u32 *w) { return w[0] == SN_MAGIC && w[1] == 1u && w[2] == SN_DONE && w[4] == SN_SIZE && w[7] == sn_hash(0x5A17C0DEu, w, 7u) && w[3]; }
static u32 sn_zfree(void)                                  /* free MiB on Z: (0 = unreadable) */
{
    void *h = 0; unsigned long long av = 0; u32 r = 0;
    if (fx_open("\\??\\Z:\\", 7u, &h, 0x00100001u, 1, 0x21, 0x10) < 0) return 0;
    if (fx_avail(h, &av)) r = (u32)(av >> 20);
    fx_close(h);
    return r;
}
static u32 sn_fsize(void *h)                               /* end-of-file of the open handle (FileStandardInformation) */
{
    u32 i[16], k; struct fx_iosb io; s32 r;
    for (k = 0; k < 16u; k++) i[k] = 0;
    io.status = 0; io.info = 0; fx_busy++;
    r = ((fx_qvol_t)kx_export(211))(h, &io, i, 56, 34);    /* FileNetworkOpenInformation (as xw.c xw_size): end of file at word 10 */
    fx_busy--;
    return r >= 0 && !i[11] ? i[10] : 0u;
}
/* the first use: Z: usable, Z:\h720 made, the slots read, the space for the missing ones. 0 = ok */
static u32 sn_admit(void)
{
    void *h = 0; u32 s, miss = 0, k; u32 *const pg = sn_pg;
    if (!fz_init() || (fz_state & (FZ_OFF | FZ_FULL))) return 2;
    if (fx_open(fz_home, fx_len(fz_home), &h, 0x00100001u, 3, 0x21, 0x10) < 0) return 3;
    fx_close(h);
    for (s = 0; s < 2u; s++) {
        sn_sl_seq[s] = 0; sn_sl_ok[s] = 0; dwsn_r[18u + s] = 0; dwsn_r[20u + s] = 0;
        k = sn_path(s);
        if (fx_open(sn_pb, k, &h, 0x80100000u, 1, 0x60, 0x80) < 0) { miss++; continue; }
        dwsn_r[18u + s] = sn_fsize(h);
        if (dwsn_r[18u + s] == SN_FILE && fx_io(h, 0, pg, SN_HDR, 0)) {
            if (sn_hdr_ok(pg)) { sn_sl_seq[s] = pg[3]; sn_sl_ok[s] = 1; dwsn_r[20u + s] = pg[3]; if (pg[3] > sn_seq) sn_seq = pg[3]; }
        } else if (dwsn_r[18u + s] != SN_FILE) { fx_close(h); h = 0; miss++; }   /* a wrong-sized file: rewritten (OPEN_IF, in place; it may grow once) */
        if (h) fx_close(h);
    }
    if (miss) {                                            /* a file that has to be created or grown: the free space must hold it and the floor */
        void *hr; unsigned long long av;
        if (fx_open("\\??\\Z:\\", 7u, &hr, 0x00100001u, 1, 0x21, 0x10) < 0) return 2;
        s = fx_avail(hr, &av); fx_close(hr);
        if (!s || av < (unsigned long long)miss * SN_FILE + FZ_FLOOR) return 4;
    }
    return 0;
}
/* ---- the hook (game thread, Halo's main loop): core_save_file(name, base), EDI = size ---- */
static void sn_copy(u8 *d, const u8 *s, u32 n)
{
    if (dwsn_simd == 1u) {
        u32 i; u8 xs[80]; u8 *sv = (u8 *)(((u32)xs + 15u) & ~15u);   /* xmm0-3 kept: the call site is Halo's main loop */
        __asm__ volatile("movups %%xmm0, (%0)\n\tmovups %%xmm1, 16(%0)\n\tmovups %%xmm2, 32(%0)\n\tmovups %%xmm3, 48(%0)" :: "r"(sv) : "memory");
        for (i = 0; i < n; i += 64u) {
            __asm__ volatile("prefetchnta 256(%0)\n\t"
                             "movups (%0), %%xmm0\n\tmovups 16(%0), %%xmm1\n\tmovups 32(%0), %%xmm2\n\tmovups 48(%0), %%xmm3\n\t"
                             "movntps %%xmm0, (%1)\n\tmovntps %%xmm1, 16(%1)\n\tmovntps %%xmm2, 32(%1)\n\tmovntps %%xmm3, 48(%1)"
                             :: "r"(s + i), "r"(d + i) : "memory", "xmm0", "xmm1", "xmm2", "xmm3");
        }
        __asm__ volatile("sfence\n\tmovups (%0), %%xmm0\n\tmovups 16(%0), %%xmm1\n\tmovups 32(%0), %%xmm2\n\tmovups 48(%0), %%xmm3" :: "r"(sv) : "memory", "xmm0", "xmm1", "xmm2", "xmm3");
    } else {
        u32 c = n >> 2;
        __asm__ volatile("cld; rep movsl" : "+D"(d), "+S"(s), "+c"(c) :: "memory", "cc");
    }
}
static u32 sn_stable(void)                                 /* the game-state part of stable gameplay (re-checked in the hook: the state may have changed since the request) */
{
    const u8 *g = *(const u8 *const *)0x2F8CA0;
    if (!g || !g[0] || !g[1] || g[2]) return 0;
    if (*(volatile u16 *)STK_MAP_TYPE == 2u || g_loading_override || g_loading_seen) return 0;
    if (*(volatile u8 *)0x2E369D || *(volatile u8 *)0x2E369C || *(volatile u8 *)0x2E2CE0) return 0;
    return 1;
}
static u32 sn_gameplay(u32 fus)                            /* stable gameplay: game time running, not paused / loading / UI map / map change pending / precaching */
{
    if (!sn_stable() || fus >= 250000u) return 0;
    if (*(volatile u8 *)0x2E36B5 || *(volatile u8 *)0x2E36B6) return 0;
    return 1;
}
void dw_snap_cs(const void *base, u32 size)
{
    dw_snap_sw = 0;
    if (!sn_want) { dwsn_r[23]++; return; }
    sn_want = 0; sn_swal = 0;
    /* not stable any more (a pause, a load, a map change since the request): dw_snap_sw stays 0, the stock D: write runs, the tick sees sn_swal 0 (error 13) */
    if (sn_mode == 0u && sn_stable() && sn_buf && base && size == SN_SIZE) {
        u32 t = rdtsc32(), us;
        sn_simd_cur = dwsn_simd & 1u;
        sn_copy(sn_buf, (const u8 *)base, SN_SIZE);
        us = pf_to_us(rdtsc32() - t); dwsn_r[6] = us; dwsn_r[28u + sn_simd_cur] = us;
        dw_snap_sw = 1; sn_swal = 1; dwsn_r[22]++;
        dwi_mark(sn_seq + 1u);                             /* S13 (#682): the input log starts here (the slot that is opened next gets this generation number) */
    } else dwsn_r[23]++;
    sn_hooked = 1;
}
/* ---- the tick ---- */
static void sn_open_slot(void)
{
    u32 *const pg = sn_pg;
    u32 k; u32 at[2] = { 0, 0 };
    sn_slot = sn_sl_seq[0] <= sn_sl_seq[1] ? 0u : 1u;      /* the older generation (a missing / invalid one has seq 0) */
    k = sn_path(sn_slot);
    if (fx_open(sn_pb, k, &sn_h, 0xC0100000u /* + read attributes: the size query */, 3 /* FILE_OPEN_IF: never truncated, written in place */, 0x60, 0x80) < 0) { sn_fail(5); return; }
    sn_seq++; sn_sl_seq[sn_slot] = 0; sn_sl_ok[sn_slot] = 0;
    sn_hdr_fill(pg, 0u, sn_seq, 0);                        /* "writing": the slot is invalid from here until the last header */
    if (!fx_io(sn_h, 1, pg, SN_HDR, at)) { sn_fail(8); return; }
    sn_off = 0; sn_crc = 0x13579BDFu; dwsn_r[9] = dwsn_r[10] = dwsn_r[11] = dwsn_r[12] = dwsn_r[14] = dwsn_r[15] = 0;
    dwsn_r[16] = sn_zfree(); dwsn_r[13] = sn_ms();
    sn_st = 3; dwsn_r[0] = 3;
}
static void sn_drip(u32 fus)
{
    u32 at[2], t, us, n = SN_SIZE - sn_off;
    if (n > SN_CHUNK) n = SN_CHUNK;
    dwsn_r[9]++; dwsn_r[12] += fus; if (fus > dwsn_r[10]) dwsn_r[10] = fus; if (fus > 50000u) dwsn_r[11]++;
    sn_crc = sn_hash(sn_crc, (const u32 *)(sn_buf + sn_off), n >> 2);
    at[0] = SN_HDR + sn_off; at[1] = 0;
    t = rdtsc32();
    if (!fx_io(sn_h, 1, sn_buf + sn_off, n, at)) { sn_fail(6); return; }
    us = pf_to_us(rdtsc32() - t); if (us > dwsn_r[14]) dwsn_r[14] = us;
    sn_off += n;
    if (sn_off >= SN_SIZE) { sn_st = 4; dwsn_r[0] = 4; }
}
static void sn_close(void)
{
    u32 *const pg = sn_pg;
    u32 at[2] = { 0, 0 }, t = rdtsc32();
    if (!fx_flush(sn_h)) { sn_fail(7); return; }
    dwsn_r[15] = pf_to_us(rdtsc32() - t);
    sn_hdr_fill(pg, SN_DONE, sn_seq, sn_crc);              /* the complete mark, last */
    if (!fx_io(sn_h, 1, pg, SN_HDR, at) || !fx_flush(sn_h)) { sn_fail(8); return; }
    dwsn_r[18u + sn_slot] = sn_fsize(sn_h);
    fx_close(sn_h); sn_h = 0;
    sn_sl_seq[sn_slot] = sn_seq; sn_sl_ok[sn_slot] = 1; dwsn_r[20u + sn_slot] = sn_seq;
    dwsn_r[4] = sn_seq; dwsn_r[5] = sn_slot; dwsn_r[3]++; dwsn_r[13] = sn_ms() - dwsn_r[13]; dwsn_r[17] = sn_zfree();
    sn_st = 0; dwsn_r[0] = 0;
}
static void sn_request(u32 mode)
{
    u32 i, n = 0;
    if (*(volatile u8 *)0x2E36B5 || *(volatile u8 *)0x2E36B6) { dwsn_r[1] = 14; return; }
    if (mode == 0u && !sn_ensure()) { sn_adm = 2; dwsn_r[1] = 1; return; }
    if (mode == 0u && sn_adm == 0u) {
        sn_st = 9; dwsn_r[0] = 9;
        hg_hold++; i = sn_admit(); hg_hold--;
        if (i) { sn_adm = 2; dwsn_r[1] = i; dwsn_r[2] = fx_last; sn_st = 0; dwsn_r[0] = 0; return; }
        sn_adm = 1;
    }
    if (mode == 0u && sn_adm != 1u) return;
    for (i = 0; i < 128u; i++) n += sn_ring[i];
    sn_base_us = n >> 7; dwsn_r[8] = sn_base_us;
    sn_mode = mode; sn_hooked = 0; sn_want = 1; sn_req_fr = 0;
    *(volatile u8 *)0x2E36B5 = 1;
    sn_st = 1; dwsn_r[0] = 1; dwsn_r[1] = 0;
}
static void sn_restore(u32 fus)
{
    u32 *const pg = sn_pg;
    u32 at[2], n, k;
    (void)fus;
    hg_hold++;
    if (sn_st == 6u && !sn_h) {                            /* open + header */
        at[0] = at[1] = 0;
        k = sn_path(sn_rest);
        if (fx_open(sn_pb, k, &sn_h, 0x80100000u, 1, 0x60, 0x80) < 0) { dwsn_r[24] = 11; sn_fail(11); goto out; }
        if (!fx_io(sn_h, 0, pg, SN_HDR, at) || !sn_hdr_ok(pg)) { dwsn_r[24] = 11; sn_fail(11); goto out; }
        dwsn_r[26] = pg[5]; sn_rt = pg[5]; sn_off = 0; sn_crc = 0x13579BDFu; dwsn_r[25] = sn_ms();
        goto out;
    }
    if (sn_st == 6u) {                                     /* read a chunk, hash it */
        at[0] = SN_HDR + sn_off; at[1] = 0;
        n = SN_SIZE - sn_off; if (n > SN_CHUNK) n = SN_CHUNK;
        if (!fx_io(sn_h, 0, sn_buf + sn_off, n, at)) { dwsn_r[24] = 10; sn_fail(10); goto out; }
        sn_crc = sn_hash(sn_crc, (const u32 *)(sn_buf + sn_off), n >> 2); sn_off += n;
        if (sn_off >= SN_SIZE) {
            fx_close(sn_h); sn_h = 0;
            if (sn_crc != sn_rt) { dwsn_r[24] = 12; sn_fail(12); goto out; }
            if (fx_open("\\??\\D:\\core\\core.tmp", 20u, &sn_hd, 0x40110000u, 5 /* FILE_OVERWRITE_IF; renamed over core.bin when whole */, 0x60, 0x80) < 0) { dwsn_r[24] = 5; sn_fail(5); goto out; }
            sn_off = 0; sn_st = 7; dwsn_r[0] = 7;
        }
        goto out;
    }
    if (sn_st == 7u) {                                     /* the scene file for Halo's core_load, a chunk per frame */
        at[0] = sn_off; at[1] = 0;
        n = SN_SIZE - sn_off; if (n > SN_CHUNK) n = SN_CHUNK;
        if (!fx_io(sn_hd, 1, sn_buf + sn_off, n, at)) { dwsn_r[24] = 6; sn_fail(6); goto out; }
        sn_off += n;
        if (sn_off >= SN_SIZE) {
            if (!fx_flush(sn_hd)) { dwsn_r[24] = 7; sn_fail(7); goto out; }
            if (fx_rename(sn_hd, "\\??\\D:\\core\\core.bin", 20u, 1) < 0) { dwsn_r[24] = 5; sn_fail(5); goto out; }   /* the real core.bin is never half written */
            fx_close(sn_hd); sn_hd = 0;
            *(volatile u8 *)0x2E36B6 = 1; sn_t0ms = sn_ms(); sn_st = 8; dwsn_r[0] = 8;
        }
        goto out;
    }
    if (sn_st == 8u) {                                     /* Halo's core_load served (the byte clears) */
        if (!*(volatile u8 *)0x2E36B6) { dwsn_r[25] = sn_ms() - dwsn_r[25]; dwsn_r[24] = 0; sn_st = 0; dwsn_r[0] = 0; }
        else if (sn_ms() - sn_t0ms > 15000u) { *(volatile u8 *)0x2E36B6 = 0; dwsn_r[24] = 9; sn_fail(9); }
    }
out:
    hg_hold--;
}
static void sn_cleanup(void)
{
    u32 s, k;
    dwsn_r[30] = sn_zfree();
    for (s = 0; s < 2u; s++) { k = sn_path(s); fx_rm(sn_pb, k, 0); sn_sl_seq[s] = 0; sn_sl_ok[s] = 0; dwsn_r[18u + s] = dwsn_r[20u + s] = 0; }
    dwsn_r[31] = sn_zfree();
    sn_adm = 0; sn_seq = 0;
}
void dw_snap_tick(u32 fus)
{
    u32 c, now;
    sn_ring[sn_rn++ & 127u] = fus;
    if (!dwsn_period && !dwsn_cmd && sn_st == 0u) return;
    now = sn_ms();
    if (sn_st == 0u || sn_st == 5u) {
        sn_play = sn_gameplay(fus) ? sn_play + 1u : 0u;
        if (sn_st == 5u && !dwsn_cmd) { if (now - sn_tlast < 5000u) return; sn_st = 0; dwsn_r[0] = 0; }   /* an error rests 5 s */
    }
    if (dwsn_cmd && (sn_st == 0u || sn_st == 5u)) {
        c = dwsn_cmd; dwsn_cmd = 0;
        if (c == 5u) { hg_hold++; sn_cleanup(); hg_hold--; return; }
        if ((c == 2u || c == 3u) && !sn_ensure()) { dwsn_r[24] = 1; dwsn_r[1] = 1; return; }
        if (c == 2u || c == 3u) { sn_rest = c - 2u; sn_st = 6; dwsn_r[0] = 6; dwsn_r[24] = 0xFFFFu; dwsn_r[1] = 0; return; }
        if (c == 1u || c == 4u) {
            if (!sn_play) { dwsn_r[1] = 15; return; }
            sn_tlast = now; sn_request(c == 4u ? 1u : 0u);
            return;
        }
    }
    if (sn_st == 0u && dwsn_period && sn_play >= 150u) {
        if (!sn_tlast) sn_tlast = now;                     /* the period starts at the first stable gameplay */
        else if (now - sn_tlast >= dwsn_period * 1000u) { sn_tlast = now; sn_request(0u); }
        return;
    }
    switch (sn_st) {
    case 1:                                                /* the request is in Halo's main loop: the hook ran before this frame's Present */
        if (sn_hooked) {
            if (sn_mode == 1u) { dwsn_r[27] = fus; sn_st = 0; dwsn_r[0] = 0; sn_mode = 0; break; }
            dwsn_r[7] = fus;                               /* this interval holds the hook's copy and the rest of the (now D:-free) core_save */
            if (!sn_swal) { sn_fail(13); break; }          /* no buffer / a size mismatch: the stock D: write ran, nothing to drip */
            hg_hold++; sn_open_slot(); hg_hold--;
        } else if (++sn_req_fr > 90u) { if (sn_want) *(volatile u8 *)0x2E36B5 = 0; sn_fail(9); }   /* the byte is ours only while the hook has not run */
        break;
    case 3: hg_hold++; sn_drip(fus); hg_hold--; break;
    case 4: hg_hold++; sn_close(); hg_hold--; break;
    default:
        if (sn_st >= 6u && sn_st <= 8u) sn_restore(fus);
        break;
    }
}
#pragma GCC pop_options
#endif
