/* SPDX-License-Identifier: GPL-2.0-only
 * probe1: where the game is, from the loader's own path (#774 slice S2a); see game.h. */
#include "game.h"
#include "layout.h"

static char lower(char c) { return c >= 'A' && c <= 'Z' ? (char)(c + 32) : c; }

/* Whether path[from..to) is the name (the name in lower case). */
static int name_is(const char *path, u32 from, u32 to, const char *name) {
    u32 i = 0;
    for (; name[i]; i++)
        if (from + i >= to || lower(path[from + i]) != name[i])
            return 0;
    return from + i == to;
}

u32 game_from_loader(const char *path, u32 folder_len, char *out, u32 out_max, u32 *game_folder_len) {
    static const char hd[] = "\\device\\harddisk0\\";
    if (out_max)
        out[0] = 0;
    if (folder_len < sizeof hd + 2)
        return 0;
    for (u32 i = 0; i < sizeof hd - 1; i++)
        if (lower(path[i]) != hd[i])
            return 0;
    u32 end = folder_len - 1; /* the folder's trailing backslash */
    if (path[end] != '\\')
        return 0;
    u32 p1 = end;
    while (p1 > 0 && path[p1 - 1] != '\\')
        p1--; /* p1: the first character of the last name */
    if (!name_is(path, p1, end, GAME_FOLDER_OWN) || p1 < 2)
        return 0;
    u32 p2 = p1 - 1; /* the backslash before it */
    u32 q = p2;
    while (q > 0 && path[q - 1] != '\\')
        q--;
    if (q < sizeof hd || !name_is(path, q, p2, GAME_FOLDER_ABOVE)) /* the game folder lies below the partition's name */
        return 0;
    u32 n = q + (u32)sizeof GAME_NAME;
    if (n > out_max)
        return 0;
    n = 0;
    for (u32 i = 0; i < q; i++)
        out[n++] = path[i]; /* <game folder> with its trailing backslash */
    *game_folder_len = n;
    for (u32 i = 0; i < sizeof GAME_NAME - 1; i++)
        out[n++] = GAME_NAME[i];
    out[n] = 0;
    return n;
}
