/* SPDX-License-Identifier: GPL-2.0-only
 * The loader's pure checks (#780); see check.h. SHA-256 is written from FIPS 180-4. No hardware, no kernel call, no 64-bit arithmetic. */
#include "check.h"

static u32 rotl32(u32 v, u32 n) { return (v << n) | (v >> (32 - n)); }
static u32 rotr32(u32 v, u32 n) { return (v >> n) | (v << (32 - n)); }
static u32 ld32le(const u8 *p) { return (u32)p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24; }

static const u32 K256[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be,
    0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa,
    0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85,
    0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3,
    0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f,
    0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};

static void sha_block(u32 h[8], const u8 *p) {
    u32 w[64];
    for (u32 i = 0; i < 16; i++)
        w[i] = (u32)p[4 * i] << 24 | (u32)p[4 * i + 1] << 16 | (u32)p[4 * i + 2] << 8 | p[4 * i + 3];
    for (u32 i = 16; i < 64; i++) {
        u32 s0 = rotr32(w[i - 15], 7) ^ rotr32(w[i - 15], 18) ^ (w[i - 15] >> 3);
        u32 s1 = rotr32(w[i - 2], 17) ^ rotr32(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    u32 a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], hh = h[7];
    for (u32 i = 0; i < 64; i++) {
        u32 t1 = hh + (rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25)) + ((e & f) ^ (~e & g)) + K256[i] + w[i];
        u32 t2 = (rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
        hh = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
}

void sha256(const u8 *data, u32 n, u8 out[32]) {
    u32 h[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    u32 full = n / 64;
    for (u32 i = 0; i < full; i++)
        sha_block(h, data + 64 * i);
    u8 tail[128];
    u32 rest = n - full * 64;
    for (u32 i = 0; i < rest; i++)
        tail[i] = data[full * 64 + i];
    tail[rest] = 0x80;
    u32 tl = rest < 56 ? 64 : 128;
    for (u32 i = rest + 1; i < tl; i++)
        tail[i] = 0;
    u32 bits_hi = n >> 29, bits_lo = n << 3;
    for (u32 i = 0; i < 4; i++) {
        tail[tl - 8 + i] = (u8)(bits_hi >> (24 - 8 * i));
        tail[tl - 4 + i] = (u8)(bits_lo >> (24 - 8 * i));
    }
    for (u32 i = 0; i < tl; i += 64)
        sha_block(h, tail + i);
    for (u32 i = 0; i < 8; i++)
        for (u32 j = 0; j < 4; j++)
            out[4 * i + j] = (u8)(h[i] >> (24 - 8 * j));
}

u32 sumdw(const u8 *data, u32 n) {
    u32 s = 0;
    for (u32 i = 0; i + 4 <= n; i += 4)
        s = rotl32(s, 1) + ld32le(data + i);
    return s;
}

/* size and SHA-256 against what the build compiled in; 0 when both match */
static int same_as_build(const u8 *f, u32 len, const struct kexpect *e) {
    if (len != e->size)
        return KF_SIZE;
    u8 got[32];
    sha256(f, len, got);
    u32 diff = 0;
    for (u32 i = 0; i < 32; i++)
        diff |= (u32)(got[i] ^ e->sha[i]);
    return diff ? KF_HASH : KF_OK;
}

int kfile_check(const u8 *f, u32 len, const struct kexpect *e, struct kinfo *k) {
    if (len < 0x1000 || len > FILE_MAX)
        return KF_SIZE;
    int rc = same_as_build(f, len, e);
    if (rc)
        return rc;
    u32 nt = ld32le(f + 0x3C);
    if (nt < 0x40 || nt > len - 0x60 || ld32le(f + nt) != K_NT_MAGIC || ld32le(f + nt + 0x34) != K_BASE)
        return KF_HEADER;
    u32 soi = ld32le(f + nt + 0x50), entry = ld32le(f + nt + 0x28); /* OptionalHeader: AddressOfEntryPoint +0x28, ImageBase +0x34, SizeOfImage +0x50 */
    if (soi != len || (soi & 3) || entry == 0 || entry >= soi)
        return KF_HEADER;
    k->image_len = soi;
    k->entry = K_BASE + entry;
    return KF_OK;
}

int keys_check(const u8 *f, u32 len, const struct kexpect *e) {
    if (len < KEYS_MIN || len > KEYS_MAX || (len & 3))
        return KF_SIZE;
    int rc = same_as_build(f, len, e);
    if (rc)
        return rc;
    u32 n = ld32le(f + 36);
    if (ld32le(f + 32) != 0x4B42584F /* 'OXBK' */ || n > KEYS_MAX / 40 || 40 + 40 * n != len)
        return KF_NOKEYS;
    return KF_OK;
}

int range_hit(u32 lo, u32 hi, const struct lrange *list, u32 n) {
    for (u32 i = 0; i < n; i++)
        if (lo <= list[i].hi && list[i].lo <= hi)
            return (int)i;
    return -1;
}

const struct lrange kernel_forbid[4] = {
    {FORBID_A_LO, FORBID_A_HI}, {FORBID_B_LO, FORBID_B_HI}, {FORBID_C_LO, FORBID_C_HI}, {FORBID_D_LO, FORBID_D_HI}};

int layout_check(const struct lay *l, u32 *which) {
    int i;
    *which = 0;
    if (l->stage.hi < l->stage.lo || l->stage.lo < l->window.lo || l->stage.hi > l->window.hi)
        return LC_WINDOW;
    if ((i = range_hit(l->stage.lo, l->stage.hi, l->forbid, l->nforbid)) >= 0) {
        *which = (u32)i;
        return LC_FORBID;
    }
    if ((i = range_hit(l->stage.lo, l->stage.hi, l->target, l->ntarget)) >= 0) {
        *which = (u32)i;
        return LC_TARGET;
    }
    if ((i = range_hit(l->stage.lo, l->stage.hi, l->live, l->nlive)) >= 0) {
        *which = (u32)i;
        return LC_LIVE;
    }
    return LC_OK;
}
