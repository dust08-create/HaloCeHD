/* sv_path.h - the path rules of the saves folder (#778, D-arch-252 / D-arch-257). Included by sv.c (the console) and compiled on the PC by
 * tools/h7/sv_path_test.go, which runs THIS file on a table of folders. So it is pure: no kernel call, no global, no include; u32 comes from the includer.
 *
 * The saves live in <game folder>\saves, where the game folder is the target of the D: link (a device path such as \Device\Harddisk0\Partition1\Halo):
 *   <game folder>\saves\UDATA\<12 hex>\...    U: (profiles, game types, campaign saves; and NICKNAME.XBN)
 *   <game folder>\saves\TDATA                 T: (stays empty: Halo keeps nothing in TDATA)
 * FATX (oxos/spec/stock/04b): a name is 1..42 characters and a whole path inside the partition is at most 250. The deepest file the game writes there is
 * \saves\UDATA\<12 hex>\savegame.bin = 6 + 6 + 13 + 13 = 38 characters, so the game folder, counted from the partition root with its leading backslash,
 * may be 211 characters (212 would hold only if FATX leaves the leading backslash out of its 250; not proven, so one is kept back). */
#ifndef SV_PATH_H
#define SV_PATH_H

#define SV_FATX_PATH   250u                       /* the longest path FATX holds inside a partition */
#define SV_DEEPEST     38u                        /* \saves\UDATA\<12 hex>\savegame.bin */
#define SV_ROOT_MAX    (SV_FATX_PATH - SV_DEEPEST - 1u)   /* the game folder inside its partition, 211: 212 holds only if FATX leaves the leading backslash out of its 250 (not proven), so one character is kept back */

/* what failed (0 = nothing): the boot stop text is chosen by it (sv.c) */
enum { SV_OK = 0, SV_E_ROOT = 1, SV_E_HDD = 2, SV_E_LONG = 3, SV_E_MKDIR = 4, SV_E_LINK = 5, SV_E_PATCH = 6, SV_E_NICK = 7 };

/* r (n chars) is a drive letter link target: \??\<letter>: and then the end or a backslash (D: may point at \??\E:\Halo) */
static u32 sv_letter(const char *r, u32 n)
{
    u32 c;
    if (n < 6u || r[0] != '\\' || r[1] != '?' || r[2] != '?' || r[3] != '\\' || r[5] != ':') return 0;
    c = (u32)(u8)r[4] | 0x20u;
    return c >= 'a' && c <= 'z' && (n == 6u || r[6] == '\\');
}

static u32 sv_lc(u32 c) { return (c >= 'A' && c <= 'Z') ? c + 32u : c; }

/* n without the trailing backslashes (D: may be read back with one) */
static u32 sv_trim(const char *r, u32 n)
{
    while (n && r[n - 1u] == '\\') n--;
    return n;
}

/* the length of the device part when r (n chars) starts with \Device\Harddisk<d>\Partition<k> (case-insensitive, k = 1..99, d = 1 or 2 digits)
 * and that is the whole of r or is followed by a backslash; else 0 */
static u32 sv_dev(const char *r, u32 n)
{
    static const char p1[] = "\\device\\harddisk", p2[] = "\\partition";
    u32 i = 0, j, d, k;
    for (j = 0; p1[j]; j++, i++) if (i >= n || sv_lc((u8)r[i]) != (u32)(u8)p1[j]) return 0;
    for (d = 0; d < 2u && i < n && r[i] >= '0' && r[i] <= '9'; d++) i++;
    if (!d) return 0;
    for (j = 0; p2[j]; j++, i++) if (i >= n || sv_lc((u8)r[i]) != (u32)(u8)p2[j]) return 0;
    for (d = 0, k = 0; d < 2u && i < n && r[i] >= '0' && r[i] <= '9'; d++, i++) k = k * 10u + (u32)(r[i] - '0');
    if (!d || !k) return 0;                                   /* Partition0 is the raw disk, not a file system */
    if (i < n && r[i] != '\\') return 0;                      /* Partition1x, Partition123 */
    return i;
}

/* the game folder r (n chars, no trailing backslash) may hold the saves: SV_OK, SV_E_ROOT (empty), SV_E_HDD (not a hard disk partition: a disc, a memory unit,
 * anything else; D-arch-257 has no fallback) or SV_E_LONG (the deepest save would pass the FATX path limit) */
static u32 sv_root_check(const char *r, u32 n)
{
    u32 dv;
    n = sv_trim(r, n);
    if (!n) return SV_E_ROOT;
    dv = sv_dev(r, n);
    if (!dv) return SV_E_HDD;
    if (n - dv > SV_ROOT_MAX) return SV_E_LONG;               /* what is left after the device part, with its leading backslash; the partition root is 0 */
    return SV_OK;
}

/* append s to the NUL-terminated text in b (n chars, cap bytes with the NUL): the new length, or 0 when it does not fit */
static u32 sv_add(char *b, u32 cap, u32 n, const char *s)
{
    u32 i;
    for (i = 0; s[i]; i++) {
        if (n + i + 1u >= cap) return 0;
        b[n + i] = s[i];
    }
    b[n + i] = 0;
    return n + i;
}

#endif
