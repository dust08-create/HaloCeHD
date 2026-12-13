/* SPDX-License-Identifier: GPL-2.0-only
 * Shared by probe0 and probe1 (#776, #780): declarations. Freestanding C for the original Xbox (i686, ring 0, no libc). Licence: loader/NOTICE.md.
 * Integer only: the build passes -mno-mmx -mno-sse -mno-80387, and a test reads the disassembly to confirm.
 * Each program supplies its own layout.h and imports.h (found through -I). */
#ifndef LOADER_COMMON_H
#define LOADER_COMMON_H

#ifndef PROBE1_LAYOUT_H /* the game's cave (src/dev/swap.c, #841) includes probe1's two files by their paths first */
#include "layout.h"
#endif

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;

/* ---- port access ---- */
static inline void outb(u16 p, u8 v) { __asm__ volatile("outb %0,%1" ::"a"(v), "Nd"(p)); }
static inline void outw(u16 p, u16 v) { __asm__ volatile("outw %0,%1" ::"a"(v), "Nd"(p)); }
static inline void outl(u16 p, u32 v) { __asm__ volatile("outl %0,%1" ::"a"(v), "Nd"(p)); }
static inline u8 inb(u16 p) { u8 v; __asm__ volatile("inb %1,%0" : "=a"(v) : "Nd"(p)); return v; }
static inline u16 inw(u16 p) { u16 v; __asm__ volatile("inw %1,%0" : "=a"(v) : "Nd"(p)); return v; }
static inline u32 inl(u16 p) { u32 v; __asm__ volatile("inl %1,%0" : "=a"(v) : "Nd"(p)); return v; }
static inline u32 flags_cli(void) { u32 f; __asm__ volatile("pushfl; popl %0; cli" : "=r"(f)::"memory"); return f; }
static inline void flags_restore(u32 f) { __asm__ volatile("pushl %0; popfl" ::"r"(f) : "memory", "cc"); }

/* ---- kernel imports, through the xbe's thunk table (hw.c) ---- */
#ifndef PROBE1_IMPORTS_H
#include "imports.h" /* the program's list: IMPORT_LIST(X) of X(name, ordinal); it starts with COMMON_IMPORTS(X) (common_imports.h) */
#endif
#define IMPORT_ENUM(n, o) n,
enum { IMPORT_LIST(IMPORT_ENUM) K_COUNT };
extern u32 kthunk[K_COUNT + 1];
u32 k_alloc(u32 bytes, u32 lowest, u32 highest, u32 align, u32 prot); /* a virtual address, 0 on failure */
u32 k_phys(u32 va);
u32 k_valid(u32 va);
u32 k_mapio(u32 phys, u32 bytes);                                     /* a virtual address, 0 on failure */
void k_unmapio(u32 va, u32 bytes);
void k_raise_irql(u32 level);
u32 k_smb_read(u8 reg, u32 *out);                                     /* SMC register read through the kernel; the NTSTATUS */
u32 k_ram_pages(void);
void k_to_dashboard(void) __attribute__((noreturn));

/* ---- hardware helpers (hw.c) ---- */
u32 pci_r32(u32 dev, u32 off);             /* bus 0, function 0 only: 00:00.1 and 00:00.2 are never addressed */
void pci_w16(u32 dev, u32 off, u16 val);
void udelay(u32 us);                       /* PM timer; no kernel call */
void pm_wait_ms(u32 ms);                   /* the 3.375 MHz PM timer at 0x8008, bounded if it does not run */
void rdmsr(u32 msr, u32 *lo, u32 *hi);
u32 cpuid_edx1(void);
int smc_write(u8 reg, u8 val);             /* polled SMBus write to the SMC (0x20), 0 on success */
#define LED_NOSCREEN 0x50 /* R.R.  the screen could not be set up (entry) */
#define LED_REFUSED  0x5F /* OGOG  a refusal or a stop: nothing further runs */
#define LED_ALIVE    0x01 /* G...  the file runs (first thing it does) */
#define LED_PICTURE  0x03 /* GG..  the picture is set and unblanked */
#define LED_NOMODE   0x71 /* ORR.  no safe mode word could be established; no mode was sent */
void led_raw(u8 pattern);
void led_off(void);                        /* give the LED back to the SMC (only if the probe changed it) */
void led_stage(u32 stage);                /* SMC LED pattern for a stage; 0 = leave the pattern alone */
extern const u8 led_pattern[12];
void *memcpy(void *d, const void *s, u32 n);
void *memset(void *d, int c, u32 n);

/* ---- screen (gfx.c) ---- */
enum { GFX_OK = 1, GFX_NOFB = 0, GFX_NOMODE = 2 };
int gfx_init(void);                        /* reads the raw mode registers, sets a mode with our own frame buffer and unblanks (see gfx.c) */
u32 gfx_mode_word(void);                   /* the mode word sent */
u32 gfx_mode_how(void);                    /* 1 the kernel's current mode re-sent, 2 480p chosen for the HDTV pack, 0 none */
u32 gfx_cur_word(void);                    /* what option 0x0D reported before anything was set */
u32 gfx_pack(void);                        /* SMC register 0x04 & 7, 0xFF if unread */
void gfx_text(u32 col, u32 row, const char *s, u32 rgb);
void gfx_clear_rows(u32 row, u32 n);
void gfx_box(u32 index, u32 rgb);          /* stage bar box */
u32 gfx_cols(void);
u32 gfx_rows(void);
u32 gfx_fb_phys(void);
u32 gfx_fb_dwords(void);
u32 gfx_fill_word(u32 rgb);                /* a dword that fills the buffer with that colour in its pixel size */
u32 gfx_mode_w(void);
u32 gfx_mode_h(void);
u32 gfx_mode_pitch(void);
u32 gfx_mode_bytes(void);
u32 gfx_mode_valid(void);                  /* 0 = the registers gave no usable mode and 640x480x32 is a fallback */
u32 gfx_raw(u32 which);                    /* the raw read: 0 width, 1 height, 2 pitch, 3 depth code */

extern const volatile u32 probe_jump;      /* 0 = report only, 1 = report, countdown, then the dry jump */
void tramp_start(void);
void tramp_end(void);

#endif
