/* SPDX-License-Identifier: GPL-2.0-only
 * probe1's kernel imports: the common ones, then the three file calls that read the kernel file (read-only: the open asks for read access and
 * FILE_OPEN, so nothing can be created or written). No write call, no settings call (ExQueryNonVolatileSetting 24, ExSaveNonVolatileSetting 29),
 * so the EEPROM is not reachable through the kernel; the Go test reads the table back from the built file and fails on any other entry. */
#ifndef PROBE1_IMPORTS_H
#define PROBE1_IMPORTS_H
#include "common_imports.h"
#define IMPORT_LIST(X) \
    COMMON_IMPORTS(X) \
    X(K_NTCREATE, 190) /* NtCreateFile */ \
    X(K_NTREAD, 219)   /* NtReadFile */ \
    X(K_NTCLOSE, 187)  /* NtClose */
#endif
