/* SPDX-License-Identifier: MIT
 * kio.h - x86 port access for the polled hardware code (kern.c's SMC reset; #895: the kernel switch's hardware code, src/dev/swap_hw.c). Header only: no code unless called. */
#ifndef H720_KIO_H
#define H720_KIO_H
static inline u8 kio_in8(u32 p) { u8 v; __asm__ volatile("inb %w1, %0" : "=a"(v) : "Nd"((u16)p)); return v; }
static inline u16 kio_in16(u32 p) { u16 v; __asm__ volatile("inw %w1, %0" : "=a"(v) : "Nd"((u16)p)); return v; }
static inline u32 kio_in32(u32 p) { u32 v; __asm__ volatile("inl %w1, %0" : "=a"(v) : "Nd"((u16)p)); return v; }
static inline void kio_out8(u32 p, u8 v) { __asm__ volatile("outb %0, %w1" :: "a"(v), "Nd"((u16)p)); }
static inline void kio_out16(u32 p, u16 v) { __asm__ volatile("outw %0, %w1" :: "a"(v), "Nd"((u16)p)); }
static inline void kio_out32(u32 p, u32 v) { __asm__ volatile("outl %0, %w1" :: "a"(v), "Nd"((u16)p)); }
#endif
