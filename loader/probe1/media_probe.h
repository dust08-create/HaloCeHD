/* SPDX-License-Identifier: GPL-2.0-only
 * media_probe.h - #1068 Slice 1 Launcher Media Classifier & XDVDFS PVD Validator.
 * Supports strictly 3 media modes: extracted folder (.xbe), uncompressed .iso, retail DVD.
 * Explicitly rejects .cci compressed ISOs (zero decompression window). */
#ifndef PROBE1_MEDIA_PROBE_H
#define PROBE1_MEDIA_PROBE_H

#ifdef H7_MEDIA_PROBE_HOSTTEST
#include <stdint.h>
typedef uint8_t  u8;
typedef uint32_t u32;
#else
#include "common.h"
#endif

#define XDVDFS_PVD_SECTOR 32u
#define XDVDFS_PVD_OFFSET (XDVDFS_PVD_SECTOR * 2048u) /* 0x10000 */
#define XDVDFS_SIG_LEN    20u
#define XDVDFS_TAIL_OFF   0x7ECu
#define XBE_MAGIC_LE      0x48454258u /* "XBEH" */
#define CCI_MAGIC_LE      0x4D494343u /* "CCIM" (rejected) */

enum media_kind {
    MEDIA_ERR_INVALID = 0,
    MEDIA_ERR_CCI     = 1, /* .cci explicitly unsupported (dropped per owner) */
    MEDIA_FOLDER      = 2, /* extracted folder with default.xbe */
    MEDIA_ISO_UNCOMP  = 3, /* uncompressed XDVDFS .iso */
    MEDIA_RETAIL_DVD  = 4  /* physical \Device\CdRom0 XDVDFS */
};

struct media_probe_res {
    u32 kind;
    u32 root_sector;
    u32 root_size;
};

int  media_validate_xdvdfs_pvd(const u8 *sec32, u32 sec32_len, u32 *out_root_sec, u32 *out_root_sz);
void media_probe_classify(const char *path, int is_cdrom_dev,
                          const u8 *head4, const u8 *sec32, u32 sec32_len,
                          struct media_probe_res *out);
/* Extracted-folder boot: rejects .cci on the folder path, then classifies exe_name (e.g. "default.xbe") + its first 4 bytes. */
void media_probe_classify_folder(const char *folder, const char *exe_name, const u8 *head4,
                                 struct media_probe_res *out);

#endif
