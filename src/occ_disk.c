/* occ_disk.c - culler <map>.occ async Z: disk LRU backing & fc_pred prefetch (#1206 Slice 6b, #241).
 *
 * #included by src/occ.c right after fsx.c (inside #pragma GCC optimize("Os")).
 * Backs ONLY the 3 Z_LRU culler contracts in tools/h7/data/mem_contracts.tsv:
 *   - occ_sctri   (disk_max_kb = 768)
 *   - occ_rbc_aux (disk_max_kb = 512, immutable static BSP/chunk AABBs only; never tv bytes)
 *   - occ_pcache  (disk_max_kb =  64)
 * occ_pbj remains strictly RAM-only (explicit IDE-bus exception, NONE / 0 KB).
 *
 * Reuses fsx.c (fx_open / fx_close / fx_io / fx_aread / fx_flush / fx_crc / fz_mok / fz_mbegin / fz_note / fz_rbad).
 * Reads: unbuffered async (FILE_NO_INTERMEDIATE_BUFFERING, no FILE_SYNCHRONOUS_IO_*), 1 IRP in flight max.
 * Writes: never inline during active gameplay; dual alternating 512 B header slots (gen&1 ? 0 : 512) with CRC-32.
 * Total file size strictly capped at OCC_DISK_MAX_BYTES (1,344 KB = 768 + 512 + 64 KB). */
#pragma GCC push_options
#pragma GCC optimize("Os")

#define OCC_DISK_MAGIC     0x3143434Fu  /* "OCC1" */
#define OCC_DISK_VER       1u
#define OCC_DISK_REC_MAGIC 0x3152434Fu  /* "OCR1" */
#define OCC_DISK_HDR_SZ    512u         /* 512 B header sector */
#define OCC_DISK_SLOT_SZ   1024u        /* 512 B header + 512 B directory sector per generation slot */
#define OCC_DISK_BODY_OFF  2048u        /* 2 x 1024 B alternating header+dir slots (0 and 1024) */
#define OCC_DISK_CAP_SCEN  (768u << 10)
#define OCC_DISK_CAP_RBC   (512u << 10)
#define OCC_DISK_CAP_PC    (64u  << 10)
#define OCC_DISK_MAX_BYTES (1344u << 10) /* 768 + 512 + 64 KB */
#define OCC_DISK_DIR_N     16u
#define OCC_DISK_STAGE_SZ  1024u        /* 2 sectors (dual header + record stage, < 4 KB bb-memory clean) */
#define OCC_DISK_PF_D2     4096.0f      /* 64 world units max fc_pred prefetch radius */
#define OCC_DISK_GRACE_N   120u         /* map-start grace frames allowing header/cache commits when !fz_loading() */

enum { OD_KIND_SCEN = 1u, OD_KIND_RBC = 2u, OD_KIND_PC = 3u };
enum { OD_DIR_EMPTY = 0u, OD_DIR_DISK = 1u, OD_DIR_INFLIGHT = 2u, OD_DIR_RAM = 3u, OD_DIR_BAD = 4u };

/* 64 B on-disk header (written zero-padded into 512 B of slot 0 or slot 1024). */
struct od_hdr {
    u32 magic, ver, mapsum, gen;
    u32 bytes, used_scen, used_rbc, used_pc;
    u32 rec_count, dir_crc, rsv[5], crc;
};
_Static_assert(sizeof(struct od_hdr) == 64u, "od_hdr layout");

/* 36 B on-disk record prefix immediately before payload bytes. */
struct od_rec {
    u32 magic, kind, flags, key, len;
    float px, py, pz;
    u32 crc;
};
_Static_assert(sizeof(struct od_rec) == 36u, "od_rec layout");

/* 28 B compact directory entry in RAM & on-disk dir sector (16 * 28 B = 448 B <= 512 B). */
struct od_dir {
    u32 off, key, bytes;
    float px, py, pz;
    u8 kind, state, dirty, rsv;
};
_Static_assert(sizeof(struct od_dir) * OCC_DISK_DIR_N <= OCC_DISK_HDR_SZ, "od_dir fits one 512 B sector");

#ifndef H7_OCC_DISK_HOSTTEST
#define OD_MAPSUM   (*(volatile const u32 *)0x2DEA28)
#define OD_MAPNAME  ((const char *)0x2DE9E4)
#define OD_MAPGEN   pbc_mapgen
#define OD_OCC_ON   g_occ_on
#endif

u32 occ_disk_hits, occ_disk_misses, occ_disk_reads, occ_disk_writes;
u32 occ_disk_bad, occ_disk_pf_iss, occ_disk_gen, occ_disk_bytes;
#ifdef TELEM
u32 occ_disk_off, occ_disk_flush_req;
#endif

static struct od_dir od_dir[OCC_DISK_DIR_N] __attribute__((aligned(4)));
static u8 od_buf[OCC_DISK_STAGE_SZ] __attribute__((aligned(8)));
static struct fx_iosb od_io __attribute__((aligned(4)));
static void *od_rh;
static char od_leaf[44];
static u32 od_mapgen, od_mapsum, od_used_scen, od_used_rbc, od_used_pc, od_rec_cnt;
static u32 od_grace, od_in_idx = 0xFFFFFFFFu;
static u8  od_in_flight, od_hdr_loaded, od_dirty;

static u32 od_hdr_crc(const struct od_hdr *h)
{
    return fx_crc((const u8 *)h, (u32)(sizeof(*h) - 4u));
}

static u32 od_hdr_valid(const struct od_hdr *h, u32 mapsum)
{
    if (h->magic != OCC_DISK_MAGIC || h->ver != OCC_DISK_VER || !h->gen) return 0u;
    if (mapsum && h->mapsum != mapsum) return 0u;
    if (h->bytes < OCC_DISK_BODY_OFF || h->bytes > OCC_DISK_MAX_BYTES) return 0u;
    if (h->used_scen > OCC_DISK_CAP_SCEN || h->used_rbc > OCC_DISK_CAP_RBC || h->used_pc > OCC_DISK_CAP_PC) return 0u;
    if (h->used_scen + h->used_rbc + h->used_pc > h->bytes - OCC_DISK_BODY_OFF) return 0u;
    if (h->crc != od_hdr_crc(h)) return 0u;
    return 1u;
}

static u32 od_kind_cap(u32 kind)
{
    if (kind == OD_KIND_SCEN) return OCC_DISK_CAP_SCEN;
    if (kind == OD_KIND_RBC)  return OCC_DISK_CAP_RBC;
    if (kind == OD_KIND_PC)   return OCC_DISK_CAP_PC;
    return 0u;
}

static u32 od_kind_used(u32 kind)
{
    if (kind == OD_KIND_SCEN) return od_used_scen;
    if (kind == OD_KIND_RBC)  return od_used_rbc;
    if (kind == OD_KIND_PC)   return od_used_pc;
    return 0xFFFFFFFFu;
}

static void od_kind_add(u32 kind, u32 bytes)
{
    if (kind == OD_KIND_SCEN) od_used_scen += bytes;
    else if (kind == OD_KIND_RBC) od_used_rbc += bytes;
    else if (kind == OD_KIND_PC) od_used_pc += bytes;
}

static void od_build_leaf(void)
{
    u32 i;
    for (i = 0u; i < 30u && OD_MAPNAME[i]; i++) {
        char c = OD_MAPNAME[i];
        od_leaf[i] = ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) ? c : '_';
    }
    od_leaf[i++] = '.'; od_leaf[i++] = 'o'; od_leaf[i++] = 'c'; od_leaf[i++] = 'c'; od_leaf[i] = 0;
}

static void od_close_reset(void)
{
    u32 i;
    if (od_rh && !od_in_flight) { fx_close(od_rh); od_rh = 0; }
    for (i = 0u; i < OCC_DISK_DIR_N; i++) {
        od_dir[i].off = 0u; od_dir[i].key = 0u; od_dir[i].bytes = 0u;
        od_dir[i].px = od_dir[i].py = od_dir[i].pz = 0.0f;
        od_dir[i].kind = 0u; od_dir[i].state = OD_DIR_EMPTY; od_dir[i].dirty = 0u; od_dir[i].rsv = 0u;
    }
    od_used_scen = od_used_rbc = od_used_pc = od_rec_cnt = 0u;
    occ_disk_gen = 0u;
    occ_disk_bytes = OCC_DISK_BODY_OFF;
    od_hdr_loaded = 0u;
    od_dirty = 0u;
    od_in_idx = 0xFFFFFFFFu;
    od_grace = OCC_DISK_GRACE_N;
    od_build_leaf();
}

static void od_load_header(void)
{
    struct od_hdr h0, h1;
    u32 v0 = 0u, v1 = 0u, k, best_slot = 0xFFFFFFFFu, at[2] = { 0u, 0u }, i;
    const struct od_hdr *best = 0;
    void *h = 0;
    od_hdr_loaded = 1u;
    if (!od_leaf[0] || fz_loading() || !fz_mok(od_leaf)) return;
    k = fz_dirp(od_leaf);
    /* Synchronous non-directory open (0x60) for header+dir load (matches seam_model_cache.c). */
    if (fx_open(fx_pb, k, &h, 0x80100000u, 1u, 0x60u, 0x80u) < 0 || !h) return;
    if (fx_io(h, 0u, od_buf, OCC_DISK_SLOT_SZ, at)) {
        u8 *d0 = (u8 *)&h0;
        for (i = 0u; i < (u32)sizeof(h0); i++) d0[i] = od_buf[i];
        if (od_hdr_valid(&h0, od_mapsum) && fx_crc(od_buf + OCC_DISK_HDR_SZ, OCC_DISK_HDR_SZ) == h0.dir_crc) v0 = 1u;
    }
    at[0] = OCC_DISK_SLOT_SZ;
    if (fx_io(h, 0u, od_buf, OCC_DISK_SLOT_SZ, at)) {
        u8 *d1 = (u8 *)&h1;
        for (i = 0u; i < (u32)sizeof(h1); i++) d1[i] = od_buf[i];
        if (od_hdr_valid(&h1, od_mapsum) && fx_crc(od_buf + OCC_DISK_HDR_SZ, OCC_DISK_HDR_SZ) == h1.dir_crc) v1 = 1u;
    }
    if (v0 && v1) { best = (h1.gen >= h0.gen) ? &h1 : &h0; best_slot = (h1.gen >= h0.gen) ? 1u : 0u; }
    else if (v0)  { best = &h0; best_slot = 0u; }
    else if (v1)  { best = &h1; best_slot = 1u; }
    if (!best) { fx_close(h); occ_disk_bad++; fz_rbad(od_leaf); return; }
    if (best_slot == 0u) {
        at[0] = 0u;
        if (!fx_io(h, 0u, od_buf, OCC_DISK_SLOT_SZ, at)) { fx_close(h); occ_disk_bad++; return; }
    }
    fx_close(h);
    occ_disk_gen = best->gen;
    occ_disk_bytes = best->bytes;
    od_used_scen = best->used_scen;
    od_used_rbc = best->used_rbc;
    od_used_pc = best->used_pc;
    od_rec_cnt = best->rec_count;
    {
        u8 *dp = (u8 *)od_dir;
        for (i = 0u; i < (u32)sizeof(od_dir); i++) dp[i] = od_buf[OCC_DISK_HDR_SZ + i];
        for (i = 0u; i < OCC_DISK_DIR_N; i++) {
            if (od_dir[i].state != OD_DIR_EMPTY &&
                od_dir[i].off >= OCC_DISK_BODY_OFF &&
                od_dir[i].bytes >= 512u &&
                od_dir[i].bytes <= OCC_DISK_STAGE_SZ &&
                (od_dir[i].bytes & 511u) == 0u &&
                od_dir[i].off + od_dir[i].bytes <= occ_disk_bytes) {
                od_dir[i].state = OD_DIR_DISK;
                od_dir[i].dirty = 0u;
            } else {
                od_dir[i].state = OD_DIR_EMPTY;
                od_dir[i].dirty = 0u;
            }
        }
    }
}

static u32 od_register_entry(u8 kind, u32 key, u32 payload_bytes, float px, float py, float pz)
{
    u32 i, slot = 0xFFFFFFFFu, rec_bytes;
    if (!od_kind_cap(kind) || !payload_bytes || payload_bytes > OCC_DISK_STAGE_SZ - (u32)sizeof(struct od_rec))
        return 0u;
    rec_bytes = ((u32)sizeof(struct od_rec) + payload_bytes + 511u) & ~511u;
    if (od_kind_used(kind) + rec_bytes > od_kind_cap(kind)) return 0u;
    if (occ_disk_bytes + rec_bytes > OCC_DISK_MAX_BYTES) return 0u;
    for (i = 0u; i < OCC_DISK_DIR_N; i++) {
        if (od_dir[i].state != OD_DIR_EMPTY && od_dir[i].kind == kind && od_dir[i].key == key) return 1u;
        if (od_dir[i].state == OD_DIR_EMPTY && slot == 0xFFFFFFFFu) slot = i;
    }
    if (slot == 0xFFFFFFFFu) return 0u;
    od_dir[slot].off = occ_disk_bytes;
    od_dir[slot].key = key;
    od_dir[slot].bytes = rec_bytes;
    od_dir[slot].px = px; od_dir[slot].py = py; od_dir[slot].pz = pz;
    od_dir[slot].kind = kind;
    od_dir[slot].state = OD_DIR_DISK;
    od_dir[slot].dirty = 1u;
    od_kind_add(kind, rec_bytes);
    occ_disk_bytes += rec_bytes;
    od_rec_cnt++;
    od_dirty = 1u;
    return 1u;
}

/* Commit 1024 B header+dir slot (alternating gen&1 ? 0 : 1024) during map-start grace or explicit TELEM flush only. */
static u32 od_commit_header(void)
{
    struct od_hdr h;
    u32 i, k, slot_off, next_gen, at[2], new_bytes;
    void *fh = 0;
    u8 *hp = (u8 *)&h;
    if (!od_dirty || fz_loading() || !od_leaf[0]) return 0u;
    new_bytes = occ_disk_bytes < OCC_DISK_BODY_OFF ? OCC_DISK_BODY_OFF : occ_disk_bytes;
    if (new_bytes > OCC_DISK_MAX_BYTES) return 0u;
    if (!fz_mbegin(od_leaf, new_bytes, OCC_DISK_SLOT_SZ)) return 0u;
    k = fz_dirp(od_leaf);
    if (fx_open(fx_pb, k, &fh, 0xC0100000u, 3u, 0x60u, 0x80u) < 0 || !fh) return 0u;
    if (occ_disk_gen == 0u) {
        /* Zero inactive header slot on new file creation so stale bytes never parse. */
        for (i = 0u; i < OCC_DISK_SLOT_SZ; i++) od_buf[i] = 0u;
        at[0] = OCC_DISK_SLOT_SZ; at[1] = 0u;
        (void)fx_io(fh, 1u, od_buf, OCC_DISK_SLOT_SZ, at);
    }
    for (i = 0u; i < OCC_DISK_HDR_SZ; i++) od_buf[OCC_DISK_HDR_SZ + i] = 0u;
    for (i = 0u; i < (u32)sizeof(od_dir); i++) od_buf[OCC_DISK_HDR_SZ + i] = ((const u8 *)od_dir)[i];
    for (i = 0u; i < (u32)sizeof(h); i++) hp[i] = 0u;
    next_gen = occ_disk_gen + 1u;
    h.magic = OCC_DISK_MAGIC;
    h.ver = OCC_DISK_VER;
    h.mapsum = od_mapsum;
    h.gen = next_gen;
    h.bytes = new_bytes;
    h.used_scen = od_used_scen;
    h.used_rbc = od_used_rbc;
    h.used_pc = od_used_pc;
    h.rec_count = od_rec_cnt;
    h.dir_crc = fx_crc(od_buf + OCC_DISK_HDR_SZ, OCC_DISK_HDR_SZ);
    h.crc = od_hdr_crc(&h);
    for (i = 0u; i < OCC_DISK_HDR_SZ; i++) od_buf[i] = 0u;
    for (i = 0u; i < (u32)sizeof(h); i++) od_buf[i] = hp[i];
    slot_off = (next_gen & 1u) ? 0u : OCC_DISK_SLOT_SZ;
    at[0] = slot_off; at[1] = 0u;
    if (!fx_io(fh, 1u, od_buf, OCC_DISK_SLOT_SZ, at) || !fx_flush(fh)) {
        fx_close(fh);
        occ_disk_bad++;
        return 0u;
    }
    fx_close(fh);
    fz_note(od_leaf, new_bytes);
    occ_disk_gen = next_gen;
    occ_disk_bytes = new_bytes;
    occ_disk_writes++;
    od_dirty = 0u;
    return 1u;
}

#ifndef H7_OCC_DISK_HOSTTEST
/* Snapshot live Z_LRU culler caches (occ_pcache, occ_rbc static AABBs, occ_sctri descriptors)
 * into sector-aligned CRC-32 records on <map>.occ during map-start grace or explicit TELEM flush. */
static void od_write_record_buf(void *fh, u8 kind, u32 key, u32 pay_len, float px, float py, float pz)
{
    struct od_rec r;
    u32 i, off, rlen, at[2];
    if (!pay_len || pay_len > OCC_DISK_STAGE_SZ - (u32)sizeof(r)) return;
    for (i = 0u; i < OCC_DISK_DIR_N; i++) {
        if (od_dir[i].state != OD_DIR_EMPTY && od_dir[i].kind == kind && od_dir[i].key == key) return;
    }
    off = occ_disk_bytes;
    if (!od_register_entry(kind, key, pay_len, px, py, pz)) return;
    for (i = 0u; i < OCC_DISK_DIR_N; i++) {
        if (od_dir[i].kind == kind && od_dir[i].key == key) { od_dir[i].state = OD_DIR_RAM; break; }
    }
    rlen = ((u32)sizeof(r) + pay_len + 511u) & ~511u;
    for (i = (u32)sizeof(r) + pay_len; i < rlen; i++) od_buf[i] = 0u;
    r.magic = OCC_DISK_REC_MAGIC; r.kind = kind; r.flags = 0u; r.key = key; r.len = pay_len;
    r.px = px; r.py = py; r.pz = pz;
    r.crc = fx_crc(od_buf + (u32)sizeof(r), pay_len);
    for (i = 0u; i < (u32)sizeof(r); i++) od_buf[i] = ((const u8 *)&r)[i];
    at[0] = off; at[1] = 0u;
    if (!fx_io(fh, 1u, od_buf, rlen, at)) occ_disk_bad++;
}

static void od_snapshot_live(void)
{
    void *fh = 0;
    u32 i, k, n, pay;
    float cx = fc_pred.pos[0], cy = fc_pred.pos[1], cz = fc_pred.pos[2];
    if (fz_loading() || !od_leaf[0] || occ_disk_bytes + 4096u > OCC_DISK_MAX_BYTES || !fz_mbegin(od_leaf, occ_disk_bytes + 4096u, 4096u)) return;
    k = fz_dirp(od_leaf);
    if (fx_open(fx_pb, k, &fh, 0xC0100000u, 3u, 0x60u, 0x80u) < 0 || !fh) return;
    /* 1. occ_pcache bind-pose part spheres (up to 24 x 36 B = 864 B) */
    if (occ_pcache) {
        u32 cap = 1u << occ_pc_bits;
        u8 *dst = od_buf + (u32)sizeof(struct od_rec);
        pay = 0u; n = 0u;
        for (i = 0u; i < cap && n < 24u; i++) {
            if (!occ_pcache[i].part || !occ_pcache[i].ok) continue;
            memcpy(dst + pay, &occ_pcache[i], sizeof(struct pinfo));
            pay += (u32)sizeof(struct pinfo); n++;
        }
        if (pay) od_write_record_buf(fh, OD_KIND_PC, 1u, pay, cx, cy, cz);
    }
    /* 2. occ_rbc static BSP range AABBs (up to 16 x 40 B = 640 B; never ephemeral tv bytes) */
    if (occ_rbc) {
        u32 cap = 1u << occ_rb_bits;
        u8 *dst = od_buf + (u32)sizeof(struct od_rec);
        float rx = cx, ry = cy, rz = cz;
        pay = 0u; n = 0u;
        for (i = 0u; i < cap && n < 16u; i++) {
            if (!(occ_rbc[i].ok & 1u) || !occ_rbc[i].fp || !occ_rbc[i].ch) continue;
            if (!n) {
                rx = 0.5f * (occ_rbc[i].b[0] + occ_rbc[i].b[1]);
                ry = 0.5f * (occ_rbc[i].b[2] + occ_rbc[i].b[3]);
                rz = 0.5f * (occ_rbc[i].b[4] + occ_rbc[i].b[5]);
            }
            memcpy(dst + pay, &occ_rbc[i].fp, 4u);
            memcpy(dst + pay + 4u, &occ_rbc[i].b[0], 36u); /* b[6] + p0[3] = 36 B */
            pay += 40u; n++;
        }
        if (pay) od_write_record_buf(fh, OD_KIND_RBC, 1u, pay, rx, ry, rz);
    }
    /* 3. occ_sctri scenery occluder descriptors (up to 24 x 24 B = 576 B) */
    if (occ_sctri) {
        u8 *dst = od_buf + (u32)sizeof(struct od_rec);
        float sx = cx, sy = cy, sz = cz;
        pay = 0u; n = 0u;
        for (i = 0u; i < SC_N && n < 24u; i++) {
            if (!sc[i].datum || sc[i].state != SC_ST_RAM || !sc[i].ntri) continue;
            if (!n) { sx = sc[i].sph[0]; sy = sc[i].sph[1]; sz = sc[i].sph[2]; }
            memcpy(dst + pay, &sc[i].sig, 4u);
            memcpy(dst + pay + 4u, &sc[i].sph[0], 16u);
            memcpy(dst + pay + 20u, &sc[i].ntri, 4u);
            pay += 24u; n++;
        }
        if (pay) od_write_record_buf(fh, OD_KIND_SCEN, 1u, pay, sx, sy, sz);
    }
    fx_close(fh);
    if (!od_dirty) fz_note(od_leaf, occ_disk_gen ? occ_disk_bytes : 0u);
}
#endif

/* Score on-disk entries against fc_pred short/medium horizons; returns best dir index or 0xFFFFFFFFu. */
static u32 od_pick_prefetch(void)
{
    u32 i, best = 0xFFFFFFFFu;
    float best_d2 = OCC_DISK_PF_D2;
    if (!fc_pred.valid) return 0xFFFFFFFFu;
    for (i = 0u; i < OCC_DISK_DIR_N; i++) {
        float dx, dy, dz, d2, d2_n2, d2_med;
        if (od_dir[i].state != OD_DIR_DISK) continue;
        dx = od_dir[i].px - fc_pred.pos_n1[0]; dy = od_dir[i].py - fc_pred.pos_n1[1]; dz = od_dir[i].pz - fc_pred.pos_n1[2];
        d2 = dx * dx + dy * dy + dz * dz;
        dx = od_dir[i].px - fc_pred.pos_n2[0]; dy = od_dir[i].py - fc_pred.pos_n2[1]; dz = od_dir[i].pz - fc_pred.pos_n2[2];
        d2_n2 = dx * dx + dy * dy + dz * dz;
        if (d2_n2 < d2) d2 = d2_n2;
        dx = od_dir[i].px - fc_pred.pos_med[0]; dy = od_dir[i].py - fc_pred.pos_med[1]; dz = od_dir[i].pz - fc_pred.pos_med[2];
        d2_med = dx * dx + dy * dy + dz * dz;
        if (d2_med < d2) d2 = d2_med;
        if (d2 < best_d2) { best_d2 = d2; best = i; }
    }
    return best;
}

static void od_poll_inflight(void)
{
    struct od_rec rec;
    u32 i;
    if (!od_in_flight) return;
    if (od_io.status == 0x103u) return; /* STATUS_PENDING: never spin-wait */
    od_in_flight = 0u;
    i = od_in_idx;
    od_in_idx = 0xFFFFFFFFu;
    if (i >= OCC_DISK_DIR_N) return;
    if (od_io.status != 0u || od_io.info < (u32)sizeof(rec)) {
        od_dir[i].state = OD_DIR_BAD;
        occ_disk_bad++;
        return;
    }
    {
        u8 *rp = (u8 *)&rec;
        u32 j;
        for (j = 0u; j < (u32)sizeof(rec); j++) rp[j] = od_buf[j];
    }
    if (rec.magic != OCC_DISK_REC_MAGIC || rec.kind != od_dir[i].kind || rec.key != od_dir[i].key ||
        rec.len > od_io.info - (u32)sizeof(rec) ||
        fx_crc(od_buf + (u32)sizeof(rec), rec.len) != rec.crc) {
        od_dir[i].state = OD_DIR_BAD;
        occ_disk_bad++;
        return;
    }
#ifndef H7_OCC_DISK_HOSTTEST
    /* Hydrate bind-pose part spheres into occ_pcache on OD_KIND_PC async completion. */
    if (rec.kind == OD_KIND_PC && occ_pcache) {
        u32 off = 0u, mask = (1u << occ_pc_bits) - 1u;
        const u8 *src = od_buf + (u32)sizeof(rec);
        while (off + (u32)sizeof(struct pinfo) <= rec.len) {
            struct pinfo pi;
            u32 k, m;
            memcpy(&pi, src + off, sizeof(pi));
            off += (u32)sizeof(struct pinfo);
            if (!pi.part || !pi.ok) continue;
            k = ((u32)pi.part >> 3) * 2654435761u >> (32u - occ_pc_bits);
            for (m = 0u; m < 8u; m++, k = (k + 1u) & mask) {
                if (occ_pcache[k].part == pi.part && occ_pcache[k].vphys == pi.vphys) break;
                if (!occ_pcache[k].part) { occ_pcache[k] = pi; break; }
            }
        }
    }
#endif
    od_dir[i].state = OD_DIR_RAM;
    occ_disk_hits++;
    occ_disk_reads++;
}

static u32 od_issue_async(u32 idx)
{
    u32 at[2], k, rlen;
    if (od_in_flight || idx >= OCC_DISK_DIR_N || od_dir[idx].state != OD_DIR_DISK) return 0u;
    if (fz_loading() || !od_leaf[0]) return 0u;
    rlen = od_dir[idx].bytes;
    if (!rlen || rlen > OCC_DISK_STAGE_SZ || (rlen & 511u)) return 0u;
    if (!od_rh) {
        if (!fz_mok(od_leaf)) return 0u;
        k = fz_dirp(od_leaf);
        if (fx_open(fx_pb, k, &od_rh, 0x80100000u, 1u, 0x00000008u | 0x00000040u, 0x80u) < 0 || !od_rh)
            return 0u;
    }
    at[0] = od_dir[idx].off; at[1] = 0u;
    if (fx_aread(od_rh, &od_io, od_buf, rlen, at) == 0x103 || od_io.status == 0u) {
        od_in_flight = 1u;
        od_in_idx = idx;
        od_dir[idx].state = OD_DIR_INFLIGHT;
        occ_disk_pf_iss++;
        return 1u;
    }
    occ_disk_misses++;
    return 0u;
}

static void occ_disk_tick(void)
{
    u32 flush_req = 0u, idx;
#ifdef TELEM
    if (occ_disk_off) return;
    if (occ_disk_flush_req) { flush_req = 1u; occ_disk_flush_req = 0u; }
#endif
    if (!OD_OCC_ON) return;
    if (od_mapgen != OD_MAPGEN || od_mapsum != OD_MAPSUM) {
        od_mapgen = OD_MAPGEN; od_mapsum = OD_MAPSUM;
        od_close_reset();
    }
    od_poll_inflight();
    if (!od_hdr_loaded) od_load_header();
    if (od_grace) od_grace--;
#ifndef H7_OCC_DISK_HOSTTEST
    if (!od_in_flight && !fz_loading() && (flush_req || (od_grace == 1u && occ_disk_gen == 0u)))
        od_snapshot_live();
#endif
    if (od_dirty && !od_in_flight && (od_grace || flush_req) && !fz_loading()) (void)od_commit_header();
    if (od_in_flight) return;
    if (mem_pressure_active() || sched_safe_point(1u, 0xC104u) == (u32)SCHED_STALL_SKIP) return;
    idx = od_pick_prefetch();
    if (idx != 0xFFFFFFFFu) (void)od_issue_async(idx);
}

#pragma GCC pop_options
