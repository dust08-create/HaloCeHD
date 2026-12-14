/* zprobe.c - #898 (S0 of #897, D-arch-333): is the cache partition reachable at kernel_init? TELEM (dev) builds, #included by occ.c after fsx.c.
 * zp_run (called from fx_ini_load, after the kernel switch and fx_dmap, before the ini read) opens READ ONLY, never creates or writes:
 *   [0] \Device\Harddisk0\Partition5\cache002.map   [1] \??\Z:\cache002.map   [2] \??\Z:\ (the volume root, a folder open)
 * and records per target: the open status (0 = opened), the size query status and the 64-bit file size, the 0x800 header read ok, the
 * head / version / size words, the word at +0x7FC (the foot) and the map name at +0x20 (32 bytes).
 * Read on the PC: xbx peek zp_hdr:8 zp_res:0xF0 (zp_hdr = 'ZPRB' 0x42525A50 then the boots counted; zp_res = 3 x struct zp_t of 0x50 bytes,
 * u32 each: open_st size_st size_lo size_hi rd_ok head version size foot, 3 spare, then name[32]). Nothing per frame; one call per boot. */
struct zp_t { u32 open_st, size_st, size_lo, size_hi, rd_ok, head, version, size, foot, rsvd[3]; char name[32]; };
u32 zp_hdr[2], zp_zlen;
char zp_zlink[80];                                                              /* the target of \??\Z: (xbx peek zp_zlink:80) */
struct zp_t zp_res[3];
static u8 zp_buf[0x800] __attribute__((aligned(16)));
static void zp_one(struct zp_t *r, const char *p, u32 isdir)
{
    void *h; struct { u32 t[8]; u32 alloc[2]; u32 eof[2]; u32 attr, pad; } si; struct fx_iosb io; u32 i; s32 st;
    st = fx_open(p, fx_len(p), &h, isdir ? 0x00100001u : 0x80100000u, 1, isdir ? 0x21u : 0x60u, isdir ? 0x10u : 0x80u);
    r->open_st = (u32)st;
    if (st < 0) return;
    if (!isdir) {
        io.status = 0; io.info = 0;
        fx_busy++; st = ((fx_qvol_t)kx_export(211))(h, &io, &si, sizeof si, 34); fx_busy--;      /* NtQueryInformationFile, FileNetworkOpenInformation (class 5 answered 0xC000000D on Cerbios) */
        r->size_st = (u32)st;
        if (st >= 0) { r->size_lo = si.eof[0]; r->size_hi = si.eof[1]; }
        for (i = 0; i < sizeof zp_buf; i++) zp_buf[i] = 0;
        r->rd_ok = fx_io(h, 0, zp_buf, sizeof zp_buf, 0);
        if (r->rd_ok) {
            r->head = *(u32 *)zp_buf; r->version = *(u32 *)(zp_buf + 4); r->size = *(u32 *)(zp_buf + 8); r->foot = *(u32 *)(zp_buf + 0x7FC);
            for (i = 0; i < 32u; i++) r->name[i] = (char)zp_buf[0x20 + i];
        }
    }
    fx_close(h);
}
void zp_run(void)
{
    zp_hdr[0] = 0x42525A50u; zp_hdr[1]++;
    zp_zlen = sv_qlink("\\??\\Z:", zp_zlink, sizeof zp_zlink);                  /* where Z: points (zp_zlen 0 = no link) */
    zp_one(&zp_res[0], "\\Device\\Harddisk0\\Partition5\\cache002.map", 0);
    zp_one(&zp_res[1], "\\??\\Z:\\cache002.map", 0);
    zp_one(&zp_res[2], "\\??\\Z:\\", 1);
}
