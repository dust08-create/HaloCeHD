package main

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
            printf("%u %u %u %u %u %u %u %u\n", r.kind, r.flags, r.szmeta, r.szmain, r.szbin, r.mlo, r.mhi, svs_signed(&r));
        }
        else if (!strcmp(cmd, "sig")) {                           /* sig<TAB>kind<TAB>hex 512 bytes<TAB>hex 20 bytes */
            struct svs_rec r; u8 d[512], g[20]; memset(&r, 0, sizeof r); r.kind = (u8)atoi(tab(&p)); a = tab(&p); b = tab(&p);
            memset(d, 0, sizeof d); unhex(a, d, sizeof d); unhex(b, g, sizeof g);
            printf("%u\n", svs_sig_ok(&r, d, g));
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
            for (i = 0; i < nd; i++) { svs_sum(&D[i], R); printf("%u %u %u %u %u %u %u %u\n", D[i].nprof, D[i].ngt, D[i].ndmg, D[i].ncamp, D[i].ndup, D[i].newhi, D[i].newlo, D[i].nunv); }
            (void)b; (void)c;
        }
        else if (!strcmp(cmd, "valid")) { struct svs_rec r; memset(&r, 0, sizeof r); r.flags = (u8)atoi(tab(&p)); printf("%u\n", svs_valid(&r)); }
        else if (!strcmp(cmd, "unv")) { struct svs_rec r; memset(&r, 0, sizeof r); r.flags = (u8)atoi(tab(&p)); printf("%u\n", svs_unv(&r)); }
        else if (!strcmp(cmd, "key")) {                           /* key<TAB>null | 32 hex digits */
            u32 k[4]; u8 b[16]; a = tab(&p);
            if (!strcmp(a, "null")) { printf("%u\n", svs_key_usable(0)); continue; }
            memset(b, 0, sizeof b); unhex(a, b, sizeof b); memcpy(k, b, sizeof k);
            printf("%u\n", svs_key_usable(k));
        }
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
	// output: kind flags szmeta szmain szbin mlo mhi signed-bytes ; kinds 0 none 1 profile 2 game type; flags META 1, MAIN 2, BIN 8
	cases := []struct {
		name, list, want string
	}{
		{"a profile with a campaign save", "SaveMeta.xbx,60,1,2;blam.sav,512,100,200;savegame.bin,3670016,5,6", "1 11 60 512 3670016 100 200 48"},
		{"a profile that has not saved", "SaveMeta.xbx,60,1,2;blam.sav,512,100,200;savegame.bin,3670016,5,6;extra.tmp,1,1,1", "1 11 60 512 3670016 100 200 48"},
		{"a game type", "SaveMeta.xbx,60,1,2;blam.lst,512,7,8", "2 3 60 512 0 7 8 104"},
		{"upper case names (FATX does not care)", "SAVEMETA.XBX,60,1,2;BLAM.SAV,512,3,4", "1 3 60 512 0 3 4 48"},
		{"the blam file is not 512 bytes", "SaveMeta.xbx,60,1,2;blam.sav,500,3,4", "1 1 60 500 0 3 4 48"},
		{"no SaveMeta.xbx", "blam.sav,512,3,4", "1 2 0 512 0 3 4 48"},
		{"no blam file", "SaveMeta.xbx,60,1,2", "0 1 60 0 0 0 0 0"},
		{"campaign file of the wrong size", "SaveMeta.xbx,60,1,2;blam.sav,512,3,4;savegame.bin,1000,5,6", "1 3 60 512 1000 3 4 48"},
		{"a game type never has the campaign flag", "SaveMeta.xbx,60,1,2;blam.lst,512,3,4;savegame.bin,3670016,5,6", "2 3 60 512 3670016 3 4 104"},
		{"both blam files: the first one wins", "SaveMeta.xbx,60,1,2;blam.sav,512,3,4;blam.lst,512,7,8", "1 3 60 512 0 3 4 48"},
		{"empty folder", "", "0 0 0 0 0 0 0 0"},
		{"a prefix of a name is not the name", "SaveMeta.xb,60,1,2;blam.sa,512,3,4;savegame.bi,3670016,5,6", "0 0 0 0 0 0 0 0"},
		{"a longer name is not the name", "SaveMeta.xbx2,60,1,2;blam.sav.old,512,3,4", "0 0 0 0 0 0 0 0"},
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

func TestSaveScanSignature(t *testing.T) {
	exe := buildSvsDriver(t)
	sig := "0102030405060708090a0b0c0d0e0f1011121314"
	file := func(at int, s string) string { return strings.Repeat("00", at) + s }
	cases := []struct {
		name, kind, data, digest, want string
	}{
		{"profile: signature right after 0x30", "1", file(0x30, sig), sig, "1"},
		{"game type: signature right after 0x68", "2", file(0x68, sig), sig, "1"},
		{"profile with the signature of a game type", "1", file(0x68, sig), sig, "0"},
		{"game type with the signature of a profile", "2", file(0x30, sig), sig, "0"},
		{"one byte differs", "1", file(0x30, strings.Replace(sig, "0102", "0103", 1)), sig, "0"},
		{"the last byte differs", "1", file(0x30, sig[:38]+"15"), sig, "0"},
		{"zeros", "1", "", sig, "0"},
		{"no kind: nothing is signed", "0", file(0x30, sig), sig, "0"},
	}
	var in []string
	for _, c := range cases {
		in = append(in, fmt.Sprintf("sig\t%s\t%s\t%s", c.kind, c.data, c.digest))
	}
	for i, g := range svsAsk(t, exe, in) {
		if g != cases[i].want {
			t.Errorf("%s: %s, want %s", cases[i].name, g, cases[i].want)
		}
	}
	for _, c := range []struct{ hex, want string }{{"", "0"}, {"00000000000000000000000000000000", "0"}, {"0000000000000000000000000000000100", "1"}, {"01", "1"}} {
		if g := svsAsk(t, exe, []string{"any\t" + c.hex})[0]; g != c.want {
			t.Errorf("any(%q) = %s, want %s", c.hex, g, c.want)
		}
	}
	// valid = META and MAIN and SIG: 1 META, 2 MAIN, 4 SIG, 0x40 UNCHK (not verifiable) is NOT valid since the zero-key review (#857)
	for f, w := range map[int]string{7: "1", 3 | 0x40: "0", 3: "0", 5: "0", 6: "0", 7 | 0x20: "1", 0: "0", 0xFF: "1"} {
		if g := svsAsk(t, exe, []string{fmt.Sprintf("valid\t%d", f)})[0]; g != w {
			t.Errorf("valid(flags %#x) = %s, want %s", f, g, w)
		}
	}
	// not verifiable = META and MAIN and UNCHK and not SIG: apart from valid and from damaged
	for f, w := range map[int]string{3 | 0x40: "1", 7 | 0x40: "0", 7: "0", 3: "0", 0x40: "0", 1 | 0x40: "0", 2 | 0x40: "0"} {
		if g := svsAsk(t, exe, []string{fmt.Sprintf("unv\t%d", f)})[0]; g != w {
			t.Errorf("unv(flags %#x) = %s, want %s", f, g, w)
		}
	}
}

// the title's signature key: a null slot or 16 zero bytes (our no-keys kernel, D-arch-314) cannot sign, anything else can
func TestSaveScanKey(t *testing.T) {
	exe := buildSvsDriver(t)
	cases := []struct{ name, key, want string }{
		{"null pointer", "null", "0"},
		{"16 zero bytes (no-keys kernel)", strings.Repeat("00", 16), "0"},
		{"first byte set", "01" + strings.Repeat("00", 15), "1"},
		{"last byte set", strings.Repeat("00", 15) + "80", "1"},
		{"a byte in the middle", strings.Repeat("00", 7) + "ff" + strings.Repeat("00", 8), "1"},
		{"all ones", strings.Repeat("ff", 16), "1"},
	}
	var in []string
	for _, c := range cases {
		in = append(in, "key\t"+c.key)
	}
	for i, g := range svsAsk(t, exe, in) {
		if g != cases[i].want {
			t.Errorf("%s: %s, want %s", cases[i].name, g, cases[i].want)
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
	for _, bad := range []string{"fx_setinfo", "fx_rename", "fx_rm", "fx_unlink", "fx_flush", "fx_io(", "fx_aread", "FILE_OVERWRITE", "FILE_CREATE", "0x40000000", "kx_export"} {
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
			r(0, "000000000004", 1, 0, 400, 12, 3),               // damaged: signature mismatch (newest, but does not count)
			r(0, "000000000005", 1, 0, 1, 1, 3|0x40),             // no key on this kernel: not verifiable, apart from valid and damaged
		}
		got := svsAsk(t, exe, []string{"sum\t" + strings.Join(recs, " ")})
		if got[0] != "2 1 1 1 0 10 50 1" {
			t.Errorf("summary %q, want %q", got[0], "2 1 1 1 0 10 50 1")
		}
	})
	t.Run("a keyless kernel: every complete save is not verifiable, none valid, none damaged", func(t *testing.T) {
		recs := []string{r(0, "000000000001", 1, 0, 5, 5, 3|0x40), r(0, "000000000002", 2, 0, 6, 6, 3|0x40)}
		got := svsAsk(t, exe, []string{"sum\t" + strings.Join(recs, " ")})
		if got[0] != "0 0 0 0 0 0 0 2" {
			t.Errorf("summary %q", got[0])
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
		want := []string{"1 1 0 1 0 9 100 0", "1 0 1 0 1 20 70 0"}
		// the driver prints one line per drive, so read both lines directly
		out := runSvDriver(t, exe, "x", "sum\t"+strings.Join(recs, " ")+"\n")
		if len(out) != 2 || out[0] != want[0] || out[1] != want[1] {
			t.Errorf("summary %v, want %v", out, want)
		}
	})
	t.Run("an empty drive is all zero", func(t *testing.T) {
		out := runSvDriver(t, exe, "x", "sum\t"+r(1, "000000000001", 1, 0, 5, 5, valid)+"\n")
		if len(out) != 2 || out[0] != "0 0 0 0 0 0 0 0" || out[1] != "1 0 0 0 0 5 5 0" {
			t.Errorf("summary %v", out)
		}
	})
}
