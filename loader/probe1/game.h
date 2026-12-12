/* SPDX-License-Identifier: GPL-2.0-only
 * probe1: where the game is, from the loader's own path (#774 slice S2a). */
#ifndef PROBE1_GAME_H
#define PROBE1_GAME_H
#include "common.h"

/* path: the loader's own path, folder_len: the characters up to and including its last backslash. The loader's folder must be <game folder>h720dev\xbx\
 * (names compared without case) below \Device\Harddisk0\; nothing else is assumed about the drive or the folders above. Writes <game folder>default.xbe to out
 * (NUL-terminated, at most out_max - 1 characters) and the length of <game folder> (with its trailing backslash) to *game_folder_len. Returns the path's
 * length, or 0 when the loader is not in such a folder or the path does not fit. */
u32 game_from_loader(const char *path, u32 folder_len, char *out, u32 out_max, u32 *game_folder_len);
#endif
