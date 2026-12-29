/* gov.h -- public governor interface (#1243 Slice 2).
 * Layered over src/gov_contract.h; standalone C99/C11 safe.
 */
#ifndef H7_GOV_H
#define H7_GOV_H

#include <stdint.h>
#include "gov_contract.h"
#include "gov_v2.h"

/* #1243 Slice 2: unified elastic memory arbiter (exposed for hosttest). */
uint32_t gov_mem_arbiter_tick(uint32_t bn, uint32_t mem_press);

/* #1387 Step 3: Governor v2 intra-frame checkpoint & Memory v2 arbiter seam. */
void                  gov_checkpoint(uint32_t cp_id);
const gov2_mem_arb_t *gov_mem_v2_arbiter(void);

#endif /* H7_GOV_H */
