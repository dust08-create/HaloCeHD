/* Scalar float helpers shared by layers and occ.c. Match SSE minss/maxss:
 * a < b ? a : b returns the second operand when either is NaN. gcc emits those
 * instructions under -mfpmath=sse. */
#ifndef H720_HAL_FMATH_H
#define H720_HAL_FMATH_H
static inline float minf(float a, float b) { return a < b ? a : b; }
static inline float maxf(float a, float b) { return a > b ? a : b; }
#endif
