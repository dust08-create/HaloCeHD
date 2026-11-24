/* L1 D3D-ownership interface, implemented by src/gpu_own.c. That translation
 * unit also includes hal/gown_ids.h so IDs have one definition. Model builds
 * supply a checking stub. */
#ifndef H720_HAL_GOWN_H
#define H720_HAL_GOWN_H
#include <stdint.h>
#include "gown_ids.h"
void gown_begin(uint32_t region);
void gown_end(uint32_t region, uint32_t cls);
#endif
