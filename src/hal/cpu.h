/* L1 CPU primitives; src/helpers.h provides rdtsc32 for the occ.c translation unit. */
#ifndef H720_HAL_CPU_H
#define H720_HAL_CPU_H
#include <stdint.h>
#ifndef STOCK_MODEL
static inline uint32_t cpu_tsc(void) { uint32_t lo, hi; __asm__ volatile("rdtsc" : "=a"(lo), "=d"(hi)); (void)hi; return lo; }
#else
uint32_t cpu_tsc(void);
#endif
#endif
