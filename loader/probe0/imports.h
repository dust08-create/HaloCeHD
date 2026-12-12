/* SPDX-License-Identifier: GPL-2.0-only
 * probe0's kernel imports: the common ones only (no file call, no settings call, so no way to the EEPROM through the kernel). */
#ifndef PROBE0_IMPORTS_H
#define PROBE0_IMPORTS_H
#include "common_imports.h"
#define IMPORT_LIST(X) COMMON_IMPORTS(X)
#endif
