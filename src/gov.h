/* gov.h -- public governor interface (#1243 Slice 2).
 * Layered over src/gov_contract.h; standalone C99/C11 safe.
 */
#ifndef H7_GOV_H
#define H7_GOV_H

#include <stdint.h>
#include "gov_contract.h"

/* #1243 Slice 2: unified elastic memory arbiter (exposed for hosttest). */
uint32_t gov_mem_arbiter_tick(uint32_t bn, uint32_t mem_press);

#endif /* H7_GOV_H */
