/* dw_screen.c - the crash notice (#659 S5, #674; D-arch-181, D-arch-194). PLAYTEST builds (the flavour with the game's text overlay: playtest and ptagent); in other builds the whole file is guarded out (no code, no data).
 * A snapshot notice (asm pt_snapshot writes g_pt_ntext / g_pt_nuntil too) can replace the crash notice within its 15 s: the overlay has one text buffer.
 * D-arch-194 (owner): when recovery is fast there is no screen text during the crash; the notice is drawn by the game's own overlay once the relaunched game is up: that the game crashed (or hung),
 * that it recovered, and the crash id to quote (the folder name under D:\crashes). The fatal path, the quick reboot and the dark gap are measured on #674; no pre-D3D drawing is added (#668 probe 8:
 * scan-out text is not visible so far, and nothing before the relaunch takes seconds: the full dump is the NEXT boot's job, S4).
 * Mechanism: the playtest overlay (asm pt_draw, called every frame from dbg_draw_overlay) shows the UTF-16 text g_pt_ntext (64 words) while KeTickCount < g_pt_nuntil. The asm crash_init stores the two
 * addresses into dw_pt_ntext / dw_pt_nuntil (two lines in a file that lost more than that: the asm-frozen check); no draw code of ours. dw_report (dw_boot.c) arms the notice once the report is on D:
 * (or says so when it is not); dw_tick starts the clock at DW_NOTICE_PRES Presents, so the logos and the first loads do not eat the time, and the text stays DW_NOTICE_MS.
 * Cost: one compare per governed frame until the notice has started (then nothing), 0 GPU work (the overlay's existing text draw), release 0 B. SIMD: not applicable (a 60 character copy, once per crash). */
#if defined(TELEM) || defined(PLAYTEST)
#define DW_NOTICE_PRES 240u                         /* Presents after the first, before the text starts (about 4 s of menu) */
#define DW_NOTICE_MS   15000u                       /* how long the notice stays */
u32 dw_pt_ntext, dw_pt_nuntil;                      /* asm crash_init (PLAYTEST): &g_pt_ntext, &g_pt_nuntil; 0 = no overlay in this build */
static char dw_nmsg[64];                            /* the armed text (ASCII, NUL ended); empty = no notice pending */
static u32 dw_nstate;                               /* 0 none, 1 armed, 2 shown */

/* cause: DW_CAUSE_*; id: the crash folder name, or 0 when no report is on D: */
void dw_notice_arm(const char *id, u32 cause)
{
    u32 n = 0, i;
    static const char hd_crash[] = "GAME CRASHED - RECOVERED. ID ", hd_hang[] = "GAME HUNG - RECOVERED. ID ", tl[] = " (D:\\crashes)", nr[] = "GAME CRASHED - RECOVERED. NO REPORT";
    const char *h = cause == DW_CAUSE_HANG ? hd_hang : hd_crash;
    if (!id || !id[0]) { for (i = 0; nr[i]; i++) dw_nmsg[n++] = nr[i]; }
    else {
        for (i = 0; h[i]; i++) dw_nmsg[n++] = h[i];
        for (i = 0; id[i] && i < 15u; i++) dw_nmsg[n++] = id[i];
        for (i = 0; tl[i] && n < sizeof dw_nmsg - 1u; i++) dw_nmsg[n++] = tl[i];
    }
    dw_nmsg[n] = 0; dw_nstate = 1;
}

/* dw_tick, every governed frame */
void dw_notice_tick(void)
{
    u16 *t; u32 i;
    if (dw_nstate != 1u || hg_beat < DW_NOTICE_PRES) return;
    dw_nstate = 2;
    if (!dw_pt_ntext || !dw_pt_nuntil) return;                           /* a build without the overlay */
    t = (u16 *)dw_pt_ntext;
    for (i = 0; dw_nmsg[i] && i < 63u; i++) t[i] = (u16)(u8)dw_nmsg[i];
    t[i] = 0;
    *(volatile u32 *)dw_pt_nuntil = *(volatile u32 *)kx_export(156) + DW_NOTICE_MS;   /* KeTickCount (export 156, as dw_fire.c) + the show time */
}
#endif
