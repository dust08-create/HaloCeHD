package hosttest

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"
)

// #857 (S2 of #772, the save scanner). The rules of src/sv_scan.h run here as the console's own code, the way sv_path_test.go runs sv_path.h: this test compiles
// that very header with the PC's C compiler behind a driver that feeds it tables (folder names, SaveMeta.xbx texts, folder listings, duplicate pairs, summaries)
// and compares the answers with the expected values written below. Nothing is re-implemented in Go.

const svsDriver = `
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <stdint.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
#include "sv_scan.h"

static int hexv(int c) { return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c - 'A' + 10; }
static u32 unhex(const char *s, u8 *o, u32 cap) { u32 n = 0; while (s[0] && s[1] && n < cap) { o[n++] = (u8)(hexv(s[0]) * 16 + hexv(s[1])); s += 2; } return n; }
static char *tab(char **p) { char *s = *p, *t = strchr(s, '\t'); if (t) { *t = 0; *p = t + 1; } else *p = s + strlen(s); return s; }

/* one record text: drv,name,kind,szmeta,szmain,szbin,flo,fhi,mlo,mhi,flags (numbers decimal) */
static void rec(struct svs_rec *r, char *t)
{
    char *f[11]; int i;
    memset(r, 0, sizeof *r);
    for (i = 0; i < 11; i++) { f[i] = t; t = strchr(t, ','); if (t) *t++ = 0; else t = f[i] + strlen(f[i]); }
    r->drv = (u8)atoi(f[0]); memcpy(r->name, f[1], 12); r->kind = (u8)atoi(f[2]);
    r->szmeta = (u32)strtoul(f[3], 0, 10); r->szmain = (u32)strtoul(f[4], 0, 10); r->szbin = (u32)strtoul(f[5], 0, 10);
    r->flo = (u32)strtoul(f[6], 0, 10); r->fhi = (u32)strtoul(f[7], 0, 10); r->mlo = (u32)strtoul(f[8], 0, 10); r->mhi = (u32)strtoul(f[9], 0, 10);
    r->flags = (u8)atoi(f[10]);
}

int main(void)
{
    static struct svs_rec R[SVS_NREC]; static struct svs_drv D[SVS_NPART];
    char line[8192];
    while (fgets(line, sizeof line, stdin)) {
        char *p = line, *cmd, *a, *b, *c;
        size_t n = strlen(line);
        while (n && (line[n - 1] == '\n' || line[n - 1] == '\r')) line[--n] = 0;
        cmd = tab(&p);
        if (!strcmp(cmd, "hex")) { a = tab(&p); printf("%u\n", svs_hex12(a, (u32)strlen(a))); }
        else if (!strcmp(cmd, "part")) { u32 i = (u32)atoi(tab(&p)); u32 pt = svs_part(i); printf("%u %c\n", pt, (char)svs_letter(pt)); }
        else if (!strcmp(cmd, "letter")) { u32 pt = (u32)atoi(tab(&p)); printf("%u\n", svs_letter(pt)); }
        else if (!strcmp(cmd, "label")) {                         /* label<TAB>hexbytes<TAB>cap */
            u8 d[512]; char o[64]; u32 m, cap; a = tab(&p); cap = (u32)atoi(tab(&p));
            m = unhex(a, d, sizeof d); m = svs_label(d, m, o, cap); printf("%u %s\n", m, o);
        }
        else if (!strcmp(cmd, "list")) {                          /* list<TAB>name,size,tlo,thi;name,size,tlo,thi... : the entries of one save folder */
            struct svs_rec r; char *e;
            memset(&r, 0, sizeof r);
            for (a = tab(&p); *a; ) {
                char *nm, *sz, *tl, *th; e = strchr(a, ';'); if (e) *e++ = 0; else e = a + strlen(a);
                nm = a; sz = strchr(nm, ','); *sz++ = 0; tl = strchr(sz, ','); *tl++ = 0; th = strchr(tl, ','); *th++ = 0;
                svs_entry(&r, nm, (u32)strlen(nm), (u32)strtoul(sz, 0, 10), (u32)strtoul(tl, 0, 10), (u32)strtoul(th, 0, 10));
                a = e;
            }
            svs_sized(&r);
            printf("%u %u %u %u %u %u %u\n", r.kind, r.flags, r.szmeta, r.szmain, r.szbin, r.mlo, r.mhi);
        }
        else if (!strcmp(cmd, "any")) { u8 d[16]; u32 m; a = tab(&p); m = unhex(a, d, sizeof d); printf("%u\n", svs_any(d, m)); }
        else if (!strcmp(cmd, "dedup") || !strcmp(cmd, "sum")) {  /* records separated by spaces; sum: the drive table is built from the drv field (0.. in order) */
            u32 nr = 0, i, nd = 0, dd; int sum = !strcmp(cmd, "sum");
            a = tab(&p);
            for (a = strtok(a, " "); a && nr < SVS_NREC; a = strtok(0, " ")) rec(&R[nr++], a);
            dd = svs_dedup(R, nr);
            if (!sum) { printf("%u:", dd); for (i = 0; i < nr; i++) printf(" %u", R[i].flags); printf("\n"); continue; }
            memset(D, 0, sizeof D);
            for (i = 0; i < nr; i++) {
                u32 k = R[i].drv;
                if (k + 1 > nd) nd = k + 1;
                if (!D[k].nrec) D[k].first = (u16)i;
                D[k].nrec++;
            }
            for (i = 0; i < nd; i++) { svs_sum(&D[i], R); printf("%u %u %u %u %u %u %u\n", D[i].nprof, D[i].ngt, D[i].ndmg, D[i].ncamp, D[i].ndup, D[i].newhi, D[i].newlo); }
            (void)b; (void)c;
        }
        else if (!strcmp(cmd, "valid")) { struct svs_rec r; memset(&r, 0, sizeof r); r.flags = (u8)atoi(tab(&p)); printf("%u\n", svs_valid(&r)); }
        else if (!strcmp(cmd, "sizes")) printf("%u %u %u\n", (u32)sizeof(struct svs_rec), (u32)sizeof(struct svs_drv), (u32)sizeof(struct svs_hdr));
        else puts("bad");
    }
    return 0;
}
`

func buildSvsDriver(t *testing.T) string {
	t.Helper()
	src, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	c := filepath.Join(dir, "drv.c")
	if err := os.WriteFile(c, []byte(svsDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "drv")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-Wall", "-Werror", "-O1", "-I", src, "-o", exe, c)
		cmd.Env = append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		out, err := cmd.CombinedOutput()
		if err == nil {
			return exe
		}
		fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
	}
	t.Fatalf("no host C compiler built src/sv_scan.h with the test driver (set H7_HOST_CC to one that has the C library headers):\n%s", tried.String())
	return ""
}

// utf16 is the text of a SaveMeta.xbx: UTF-16 little endian, with the byte order mark when bom is set, as hex
func utf16hex(bom bool, s string) string {
	var b strings.Builder
	if bom {
		b.WriteString("fffe")
	}
	for _, r := range s {
		fmt.Fprintf(&b, "%02x%02x", r&0xFF, r>>8)
	}
	return b.String()
}
func asciihex(s string) string {
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		fmt.Fprintf(&b, "%02x", s[i])
	}
	return b.String()
}

func svsAsk(t *testing.T, exe string, lines []string) []string {
	t.Helper()
	got := runSvDriver(t, exe, "x", strings.Join(lines, "\n")+"\n")
	if len(got) != len(lines) {
		t.Fatalf("%d answers for %d lines:\n%v", len(got), len(lines), got)
	}
	return got
}

func TestSaveScanLayoutAndDrives(t *testing.T) {
	exe := buildSvsDriver(t)
	// the sizes tools/xbx/cmd_saves.go decodes
	if g := svsAsk(t, exe, []string{"sizes"})[0]; g != "64 40 64" {
		t.Errorf("record / drive / header sizes %q, want 64 40 64", g)
	}
	// E: is partition 1, C: is 2, then F: .. N: are 6 .. 14 (3 to 5 are the X Y Z caches, 0 the raw disk)
	want := []string{"1 E", "2 C", "6 F", "7 G", "8 H", "9 I", "10 J", "11 K", "12 L", "13 M", "14 N"}
	var in []string
	for i := range want {
		in = append(in, fmt.Sprintf("part\t%d", i))
	}
	for i, g := range svsAsk(t, exe, in) {
		if g != want[i] {
			t.Errorf("drive index %d -> %q, want %q", i, g, want[i])
		}
	}
	for part, w := range map[int]string{0: "0", 3: "0", 4: "0", 5: "0", 15: "0", 6: "70"} {
		if g := svsAsk(t, exe, []string{fmt.Sprintf("letter\t%d", part)})[0]; g != w {
			t.Errorf("letter of partition %d -> %s, want %s", part, g, w)
		}
	}
}

func TestSaveScanFolderNames(t *testing.T) {
	exe := buildSvsDriver(t)
	cases := []struct {
		name string
		want string
	}{
		{"0123456789ab", "1"}, {"0123456789AB", "1"}, {"abcdefABCDEF", "1"}, {"000000000000", "1"},
		{"0123456789a", "0"}, {"0123456789abc", "0"}, {"0123456789ag", "0"}, {"0123456789a ", "0"}, {"NICKNAME.XBN", "0"}, {"", "0"}, {"4D530004", "0"},
	}
	var in []string
	for _, c := range cases {
		in = append(in, "hex\t"+c.name)
	}
	for i, g := range svsAsk(t, exe, in) {
		if g != cases[i].want {
			t.Errorf("hex12(%q) = %s, want %s", cases[i].name, g, cases[i].want)
		}
	}
}

func TestSaveScanSaveMeta(t *testing.T) {
	exe := buildSvsDriver(t)
	cases := []struct {
		name, hex, want string
		cap             int
	}{
		{"UTF-16 with the mark", utf16hex(true, "Name=ALEX\r\nNoCopy\r\n"), "4 ALEX", 20},
		{"UTF-16 without the mark", utf16hex(false, "Name=Sam\r\n"), "3 Sam", 20},
		{"name key in lower case", utf16hex(true, "name=kim\r\n"), "3 kim", 20},
		{"the name is not on the first line", utf16hex(true, "NoCopy\r\nName=Bo\r\n"), "2 Bo", 20},
		{"8 bit text", asciihex("Name=PLAYER 1\r\nNoCopy\r\n"), "8 PLAYER 1", 20},
		{"8 bit text, key on the second line", asciihex("Title=x\r\nName=Zed\n"), "3 Zed", 20},
		{"cut to the buffer", utf16hex(true, "Name=ABCDEFGHIJKLMNOPQRSTUVWXYZ\r\n"), "19 ABCDEFGHIJKLMNOPQRS", 20},
		{"no name", utf16hex(true, "NoCopy\r\n"), "0 ", 20},
		{"empty file", "", "0 ", 20},
		{"one byte", "4e", "0 ", 20},
		{"truncated key", utf16hex(true, "Nam"), "0 ", 20},
		{"a character that is not ASCII", utf16hex(true, "Name=AéB\r\n"), "3 A?B", 20},
		{"the end of the file ends the name", utf16hex(true, "Name=END"), "3 END", 20},
		{"a NUL ends the name", utf16hex(true, "Name=AB") + "0000" + utf16hex(false, "CD"), "2 AB", 20},
	}
	var in []string
	for _, c := range cases {
		in = append(in, fmt.Sprintf("label\t%s\t%d", c.hex, c.cap))
	}
	for i, g := range svsAsk(t, exe, in) {
		if g != cases[i].want {
			t.Errorf("%s: %q, want %q", cases[i].name, g, cases[i].want)
		}
	}
}

func TestSaveScanFolderListing(t *testing.T) {
	exe := buildSvsDriver(t)
	// output: kind flags szmeta szmain szbin mlo mhi ; kinds 0 none 1 profile 2 game type; flags META 1, MAIN 2, BIN 8
	cases := []struct {
		name, list, want string
	}{
		{"a profile with a campaign save", "SaveMeta.xbx,60,1,2;blam.sav,512,100,200;savegame.bin,3670016,5,6", "1 11 60 512 3670016 100 200"},
		{"a profile that has not saved", "SaveMeta.xbx,60,1,2;blam.sav,512,100,200;savegame.bin,3670016,5,6;extra.tmp,1,1,1", "1 11 60 512 3670016 100 200"},
		{"a game type", "SaveMeta.xbx,60,1,2;blam.lst,512,7,8", "2 3 60 512 0 7 8"},
		{"upper case names (FATX does not care)", "SAVEMETA.XBX,60,1,2;BLAM.SAV,512,3,4", "1 3 60 512 0 3 4"},
		{"the blam file is not 512 bytes", "SaveMeta.xbx,60,1,2;blam.sav,500,3,4", "1 1 60 500 0 3 4"},
		{"no SaveMeta.xbx", "blam.sav,512,3,4", "1 2 0 512 0 3 4"},
		{"no blam file", "SaveMeta.xbx,60,1,2", "0 1 60 0 0 0 0"},
		{"campaign file of the wrong size", "SaveMeta.xbx,60,1,2;blam.sav,512,3,4;savegame.bin,1000,5,6", "1 3 60 512 1000 3 4"},
		{"a game type never has the campaign flag", "SaveMeta.xbx,60,1,2;blam.lst,512,3,4;savegame.bin,3670016,5,6", "2 3 60 512 3670016 3 4"},
		{"both blam files: the first one wins", "SaveMeta.xbx,60,1,2;blam.sav,512,3,4;blam.lst,512,7,8", "1 3 60 512 0 3 4"},
		{"empty folder", "", "0 0 0 0 0 0 0"},
		{"a prefix of a name is not the name", "SaveMeta.xb,60,1,2;blam.sa,512,3,4;savegame.bi,3670016,5,6", "0 0 0 0 0 0 0"},
		{"a longer name is not the name", "SaveMeta.xbx2,60,1,2;blam.sav.old,512,3,4", "0 0 0 0 0 0 0"},
	}
	var in []string
	for _, c := range cases {
		in = append(in, "list\t"+c.list)
	}
	for i, g := range svsAsk(t, exe, in) {
		if g != cases[i].want {
			t.Errorf("%s: %q, want %q", cases[i].name, g, cases[i].want)
		}
	}
}

// D-arch-316: a save is valid by STRUCTURE only (SaveMeta.xbx read, blam file of 512 bytes read); there is no signature, no key and no 'not verifiable' state
func TestSaveScanStructure(t *testing.T) {
	exe := buildSvsDriver(t)
	for _, c := range []struct{ hex, want string }{{"", "0"}, {"00000000000000000000000000000000", "0"}, {"0000000000000000000000000000000100", "1"}, {"01", "1"}} {
		if g := svsAsk(t, exe, []string{"any\t" + c.hex})[0]; g != c.want {
			t.Errorf("any(%q) = %s, want %s", c.hex, g, c.want)
		}
	}
	// valid = META (1) and MAIN (2); every other bit is irrelevant, the retired signature bits 0x04 and 0x40 included
	for f, w := range map[int]string{3: "1", 3 | 0x04: "1", 3 | 0x40: "1", 3 | 0x20: "1", 0xFF: "1", 1: "0", 2: "0", 0: "0", 0x04: "0", 0x40: "0", 0x7C: "0"} {
		if g := svsAsk(t, exe, []string{fmt.Sprintf("valid\t%d", f)})[0]; g != w {
			t.Errorf("valid(flags %#x) = %s, want %s", f, g, w)
		}
	}
}

// #857 review: the scanner stays read-only. A source test: sv_scan.c calls only the open, list, read and close layer of fsx.c, and opens only with the two read accesses.
func TestSaveScanSourceIsReadOnly(t *testing.T) {
	b, err := os.ReadFile(filepath.Join("..", "..", "src", "sv_scan.c"))
	if err != nil {
		t.Fatal(err)
	}
	src := string(b)
	for _, bad := range []string{"fx_setinfo", "fx_rename", "fx_rm", "fx_unlink", "fx_flush", "fx_io(", "fx_aread", "FILE_OVERWRITE", "FILE_CREATE", "0x40000000", "kx_export", "0x15BA5", "0x15BE3", "0x15BFD", "0x1D6750", "1D6750", "SIGKEY", "FX_KS"} {
		if strings.Contains(src, bad) {
			t.Errorf("src/sv_scan.c mentions %q: the scanner must not write, rename, delete or flush", bad)
		}
	}
	allowed := map[string]bool{"fx_each": true, "fx_open": true, "fx_close": true, "fx_rd": true, "fx_dbuf": true, "fx_last": true}
	for _, m := range regexp.MustCompile(`\bfx_[a-z_]+`).FindAllString(src, -1) {
		if !allowed[m] {
			t.Errorf("src/sv_scan.c uses %s (read-only layer: fx_each, fx_open, fx_close, fx_rd)", m)
		}
	}
	opens := regexp.MustCompile(`fx_open\(([^;]*)\)`).FindAllStringSubmatch(src, -1)
	if len(opens) != 1 || !strings.Contains(opens[0][1], "0x80100000u") || !strings.Contains(opens[0][1], "1 /* FILE_OPEN */") {
		t.Errorf("sv_scan.c must open with exactly one fx_open: access 0x80100000u, disposition FILE_OPEN; found %v", opens)
	}
	// fx_each opens folders with 0x00100001 and FILE_OPEN: the same test on its definition
	f, err := os.ReadFile(filepath.Join("..", "..", "src", "fsx.c"))
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(f), "if (fx_open(p, n, &h, 0x00100001u, 1, 0x21, 0x10) < 0) return 0xFFFFFFFFu;") {
		t.Error("fx_each no longer opens a folder with access 0x00100001 and disposition OPEN: the scanner's read-only claim needs a new look")
	}
}

// rec text: drv,name,kind,szmeta,szmain,szbin,flo,fhi,mlo,mhi,flags
func TestSaveScanDedup(t *testing.T) {
	exe := buildSvsDriver(t)
	const valid = 7 // META | MAIN | SIG
	r := func(drv int, name string, kind, szbin, flo, mlo, flags int) string {
		return fmt.Sprintf("%d,%s,%d,60,512,%d,%d,1,%d,1,%d", drv, name, kind, szbin, flo, mlo, flags)
	}
	cases := []struct {
		name string
		recs []string
		want string
	}{
		{"one folder under two drives (a Cerbios redirect)", []string{r(0, "0123456789ab", 1, 0, 10, 20, valid), r(1, "0123456789ab", 1, 0, 10, 20, valid)}, "1: 7 39"},
		{"the same name, another time", []string{r(0, "0123456789ab", 1, 0, 10, 20, valid), r(1, "0123456789ab", 1, 0, 10, 21, valid)}, "0: 7 7"},
		{"the same name, another folder time", []string{r(0, "0123456789ab", 1, 0, 10, 20, valid), r(1, "0123456789ab", 1, 0, 11, 20, valid)}, "0: 7 7"},
		{"the same name, another campaign size", []string{r(0, "0123456789ab", 1, 0, 10, 20, valid), r(1, "0123456789ab", 1, 3670016, 10, 20, valid)}, "0: 7 7"},
		{"the same name, another kind", []string{r(0, "0123456789ab", 1, 0, 10, 20, valid), r(1, "0123456789ab", 2, 0, 10, 20, valid)}, "0: 7 7"},
		{"names differ in case only", []string{r(0, "ABCDEF012345", 1, 0, 10, 20, valid), r(1, "abcdef012345", 1, 0, 10, 20, valid)}, "1: 7 39"},
		{"another name", []string{r(0, "0123456789ab", 1, 0, 10, 20, valid), r(1, "0123456789ac", 1, 0, 10, 20, valid)}, "0: 7 7"},
		{"two folders of ONE drive are never duplicates of each other", []string{r(0, "0123456789ab", 1, 0, 10, 20, valid), r(0, "0123456789ab", 1, 0, 10, 20, valid)}, "0: 7 7"},
		{"three drives: the third repeats the first", []string{r(0, "0123456789ab", 1, 0, 10, 20, valid), r(1, "000000000001", 1, 0, 10, 20, valid), r(2, "0123456789ab", 1, 0, 10, 20, valid)}, "1: 7 7 39"},
		{"damaged copies repeat too", []string{r(0, "0123456789ab", 1, 0, 10, 20, 3), r(1, "0123456789ab", 1, 0, 10, 20, 3)}, "1: 3 35"},
		{"nothing", nil, "0:"},
	}
	var in []string
	for _, c := range cases {
		in = append(in, "dedup\t"+strings.Join(c.recs, " "))
	}
	for i, g := range svsAsk(t, exe, in) {
		if g != cases[i].want {
			t.Errorf("%s: %q, want %q", cases[i].name, g, cases[i].want)
		}
	}
}

func TestSaveScanSummary(t *testing.T) {
	exe := buildSvsDriver(t)
	const (
		valid = 7        // META | MAIN | SIG
		camp  = 8 | 0x10 // BIN | BINDATA
	)
	r := func(drv int, name string, kind, szbin, mlo, mhi, flags int) string {
		return fmt.Sprintf("%d,%s,%d,60,512,%d,5,5,%d,%d,%d", drv, name, kind, szbin, mlo, mhi, flags)
	}
	// output per drive: nprof ngt ndmg ncamp ndup newhi newlo
	t.Run("one drive", func(t *testing.T) {
		recs := []string{
			r(0, "000000000001", 1, 3670016, 100, 9, valid|camp), // a profile with a campaign save
			r(0, "000000000002", 1, 3670016, 300, 9, valid|8),    // its campaign file is still empty: not counted
			r(0, "000000000003", 2, 0, 50, 10, valid),            // a game type, the newest
			r(0, "000000000004", 1, 0, 400, 12, 1),               // damaged: no 512 byte blam file (newest, but does not count)
			r(0, "000000000005", 1, 0, 1, 1, 3),                  // structure only: valid whatever its signature bits
		}
		got := svsAsk(t, exe, []string{"sum\t" + strings.Join(recs, " ")})
		if got[0] != "3 1 1 1 0 10 50" {
			t.Errorf("summary %q, want %q", got[0], "3 1 1 1 0 10 50")
		}
	})
	t.Run("two drives, a duplicate between them", func(t *testing.T) {
		recs := []string{
			r(0, "000000000001", 1, 3670016, 100, 9, valid|camp),
			r(0, "000000000002", 2, 0, 50, 8, valid),
			r(1, "000000000001", 1, 3670016, 100, 9, valid|camp), // the same folder, seen again
			r(1, "000000000009", 1, 0, 70, 20, valid),            // only here
			r(1, "00000000000a", 1, 0, 70, 20, 1),                // damaged
		}
		want := []string{"1 1 0 1 0 9 100", "1 0 1 0 1 20 70"}
		// the driver prints one line per drive, so read both lines directly
		out := runSvDriver(t, exe, "x", "sum\t"+strings.Join(recs, " ")+"\n")
		if len(out) != 2 || out[0] != want[0] || out[1] != want[1] {
			t.Errorf("summary %v, want %v", out, want)
		}
	})
	t.Run("an empty drive is all zero", func(t *testing.T) {
		out := runSvDriver(t, exe, "x", "sum\t"+r(1, "000000000001", 1, 0, 5, 5, valid)+"\n")
		if len(out) != 2 || out[0] != "0 0 0 0 0 0 0" || out[1] != "1 0 0 0 0 5 5" {
			t.Errorf("summary %v", out)
		}
	})
}

// Regression test for real-hardware bug: svs_list() ends on svs_base(part, "TDATA"), so svs_do_rec() MUST
// reset svs_pb back to svs_base(part, "UDATA") before calling svs_sub(); otherwise every save is opened under
// TDATA (0xC000003A) and marked damaged. Compiles and runs the real src/sv_scan.c state machine (svs_step).
const svsScanCDriver = `
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef int32_t s32;

/* minimal FXE_* layout matching src/fsx.c */
struct fake_fxe { u32 attr; uint64_t mtime; u32 size; u32 nlen; char name[48]; };
#define FXE_ATTR(e)  (((const struct fake_fxe *)(e))->attr)
#define FXE_TIME(e)  (((const struct fake_fxe *)(e))->mtime)
#define FXE_SIZE(e)  (((const struct fake_fxe *)(e))->size)
#define FXE_NLEN(e)  (((const struct fake_fxe *)(e))->nlen)
#define FXE_NAME(e)  (((const struct fake_fxe *)(e))->name)

static u32 str_cat(char *dst, u32 k, const char *s) { while (*s) dst[k++] = *s++; dst[k] = 0; return k; }
static u32 fx_last;
u32 svi_active;
static int bad_tdata_sub;

struct fake_file { const char *path; const u8 *data; u32 len; };
static const u8 meta_e[] = "Name=CHIEF\r\n";
static const u8 meta_f[] = "Name=SPARTAN\r\n";
static u8 blam512[512];
static u8 bin16[16] = { 1, 2, 3, 4 };

static const struct fake_file FILES[] = {
    { "\\Device\\Harddisk0\\Partition1\\UDATA\\4D530004\\17801B271AC3\\SaveMeta.xbx", meta_e, sizeof(meta_e) - 1 },
    { "\\Device\\Harddisk0\\Partition1\\UDATA\\4D530004\\17801B271AC3\\blam.sav",     blam512, 512 },
    { "\\Device\\Harddisk0\\Partition1\\UDATA\\4D530004\\17801B271AC3\\savegame.bin", bin16, 16 },
    { "\\Device\\Harddisk0\\Partition6\\UDATA\\4D530004\\AABBCCDDEEFF\\SaveMeta.xbx", meta_f, sizeof(meta_f) - 1 },
    { "\\Device\\Harddisk0\\Partition6\\UDATA\\4D530004\\AABBCCDDEEFF\\blam.sav",     blam512, 512 },
    { "\\Device\\Harddisk0\\Partition6\\UDATA\\4D530004\\AABBCCDDEEFF\\savegame.bin", bin16, 16 },
};

static s32 fx_open(const char *p, u32 pn, void **h, u32 acc, u32 disp, u32 opt, u32 attr)
{
    (void)acc; (void)disp; (void)opt; (void)attr;
    for (size_t i = 0; i < sizeof(FILES) / sizeof(FILES[0]); i++) {
        if (strlen(FILES[i].path) == pn && memcmp(FILES[i].path, p, pn) == 0) {
            *h = (void *)&FILES[i];
            fx_last = 0;
            return 0;
        }
    }
    if (strstr(p, "\\TDATA\\4D530004\\")) bad_tdata_sub++;
    fx_last = 0xC000003Au;
    return (s32)0xC000003Au;
}
static u32 fx_rd(void *h, void *buf, u32 n)
{
    const struct fake_file *f = (const struct fake_file *)h;
    u32 got = n < f->len ? n : f->len;
    memcpy(buf, f->data, got);
    return got;
}
static void fx_close(void *h) { (void)h; }

static u32 emit_ent(u32 (*cb)(const u8 *, void *), void *ctx, u32 attr, uint64_t mtime, u32 size, const char *nm)
{
    struct fake_fxe e;
    memset(&e, 0, sizeof e);
    e.attr = attr; e.mtime = mtime; e.size = size; e.nlen = (u32)strlen(nm);
    memcpy(e.name, nm, e.nlen);
    cb((const u8 *)&e, ctx);
    return 1u;
}

static u32 fx_each(const char *p, u32 pn, u32 (*cb)(const u8 *, void *), void *ctx, u32 max)
{
    char path[160]; (void)max;
    if (pn >= sizeof path) return 0xFFFFFFFFu;
    memcpy(path, p, pn); path[pn] = 0;
    if (!strcmp(path, "\\Device\\Harddisk0\\Partition1\\UDATA\\4D530004")) {
        fx_last = 0;
        return emit_ent(cb, ctx, 0x10, 1000, 0, "17801B271AC3");
    }
    if (!strcmp(path, "\\Device\\Harddisk0\\Partition1\\TDATA\\4D530004")) {
        fx_last = 0;
        return emit_ent(cb, ctx, 0x20, 1000, 16, "cache.dat");
    }
    if (!strcmp(path, "\\Device\\Harddisk0\\Partition1\\UDATA\\4D530004\\17801B271AC3")) {
        fx_last = 0;
        emit_ent(cb, ctx, 0x20, 2000, sizeof(meta_e) - 1, "SaveMeta.xbx");
        emit_ent(cb, ctx, 0x20, 2000, 512, "blam.sav");
        emit_ent(cb, ctx, 0x20, 2000, 0x380000u, "savegame.bin");
        return 3u;
    }
    if (!strcmp(path, "\\Device\\Harddisk0\\Partition6\\UDATA\\4D530004")) {
        fx_last = 0;
        return emit_ent(cb, ctx, 0x10, 3000, 0, "AABBCCDDEEFF");
    }
    if (!strcmp(path, "\\Device\\Harddisk0\\Partition6\\TDATA\\4D530004")) {
        fx_last = 0;
        return emit_ent(cb, ctx, 0x20, 3000, 16, "cache.dat");
    }
    if (!strcmp(path, "\\Device\\Harddisk0\\Partition6\\UDATA\\4D530004\\AABBCCDDEEFF")) {
        fx_last = 0;
        emit_ent(cb, ctx, 0x20, 4000, sizeof(meta_f) - 1, "SaveMeta.xbx");
        emit_ent(cb, ctx, 0x20, 4000, 512, "blam.sav");
        emit_ent(cb, ctx, 0x20, 4000, 0x380000u, "savegame.bin");
        return 3u;
    }
    if (strstr(path, "\\TDATA\\4D530004\\")) bad_tdata_sub++;
    fx_last = 0xC000003Au;
    return 0xFFFFFFFFu;
}

#define SAVES_FOLDER
#define SVS_HOST_TEST
#include "sv_scan.c"

int main(void)
{
    static struct svs_blk blk;
    memset(&blk, 0, sizeof blk);
    svs_b = &blk;
    blk.h.magic = SVS_MAGIC; blk.h.ver = SVS_VER; blk.h.state = SVS_S_RUN;
    for (int guard = 0; guard < 100 && blk.h.state == SVS_S_RUN; guard++) svs_step();
    if (blk.h.state != SVS_S_DONE) { fprintf(stderr, "state=%u\n", blk.h.state); return 1; }
    if (bad_tdata_sub != 0) { fprintf(stderr, "svs_do_rec accessed TDATA %d times!\n", bad_tdata_sub); return 2; }
    if (blk.d[0].nprof != 1 || blk.d[0].ndmg != 0 || blk.d[0].tdata != 1) {
        fprintf(stderr, "E: nprof=%u ndmg=%u tdata=%u\n", blk.d[0].nprof, blk.d[0].ndmg, blk.d[0].tdata);
        return 3;
    }
    if (blk.d[2].nprof != 1 || blk.d[2].ndmg != 0 || blk.d[2].tdata != 1) {
        fprintf(stderr, "F: nprof=%u ndmg=%u tdata=%u\n", blk.d[2].nprof, blk.d[2].ndmg, blk.d[2].tdata);
        return 4;
    }
    if (strcmp(blk.r[0].label, "CHIEF") != 0 || strcmp(blk.r[1].label, "SPARTAN") != 0) {
        fprintf(stderr, "labels: '%s' '%s'\n", blk.r[0].label, blk.r[1].label);
        return 5;
    }
    if (!(blk.r[0].flags & SVF_BINDATA) || !(blk.r[1].flags & SVF_BINDATA)) {
        fprintf(stderr, "flags: %#x %#x\n", blk.r[0].flags, blk.r[1].flags);
        return 6;
    }
    puts("OK");
    return 0;
}
`

func TestSaveScanUdataNotTdata(t *testing.T) {
	src, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	c := filepath.Join(dir, "drv.c")
	if err := os.WriteFile(c, []byte(svsScanCDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "drv")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	var built bool
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-Wall", "-Werror", "-Wno-unused-variable", "-O1", "-I", src, "-o", exe, c)
		cmd.Env = append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		if out, err := cmd.CombinedOutput(); err == nil {
			built = true
			break
		} else {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
		}
	}
	if !built {
		t.Fatalf("no host C compiler built src/sv_scan.c host test:\n%s", tried.String())
	}
	out, err := exec.Command(exe).CombinedOutput()
	if err != nil || strings.TrimSpace(string(out)) != "OK" {
		t.Fatalf("sv_scan.c UDATA/TDATA test failed: %v\n%s", err, out)
	}
}
