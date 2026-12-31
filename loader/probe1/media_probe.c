/* SPDX-License-Identifier: GPL-2.0-only
 * media_probe.c - #1068 Slice 1 Launcher Media Classifier & XDVDFS PVD Validator (i686).
 * Pure integer freestanding C (zero x87/MMX/SSE, zero heap, zero __udivdi3). */
#include "media_probe.h"

static const char k_xdvdfs_sig[] = "MICROSOFT*XBOX*MEDIA";

static u32 rd_le32(const u8 *p) {
    return (u32)p[0] | ((u32)p[1] << 8) | ((u32)p[2] << 16) | ((u32)p[3] << 24);
}

static int eq_bytes(const u8 *a, const char *b, u32 n) {
    for (u32 i = 0; i < n; i++)
        if (a[i] != (u8)b[i])
            return 0;
    return 1;
}

static int path_has_ci_suffix(const char *path, const char *suf4) {
    u32 len = 0;
    if (!path)
        return 0;
    while (path[len])
        len++;
    if (len < 4u)
        return 0;
    for (u32 i = 0; i < 4u; i++) {
        char c = path[len - 4u + i];
        if (c >= 'A' && c <= 'Z')
            c = (char)(c + 32);
        if (c != suf4[i])
            return 0;
    }
    return 1;
}

/* Validate 2048-byte XDVDFS sector 32 PVD buffer. Returns 1 if valid. */
int media_validate_xdvdfs_pvd(const u8 *sec32, u32 sec32_len, u32 *out_root_sec, u32 *out_root_sz) {
    if (!sec32 || sec32_len < 2048u)
        return 0;
    if (!eq_bytes(sec32, k_xdvdfs_sig, XDVDFS_SIG_LEN))
        return 0;
    if (!eq_bytes(sec32 + XDVDFS_TAIL_OFF, k_xdvdfs_sig, XDVDFS_SIG_LEN))
        return 0;
    u32 rsec = rd_le32(sec32 + 20u);
    u32 rsz = rd_le32(sec32 + 24u);
    if (rsec < XDVDFS_PVD_SECTOR || rsz == 0u || rsz > (64u << 20))
        return 0;
    if (out_root_sec)
        *out_root_sec = rsec;
    if (out_root_sz)
        *out_root_sz = rsz;
    return 1;
}

/* Classify candidate media given path, optional first 4 bytes, and optional sector 32 PVD. */
void media_probe_classify(const char *path, int is_cdrom_dev,
                          const u8 *head4, const u8 *sec32, u32 sec32_len,
                          struct media_probe_res *out) {
    if (!out)
        return;
    out->kind = MEDIA_ERR_INVALID;
    out->root_sector = 0;
    out->root_size = 0;

    if (path_has_ci_suffix(path, ".cci")) {
        out->kind = MEDIA_ERR_CCI;
        return;
    }
    if (head4 && rd_le32(head4) == CCI_MAGIC_LE) {
        out->kind = MEDIA_ERR_CCI;
        return;
    }
    if (is_cdrom_dev) {
        if (media_validate_xdvdfs_pvd(sec32, sec32_len, &out->root_sector, &out->root_size))
            out->kind = MEDIA_RETAIL_DVD;
        return;
    }
    if (path_has_ci_suffix(path, ".xbe")) {
        if (head4 && rd_le32(head4) == XBE_MAGIC_LE)
            out->kind = MEDIA_FOLDER;
        return;
    }
    if (path_has_ci_suffix(path, ".iso")) {
        if (media_validate_xdvdfs_pvd(sec32, sec32_len, &out->root_sector, &out->root_size))
            out->kind = MEDIA_ISO_UNCOMP;
        return;
    }
}

void media_probe_classify_folder(const char *folder, const char *exe_name, const u8 *head4,
                                 struct media_probe_res *out) {
    media_probe_classify(folder, 0, 0, 0, 0, out); /* .cci suffix on the folder/path: MEDIA_ERR_CCI */
    if (!out || out->kind == MEDIA_ERR_CCI)
        return;
    media_probe_classify(exe_name, 0, head4, 0, 0, out); /* .xbe suffix + XBEH (or CCIM) magic */
}
