/* SPDX-License-Identifier: GPL-2.0-only
 * The loader's pure checks (#780): SHA-256, the checksum of the copy, the kernel file's size, header and hash, and the staging layout. No hardware and no
 * kernel call in any of them, so tools/xbepack's tests run the built code itself on a small x86 interpreter, with good and bad inputs. Integer only.
 * Licence: loader/NOTICE.md. */
#ifndef LOADER_CHECK_H
#define LOADER_CHECK_H

#include "common.h"

struct lrange { u32 lo, hi; }; /* inclusive (not `range`: the game's cave has its own struct range) */

/* SHA-256 of n bytes (n below 512 MB). */
void sha256(const u8 *data, u32 n, u8 out[32]);
/* The checksum the trampoline recomputes after the copy: for each dword, rotate the sum left by 1, then add it. n is a multiple of 4. */
u32 sumdw(const u8 *data, u32 n);

/* What the build knows about the kernel file: its size and its SHA-256, compiled in from the file itself (xbepack probe1 -kernel). */
struct kexpect { u32 size; u8 sha[32]; };
/* What a good kernel file says about itself. */
struct kinfo { u32 image_len; u32 entry; };
enum { KF_OK = 0, KF_SIZE = 1, KF_HASH = 2, KF_HEADER = 3, KF_NOKEYS = 4 };
/* Checks the kernel file as read into f (len bytes): the size is the one compiled in, the SHA-256 is the one compiled in, and the header is a PE image
 * at 0x80010000 whose SizeOfImage is the file's size (file offset == RVA, CONTRACT section 1) and whose entry lies inside it. */
int kfile_check(const u8 *f, u32 len, const struct kexpect *e, struct kinfo *k);
/* Checks the key block file the same way (size and SHA-256 compiled in), then its shape only (CONTRACT section 2: two 16-byte keys, 'OXBK', a count n,
 * n x 40 bytes). Nothing of its contents is read but those two words, and nothing is ever shown. */
int keys_check(const u8 *f, u32 len, const struct kexpect *e);

/* The staging layout. The block must lie in the window, outside every forbidden range (what the kernel overwrites or hands out), outside every copy
 * target (where the trampoline writes) and outside everything live (page tables, GDT, IDT, the screen buffer, the loader). which gets the index
 * in the list that was hit. */
enum { LC_OK = 0, LC_WINDOW = 1, LC_FORBID = 2, LC_TARGET = 3, LC_LIVE = 4 };
struct lay {
    struct lrange stage, window;
    const struct lrange *forbid; u32 nforbid;
    const struct lrange *target; u32 ntarget;
    const struct lrange *live;   u32 nlive;
};
int layout_check(const struct lay *l, u32 *which);
/* A range against a list: the index of the first range it overlaps, or -1. */
int range_hit(u32 lo, u32 hi, const struct lrange *list, u32 n);

/* The kernel's own list (layout.h FORBID_*), for the tests to read and for main.c. */
extern const struct lrange kernel_forbid[4];

#endif
