/* sv_ui.h - pure selection, progress and status formatting rules for the SAVE IMPORT menu (#772 S4).
 * Included by sv_imp.c / ui_menu.c (the console) and compiled on the PC by tools/hosttest/sv_ui_test.go.
 * Pure: no kernel call, no global, no libc include; u8 / u16 / u32 come from the includer. */
#ifndef SV_UI_H
#define SV_UI_H
#include "sv_scan.h"

enum { SVU_S_IDLE = 0, SVU_S_CLEAN = 1, SVU_S_COPY = 2, SVU_S_VERIFY = 3, SVU_S_MARK = 4, SVU_S_DONE = 5, SVU_S_FAIL = 6, SVU_S_UNDO = 7, SVU_S_NCOPY = 8, SVU_S_NVERIFY = 9 };
enum { SVU_E_NONE = 0, SVU_E_BUSY = 1, SVU_E_PLAN = 2, SVU_E_MANY = 3, SVU_E_SPACE = 4, SVU_E_MEM = 5, SVU_E_READ = 6, SVU_E_WRITE = 7, SVU_E_VERIFY = 8, SVU_E_DISK = 9, SVU_E_ABORT = 10, SVU_E_SCAN = 11 };

struct sv_ui_info {
    u32 scan_state;
    u32 imp_state;
    u32 imp_err;
    u32 imp_bytes;
    u32 imp_total;
    u32 imp_busy;
    u32 any_saves;
    u16 avail[SVS_NPART];
    u16 nprof[SVS_NPART];
    u16 ngt[SVS_NPART];
    u16 ndmg[SVS_NPART];
    u16 ndup[SVS_NPART];
    u8  letter[SVS_NPART];
};

#define SVU_DRV_NONE SVS_NPART /* list_svdrv index 11: NONE FOUND */

/* Default drive index: first drive in scan order with valid saves that is NOT E: (Cerbios redirects UDATA/TDATA to F:);
 * if none, E: (index 0) if it has saves; if no drive has saves, SVU_DRV_NONE (n = NONE FOUND). */
static u32 sv_ui_def_drv(const u16 *avail, const u8 *letter, u32 n)
{
    u32 i;
    for (i = 0; i < n; i++) if (avail[i] && letter[i] != 'E') return i;
    for (i = 0; i < n; i++) if (avail[i]) return i;
    return n;
}

/* Spinner skip over list_svdrv (n drives 0..n-1, plus index n = NONE FOUND): skip empty drives and NONE FOUND
 * in the direction the player turned. prev == 0xFF = first focus. Returns n (NONE FOUND) when no drive has saves. */
static u32 sv_ui_skip(u32 cur, u32 prev, const u16 *avail, u32 n)
{
    u32 m = n + 1u, k, d;
    if (!n) return 0u;
    if (cur >= m) cur = 0u;
    d = (prev != 0xFFu && (cur + 1u) % m == prev) ? (m - 1u) : 1u;
    for (k = m; k; k--) {
        if (cur < n && avail[cur]) return cur;
        cur = (cur + d) % m;
    }
    return n;
}

/* Integer percentage clamped to [0, 100], 32-bit safe (no 64-bit division helper needed). */
static u32 sv_ui_pct(u32 num, u32 den)
{
    u32 p;
    if (!den) return 0u;
    if (num >= den) return 100u;
    while (den > 0x1000000u) { num >>= 1; den >>= 1; }
    p = den ? (num * 100u) / den : 100u;
    return p > 100u ? 100u : p;
}

/* Short player-readable reason for every SVI_E_* error code. */
static const char *sv_ui_err_msg(u32 err)
{
    switch (err) {
    case SVU_E_BUSY:   return "RESTART TO APPLY";
    case SVU_E_PLAN:   return "NO SAVES SELECTED";
    case SVU_E_MANY:   return "TOO MANY SAVES (99 MAX)";
    case SVU_E_SPACE:  return "NOT ENOUGH DISK SPACE";
    case SVU_E_MEM:    return "NO MEMORY FOR IMPORT";
    case SVU_E_READ:   return "COULD NOT READ SOURCE";
    case SVU_E_WRITE:  return "COULD NOT WRITE COPY";
    case SVU_E_VERIFY: return "COPY DID NOT MATCH SOURCE";
    case SVU_E_DISK:   return "DISK ERROR";
    case SVU_E_ABORT:  return "IMPORT STOPPED - TRY AGAIN";
    case SVU_E_SCAN:   return "SCAN FIRST, THEN IMPORT";
    default:           return "IMPORT FAILED";
    }
}

/* UTF-16LE buffer writer helpers (ASCII -> UTF-16, always NUL-terminated within cap). */
static u32 sv_u16_str(u16 *out, u32 cap, u32 pos, const char *s)
{
    while (*s && pos + 1u < cap) out[pos++] = (u16)(u8)*s++;
    if (cap) out[pos < cap ? pos : cap - 1u] = 0u;
    return pos;
}

static u32 sv_u16_dec(u16 *out, u32 cap, u32 pos, u32 v)
{
    char buf[12];
    u32 n = 0u;
    do { buf[n++] = (char)('0' + v % 10u); v /= 10u; } while (v && n < sizeof buf);
    while (n && pos + 1u < cap) out[pos++] = (u16)(u8)buf[--n];
    if (cap) out[pos < cap ? pos : cap - 1u] = 0u;
    return pos;
}

static u32 sv_u16_cnt(u16 *out, u32 cap, u32 pos, u32 v, const char *sg, const char *pl)
{
    pos = sv_u16_dec(out, cap, pos, v);
    pos = sv_u16_str(out, cap, pos, " ");
    return sv_u16_str(out, cap, pos, v == 1u ? sg : pl);
}

/* Status key for change detection: if identical to last rendered key, no buffer rewrite or ping-pong needed. */
static u32 sv_ui_status_key(const struct sv_ui_info *in, u32 di)
{
    u32 p = 0u;
    if (in->imp_state == SVU_S_COPY || in->imp_state == SVU_S_CLEAN) p = sv_ui_pct(in->imp_bytes, in->imp_total);
    else if (in->imp_state == SVU_S_VERIFY || in->imp_state == SVU_S_NCOPY || in->imp_state == SVU_S_NVERIFY) p = sv_ui_pct(in->imp_bytes, in->imp_total);
    return (in->scan_state & 0xFu) | ((in->imp_state & 0xFu) << 4) | ((in->imp_err & 0xFu) << 8) | ((di & 0xFu) << 12) |
           ((p & 0x7Fu) << 16) | ((in->any_saves & 1u) << 23) | ((in->imp_busy & 1u) << 24);
}

/* Format two-line status text into out (cap wchars, <= 128). Returns number of wchars written (excluding NUL). */
static u32 sv_ui_fmt_status(u16 *out, u32 cap, const struct sv_ui_info *in, u32 di)
{
    u32 p = 0u, pct;
    char drv[4];
    if (!cap) return 0u;
    if (di >= SVS_NPART) di = 0u;
    drv[0] = in->letter[di] ? (char)in->letter[di] : 'E';
    drv[1] = ':'; drv[2] = 0;

    if (in->imp_state == SVU_S_DONE) {
        p = sv_u16_str(out, cap, p, "DONE - RESTART TO APPLY\r\nSelect RESTART TO APPLY below, then relaunch.");
        return p;
    }
    if (in->imp_state == SVU_S_FAIL) {
        if (in->imp_err == SVU_E_BUSY) {
            return sv_u16_str(out, cap, p, "DONE - RESTART TO APPLY\r\nSelect RESTART TO APPLY below, then relaunch.");
        }
        p = sv_u16_str(out, cap, p, "ERROR #");
        p = sv_u16_dec(out, cap, p, in->imp_err);
        p = sv_u16_str(out, cap, p, ": ");
        p = sv_u16_str(out, cap, p, sv_ui_err_msg(in->imp_err));
        return sv_u16_str(out, cap, p, "\r\nYour current saves were not changed.");
    }
    if (in->imp_state == SVU_S_CLEAN || in->imp_state == SVU_S_COPY) {
        pct = sv_ui_pct(in->imp_bytes, in->imp_total);
        p = sv_u16_str(out, cap, p, "COPYING ");
        p = sv_u16_dec(out, cap, p, pct);
        return sv_u16_str(out, cap, p, "%\r\nStay in the main menu until it finishes.");
    }
    if (in->imp_state == SVU_S_VERIFY || in->imp_state == SVU_S_NCOPY || in->imp_state == SVU_S_NVERIFY) {
        pct = sv_ui_pct(in->imp_bytes, in->imp_total);
        p = sv_u16_str(out, cap, p, "CHECKING ");
        p = sv_u16_dec(out, cap, p, pct);
        return sv_u16_str(out, cap, p, "%\r\nStay in the main menu until it finishes.");
    }
    if (in->imp_state == SVU_S_MARK || in->imp_state == SVU_S_UNDO || in->imp_busy) {
        return sv_u16_str(out, cap, p, "FINISHING...\r\nStay in the main menu until it finishes.");
    }
    if (in->scan_state == SVS_S_REFUSED) {
        return sv_u16_str(out, cap, p, "NO MEMORY FOR SCAN\r\nNot enough menu scratch memory.");
    }
    if (in->scan_state == SVS_S_RUN) {
        return sv_u16_str(out, cap, p, "SCANNING...\r\nChecking hard disk drives for stock Halo saves.");
    }
    if (in->scan_state != SVS_S_DONE) {
        p = sv_u16_str(out, cap, p, drv);
        return sv_u16_str(out, cap, p, " -\r\nWaiting to scan drives.");
    }
    if (!in->any_saves) {
        return sv_u16_str(out, cap, p, "NO STOCK SAVES FOUND\r\nNo valid Halo saves found on any drive.");
    }
    p = sv_u16_str(out, cap, p, drv);
    p = sv_u16_str(out, cap, p, " ");
    p = sv_u16_cnt(out, cap, p, in->nprof[di], "PROFILE", "PROFILES");
    p = sv_u16_str(out, cap, p, ", ");
    p = sv_u16_cnt(out, cap, p, in->ngt[di], "GAME TYPE", "GAME TYPES");
    if (in->ndmg[di]) {
        p = sv_u16_str(out, cap, p, ", ");
        p = sv_u16_dec(out, cap, p, in->ndmg[di]);
        p = sv_u16_str(out, cap, p, " DAMAGED");
    }
    if (drv[0] == 'E') {
        return sv_u16_str(out, cap, p, "\r\nE: is the stock drive. If BIOS redirects, pick F:.");
    }
    return sv_u16_str(out, cap, p, "\r\nSelect IMPORT SAVES below to copy these saves.");
}

#endif
