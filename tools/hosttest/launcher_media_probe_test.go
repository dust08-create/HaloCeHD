package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

const launcherMediaProbeDriver = `
#define H7_MEDIA_PROBE_HOSTTEST 1
#include <stdio.h>
#include <string.h>
#include "media_probe.c"

static int fails;
static void eq(const char *name, u32 got, u32 want) {
    if (got != want) {
        printf("FAIL %s got=%u want=%u\n", name, got, want);
        fails++;
    }
}

static void make_pvd(u8 *buf, u32 root_sec, u32 root_sz) {
    memset(buf, 0, 2048);
    memcpy(buf, "MICROSOFT*XBOX*MEDIA", 20);
    memcpy(buf + 0x7EC, "MICROSOFT*XBOX*MEDIA", 20);
    buf[20] = (u8)(root_sec & 0xFFu);
    buf[21] = (u8)((root_sec >> 8) & 0xFFu);
    buf[22] = (u8)((root_sec >> 16) & 0xFFu);
    buf[23] = (u8)((root_sec >> 24) & 0xFFu);
    buf[24] = (u8)(root_sz & 0xFFu);
    buf[25] = (u8)((root_sz >> 8) & 0xFFu);
    buf[26] = (u8)((root_sz >> 16) & 0xFFu);
    buf[27] = (u8)((root_sz >> 24) & 0xFFu);
}

int main(void) {
    u8 pvd[2048];
    const u8 xbeh[4] = { 'X', 'B', 'E', 'H' };
    const u8 ccim[4] = { 'C', 'C', 'I', 'M' };
    const u8 junk[4] = { 'B', 'A', 'D', '!' };
    struct media_probe_res r;

    /* 1. Valid uncompressed XDVDFS .iso */
    make_pvd(pvd, 260u, 2048u);
    media_probe_classify("E:\\Games\\Halo\\halo.iso", 0, junk, pvd, sizeof(pvd), &r);
    eq("iso_kind", r.kind, MEDIA_ISO_UNCOMP);
    eq("iso_rsec", r.root_sector, 260u);
    eq("iso_rsz", r.root_size, 2048u);

    /* 2. Valid retail DVD on \Device\CdRom0 */
    media_probe_classify("\\Device\\CdRom0", 1, 0, pvd, sizeof(pvd), &r);
    eq("dvd_kind", r.kind, MEDIA_RETAIL_DVD);
    eq("dvd_rsec", r.root_sector, 260u);

    /* 3. Extracted folder default.xbe with XBEH magic; bad magic rejected */
    media_probe_classify("E:\\Games\\Halo\\default.xbe", 0, xbeh, 0, 0, &r);
    eq("folder_ok", r.kind, MEDIA_FOLDER);
    media_probe_classify("E:\\Games\\Halo\\default.xbe", 0, junk, 0, 0, &r);
    eq("folder_bad_magic", r.kind, MEDIA_ERR_INVALID);

    /* 4. .cci hard rejected by suffix (case-insensitive) OR CCIM magic */
    media_probe_classify("E:\\Games\\Halo\\halo.CCI", 0, junk, pvd, sizeof(pvd), &r);
    eq("cci_suffix", r.kind, MEDIA_ERR_CCI);
    media_probe_classify("E:\\Games\\Halo\\halo.iso", 0, ccim, pvd, sizeof(pvd), &r);
    eq("cci_magic", r.kind, MEDIA_ERR_CCI);

    /* 5. Truncated PVD, mismatched tail signature, or root_sector < 32 rejected */
    media_probe_classify("E:\\Games\\Halo\\halo.iso", 0, junk, pvd, 1024u, &r);
    eq("pvd_short", r.kind, MEDIA_ERR_INVALID);
    pvd[0x7EC] = 'X';
    media_probe_classify("E:\\Games\\Halo\\halo.iso", 0, junk, pvd, sizeof(pvd), &r);
    eq("pvd_bad_tail", r.kind, MEDIA_ERR_INVALID);
    make_pvd(pvd, 16u, 2048u);
    media_probe_classify("E:\\Games\\Halo\\halo.iso", 0, junk, pvd, sizeof(pvd), &r);
    eq("pvd_low_rsec", r.kind, MEDIA_ERR_INVALID);

    /* 6. Folder-boot (main.c path): bare folder + GAME_NAME + magic; .cci folder rejected */
    media_probe_classify_folder("E:\\Games\\Halo", "default.xbe", xbeh, &r);
    eq("fb_ok", r.kind, MEDIA_FOLDER);
    media_probe_classify_folder("\\Device\\Harddisk0\\Partition1\\Games\\Halo", "default.xbe", xbeh, &r);
    eq("fb_hdd_ok", r.kind, MEDIA_FOLDER);
    media_probe_classify_folder("E:\\Games\\Halo", "default.xbe", junk, &r);
    eq("fb_bad_magic", r.kind, MEDIA_ERR_INVALID);
    media_probe_classify_folder("E:\\Games\\Halo", "default.xbe", 0, &r);
    eq("fb_no_magic", r.kind, MEDIA_ERR_INVALID);
    media_probe_classify_folder("E:\\Games\\Halo", "default.xbe", ccim, &r);
    eq("fb_ccim_magic", r.kind, MEDIA_ERR_CCI);
    media_probe_classify_folder("E:\\Games\\halo.CCI", "default.xbe", xbeh, &r);
    eq("fb_cci_path", r.kind, MEDIA_ERR_CCI);
    /* the old main.c bug: bare folder to media_probe_classify must NOT be what folder boot relies on */
    media_probe_classify("E:\\Games\\Halo", 0, xbeh, 0, 0, &r);
    eq("bare_folder_not_xbe", r.kind, MEDIA_ERR_INVALID);

    if (fails) return 1;
    printf("OK launcher_media_probe\n");
    return 0;
}
`

func TestLauncherMediaProbe(t *testing.T) {
	if _, err := exec.LookPath("gcc"); err != nil {
		t.Skip("gcc not on PATH")
	}
	dir := t.TempDir()
	src := filepath.Join(dir, "driver.c")
	bin := filepath.Join(dir, "driver")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	if err := os.WriteFile(src, []byte(launcherMediaProbeDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	inc := filepath.Join("..", "..", "loader", "probe1")
	cmd := exec.Command("gcc", "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I"+inc, src, "-o", bin)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("run failed: %v\n%s", err, out)
	}
}
