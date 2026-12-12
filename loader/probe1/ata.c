/* SPDX-License-Identifier: GPL-2.0-only
 * probe1 dry build only (#786); see ata.h. Read only: the opens ask for GENERIC_READ | SYNCHRONIZE and FILE_OPEN; the one device control is the IDE
 * pass-through request with the IDENTIFY DEVICE command (0xEC, a command that only reports); the reads are NtReadFile with no offset (sequential from 0).
 * The Go tests run this code on the interpreter with the kernel calls and the ports answered by the test and check what it asked for. */
#include "ata.h"

struct astr { u16 len, max; const char *buf; };          /* the kernel's ANSI_STRING */
struct oattr { u32 root; struct astr *name; u32 attr; }; /* OBJECT_ATTRIBUTES on the Xbox */
struct iosb { u32 status, info; };
/* The kernel's ATA pass-through block (16 bytes, input and output are the same block): the task file registers, a flag, the size and the buffer. */
struct passthru { u8 features, count, sector, cyl_lo, cyl_hi, drive, command, host_sends; u32 size; u32 buf; };
#define SC __attribute__((stdcall))
#define IOCTL_IDE_PASS_THROUGH 0x4D028u
#define ATA_IDENTIFY_DEVICE 0xECu

static u8 ident[512] __attribute__((aligned(16)));
static u8 big[ATA_REQ_BYTES] __attribute__((aligned(4096)));

static u32 open_ro(u32 *h, const char *name, u32 len) {
    struct astr as = {(u16)len, (u16)(len + 1), name};
    struct oattr oa = {0, &as, 0x40 /* OBJ_CASE_INSENSITIVE */};
    struct iosb io = {0, 0};
    return ((u32(SC *)(u32 *, u32, struct oattr *, struct iosb *, u32, u32, u32, u32, u32))kthunk[K_NTCREATE])(
        h, 0x80100000 /* GENERIC_READ | SYNCHRONIZE: no write access */, &oa, &io, 0, 0, 3 /* share read and write: a mounted disk is open already */,
        1 /* FILE_OPEN: never creates */, 0x20 /* FILE_SYNCHRONOUS_IO_NONALERT */);
}
static void close_h(u32 h) { ((u32(SC *)(u32))kthunk[K_NTCLOSE])(h); }

static void wipe(volatile u8 *p, u32 n) {
    for (u32 i = 0; i < n; i++)
        p[i] = 0;
}
static u32 word(const u8 *b, u32 i) { return (u32)b[2 * i] | (u32)b[2 * i + 1] << 8; }

int ata_udma_max(u32 w88) {
    for (int m = 7; m >= 0; m--)
        if (w88 & (1u << m))
            return m;
    return -1;
}
int ata_udma_selected(u32 w88) {
    for (int m = 7; m >= 0; m--)
        if (w88 & (0x100u << m))
            return m;
    return -1;
}
int ata_cable80(u32 w93) {
    if ((w93 & 0xC000) != 0x4000)
        return -1;
    return (w93 >> 13) & 1;
}
u32 ata_udma_byte(u32 cfg60) { return cfg60 >> 24; }

void ata_identify(struct ata_result *r) {
    static const char name[] = "\\Device\\Harddisk0\\Partition0";
    r->id_status = r->id_ok = r->id_regs = 0;
    r->w63 = r->w80 = r->w83 = r->w88 = r->w93 = 0;
    u32 h = 0;
    u32 st = open_ro(&h, name, sizeof name - 1);
    if ((int)st < 0) {
        r->id_status = st;
        return;
    }
    wipe(ident, sizeof ident);
    struct passthru pt = {0, 0, 0, 0, 0, 0, ATA_IDENTIFY_DEVICE, 0, sizeof ident, (u32)ident};
    struct iosb io = {0, 0};
    st = ((u32(SC *)(u32, u32, u32, u32, struct iosb *, u32, void *, u32, void *, u32))kthunk[K_NTIOCTL])(h, 0, 0, 0, &io, IOCTL_IDE_PASS_THROUGH, &pt, sizeof pt, &pt,
                                                                                                          sizeof pt);
    close_h(h);
    u32 any = 0;
    for (u32 i = 0; i < 256; i++)
        any |= word(ident, i);
    r->id_regs = (u32)pt.command << 8 | pt.features; /* the drive's status and error registers as returned */
    if ((int)st < 0) {
        r->id_status = st;
    } else if (pt.command & 0x01 || !any) { /* the drive answered ERR, or nothing came back */
        r->id_status = 0xC0000185;          /* STATUS_IO_DEVICE_ERROR: shown as it is, nothing else changes */
    } else {
        r->id_ok = 1;
        r->w63 = word(ident, 63);
        r->w80 = word(ident, 80);
        r->w83 = word(ident, 83);
        r->w88 = word(ident, 88);
        r->w93 = word(ident, 93);
    }
    wipe(ident, sizeof ident); /* serial number, model text, security words: gone before anything else runs */
    wipe((volatile u8 *)&pt, sizeof pt);
}

void ata_timing(struct ata_result *r) {
    r->cfg50 = pci_r32(9, 0x50);
    r->cfg58 = pci_r32(9, 0x58);
    r->cfg60 = pci_r32(9, 0x60);
}

void ata_speed(struct ata_result *r) {
    static char name[] = "\\Device\\Harddisk0\\Partition0";
    r->sp_status = r->sp_part = r->sp_bytes = r->sp_ticks = r->sp_tenth_mbs = r->sp_nreq = 0;
    r->sp_req = ATA_REQ_BYTES;
    u32 h = 0, st = 0;
    for (u32 n = 1; n <= 7; n++) {
        name[sizeof name - 2] = (char)('0' + n);
        st = open_ro(&h, name, sizeof name - 1);
        if ((int)st >= 0) {
            r->sp_part = n;
            break;
        }
        if (n == 1)
            r->sp_status = st; /* the first partition's answer, when none opens */
    }
    if (!r->sp_part)
        return;
    r->sp_status = 0;
    u32 last = inl(0x8008) & 0xFFFFFF, ticks = 0, bytes = 0;
    while (bytes < ATA_READ_BYTES && ticks <= ATA_READ_MAX_TICKS) {
        struct iosb io = {0, 0};
        st = ((u32(SC *)(u32, u32, u32, u32, struct iosb *, u8 *, u32, u32))kthunk[K_NTREAD])(h, 0, 0, 0, &io, big, ATA_REQ_BYTES, 0);
        u32 now = inl(0x8008) & 0xFFFFFF;
        ticks += (now - last) & 0xFFFFFF;
        last = now;
        if ((int)st < 0) {
            r->sp_status = st;
            break;
        }
        if (!io.info)
            break;
        bytes += io.info;
        r->sp_nreq++;
    }
    close_h(h);
    wipe(big, sizeof big); /* the disk's bytes do not stay in memory */
    r->sp_bytes = bytes;
    r->sp_ticks = ticks;
    if (ticks >= 1000 && bytes >= 1024)
        r->sp_tenth_mbs = (bytes / 1024) * 3375 / (ticks / 1000) * 10 / 1024; /* KB/s = KB * 3375000 / ticks, with the ticks in thousands to stay in 32 bits */
}
