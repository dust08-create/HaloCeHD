package main

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

type rootCase struct {
	in   string
	want string // the NT path the console builds, "" = refused
}

var rootCases = []rootCase{
	{"h720dev/xbx/fstest", `\??\D:\h720dev\xbx\fstest`},
	{`h720dev\xbx\fstest`, `\??\D:\h720dev\xbx\fstest`},
	{"H720DEV/XBX/Test1/a/b", `\??\D:\h720dev\xbx\Test1\a\b`},
	{"Z:/h720fs/t1", `\??\Z:\h720fs\t1`},
	{`z:\h720fs\t1`, `\??\Z:\h720fs\t1`},
	{"Z:/H720FS/t1/x", `\??\Z:\h720fs\t1\x`},
	// refused: the places the test must never touch
	{"saves", ""}, {"saves/x", ""}, {"default.xbe", ""}, {"h720dev", ""}, {"h720dev/xbx", ""}, {"h720dev/xbx/", ""},
	{"h720dev/boot/x", ""}, {"h720dev/saves/x", ""}, {"maps/x", ""}, {"C:/h720fs/x", ""}, {"E:/h720fs/x", ""}, {"c:/x", ""},
	{"Z:/", ""}, {"Z:/h720fs", ""}, {"Z:/h720fs/", ""}, {"Z:/other/x", ""}, {"Y:/h720fs/x", ""}, {"D:/h720dev/xbx/x", ""}, {"/h720dev/xbx/x", ""},
	// refused: names that climb out or are not plain
	{"h720dev/xbx/../saves", ""}, {"h720dev/xbx/..", ""}, {"h720dev/xbx/.hidden", ""}, {"h720dev/xbx/a/../b", ""}, {"h720dev/xbx/a//b", ""},
	{"h720dev/xbx/a/", ""}, {"h720dev/xbx/a/b/c/d", ""}, {"h720dev/xbx/a:b", ""}, {"h720dev/xbx/a*b", ""}, {"h720dev/xbx/a?b", ""},
	{"h720dev/xbx/a\"b", ""}, {"h720dev/xbx/a<b", ""}, {"h720dev/xbx/a>b", ""}, {"h720dev/xbx/a|b", ""}, {"h720dev/xbx/a\tb", ""},
	{"h720dev/xbx/" + strings.Repeat("x", 38), `\??\D:\h720dev\xbx\` + strings.Repeat("x", 38)},
	{"h720dev/xbx/" + strings.Repeat("x", 39), ""},
	{"z:/h720fs/" + strings.Repeat("y", 70), ""}, // over the 38 part cap and the 80 character cap
	{"h720dev/xbxx/a", ""}, {"h720dev/xbx.old/a", ""}, {"h720devx/xbx/a", ""}, {"", ""},
}

func TestFsTestRootRule(t *testing.T) {
	for _, c := range rootCases {
		got, err := fsTestRoot(c.in)
		if (c.want == "") != (err != nil) {
			t.Errorf("fsTestRoot(%q) = %q, %v; want refused=%v", c.in, got, err, c.want == "")
		}
	}
}

// TestConsoleFsHelpers compiles the console's own pure helpers (the text of src/dev/xl/xf.c between XF_PURE_BEGIN and XF_PURE_END, not a copy)
// with a host clang and runs: the scratch-root rule on the same table as the Go rule (the NT path it builds, character for character), the pattern,
// the byte compare and the listing compare. Skipped when no host clang is installed.
func TestConsoleFsHelpers(t *testing.T) {
	cc, err := exec.LookPath("clang")
	if err != nil {
		if p := `C:\Program Files\LLVM\bin\clang.exe`; exists(p) {
			cc = p
		} else {
			t.Skip("no host clang: the rule is checked on the gate machine")
		}
	}
	src, err := os.ReadFile(filepath.Join("..", "..", "src", "dev", "xl", "xf.c"))
	if err != nil {
		t.Fatal(err)
	}
	s := string(src)
	i, j := strings.Index(s, "/* XF_PURE_BEGIN"), strings.Index(s, "/* XF_PURE_END")
	if i < 0 || j < i {
		t.Fatal("XF_PURE_BEGIN .. XF_PURE_END not found in xf.c")
	}
	body := s[i:j]
	for _, f := range []string{"xf_root(", "xf_pat(", "xf_cmp(", "xf_spec(", "xf_devname(", "xf_known("} {
		if !strings.Contains(body, f) {
			t.Fatalf("%s is not in the cut-out text", f)
		}
	}
	var h strings.Builder
	h.WriteString("typedef unsigned int u32; typedef unsigned char u8;\n#define XLF static\n")
	h.WriteString(body)
	h.WriteString("struct rc { const char *in; const char *want; };\nstatic const struct rc rcs[] = {\n")
	for _, c := range rootCases {
		fmt.Fprintf(&h, "  { %s, %s },\n", fsCStr(c.in), fsCStr(c.want))
	}
	h.WriteString(`};
static u32 same(const char *a, const char *b) { while (*a && *a == *b) { a++; b++; } return *a == *b; }
static u32 slen(const char *a) { u32 n = 0; while (a[n]) n++; return n; }
static u8 bufa[50000], bufb[50000];
static struct xf_ent ents[4];
static void ent(struct xf_ent *e, const char *n, u32 size, u32 dir) { u32 i; for (i = 0; n[i]; i++) e->nm[i] = n[i]; e->nm[i] = 0; e->size = size; e->dir = dir; }
int main(void)
{
    u32 i, k; char o[160];
    for (i = 0; i < sizeof rcs / sizeof rcs[0]; i++) {
        u32 n = xf_root(o, (const u8 *)rcs[i].in, slen(rcs[i].in));
        if (rcs[i].want[0] == 0) { if (n) return 1000 + (int)i; }
        else if (n != slen(rcs[i].want) || !same(o, rcs[i].want)) return 2000 + (int)i;
    }
    for (i = 0; i < 50000; i++) { bufa[i] = xf_pat(7, i); bufb[i] = xf_pat(7, i); }
    if (xf_cmp(bufa, bufb, 50000) != 0xFFFFFFFFu) return 1;
    if (xf_cmp(bufa, bufb, 0) != 0xFFFFFFFFu) return 2;
    { static const u32 pos[] = { 0, 1, 4095, 4096, 16383, 16384, 44999, 49999 };
      for (k = 0; k < sizeof pos / sizeof pos[0]; k++) { bufb[pos[k]] ^= 0x01; if (xf_cmp(bufa, bufb, 50000) != pos[k]) return 3; if (pos[k] && xf_cmp(bufa, bufb, pos[k]) != 0xFFFFFFFFu) return 4; bufb[pos[k]] ^= 0x01; } }
    for (i = 0; i < 4096; i++) bufb[i] = xf_pat(8, i);
    { u32 d = 0; for (i = 0; i < 4096; i++) if (bufa[i] != bufb[i]) d++; if (d < 3500) return 5; }       /* another seed: another pattern */
    { u32 ones = 0; for (i = 0; i < 4096; i++) ones += bufa[i] == 0; if (ones > 64) return 6; }          /* not mostly zeros (a zero-filled read-back would not pass) */
    ent(&ents[0], "a", 5000, 0); ent(&ents[1], "T", 0, 1); ent(&ents[2], "c", 0, 0);
    if (xf_spec(ents, 3, "a=5000,t/,c=0")) return 10;
    if (xf_spec(ents, 3, "c,a=5000,T/")) return 11;
    if (xf_spec(ents, 3, "a=5000,t/") != 1) return 12;
    if (xf_spec(ents, 3, "a=5000,t/,d=0") != 2) return 13;
    if (xf_spec(ents, 3, "a=5001,t/,c=0") != 3) return 14;
    if (xf_spec(ents, 3, "a=5000,t=0,c=0") != 3) return 15;
    if (xf_spec(ents, 3, "a=5000,t/,c/") != 3) return 16;
    if (xf_spec(ents, 0, "")) return 17;
    if (xf_spec(ents, 1, "") != 1) return 18;
    if (xf_spec(ents, 0, "a=0") != 1) return 19;
    { static const struct rc dv[] = { { "6", "\\Device\\Harddisk0\\Partition6" }, { "12", "\\Device\\Harddisk0\\Partition12" }, { "0", "\\Device\\Harddisk0\\Partition0" }, { "1", "\\Device\\Harddisk0\\Partition1" } };
      for (i = 0; i < 4; i++) { u32 no = 0, q; for (q = 0; dv[i].in[q]; q++) no = no * 10u + (u32)(dv[i].in[q] - '0');
        if (xf_devname(o, no) != slen(dv[i].want) || !same(o, dv[i].want)) return 30 + (int)i; } }
    { static const char *const yes[] = { "s", "S", "keep", "k1", "K2", "fstest.mrk", "f0042", "F0000", "a", "u" };
      static const char *const no[] = { "", "saves", "f004", "f00420", "fabcd", "keep.txt", "default.xbe", "s ", "x", "fstest.mrk2", "ss" };
      for (i = 0; i < sizeof yes / sizeof yes[0]; i++) if (!xf_known(yes[i])) return 40 + (int)i;
      for (i = 0; i < sizeof no / sizeof no[0]; i++) if (xf_known(no[i])) return 60 + (int)i; }
    return 0;
}
`)
	dir := t.TempDir()
	cf, exe := filepath.Join(dir, "f.c"), filepath.Join(dir, "f.exe")
	if err := os.WriteFile(cf, []byte(h.String()), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command(cc, "-w", "-ffreestanding", "-nostdlib", "-fuse-ld=lld", "-Wl,/entry:main", "-Wl,/subsystem:console", "-o", exe, cf).CombinedOutput(); err != nil {
		t.Skipf("this clang cannot make a freestanding Windows program (%v): %s", err, out)
	}
	if err := exec.Command(exe).Run(); err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			code := ee.ExitCode()
			switch {
			case code >= 2000 && code < 3000:
				t.Fatalf("xf_root(%q) built the wrong path (want %q)", rootCases[code-2000].in, rootCases[code-2000].want)
			case code >= 1000 && code < 2000:
				t.Fatalf("xf_root(%q) accepted a name the rule refuses", rootCases[code-1000].in)
			default:
				t.Fatalf("pattern / compare / listing test %d of xf.c failed", code)
			}
		}
		t.Fatal(err)
	}
}

func fsCStr(s string) string {
	var b strings.Builder
	b.WriteByte('"')
	for i := 0; i < len(s); i++ {
		c := s[i]
		switch {
		case c == '\\' || c == '"':
			b.WriteByte('\\')
			b.WriteByte(c)
		case c < 0x20:
			fmt.Fprintf(&b, "\\%03o", c)
		default:
			b.WriteByte(c)
		}
	}
	b.WriteByte('"')
	return b.String()
}

func TestFsRecordsDecode(t *testing.T) {
	d := []byte{
		4, 0, 0, 0, 0xD4, 0, 0, 0xC0, 12, 0, 0, 0, 7, 0, 0, 0,
		10, 0, 1, 0, 0xD4, 0, 0, 0xC0, 3, 0, 0, 0, 9, 0, 0, 0,
	}
	r := decodeFsRecs(d)
	if len(r) != 2 || r[0].Step != 4 || r[0].Kind != 0 || r[0].NT != 0xC00000D4 || r[0].MS != 12 || r[0].Det != 7 || r[1].Step != 10 || r[1].Kind != 1 {
		t.Fatalf("decoded %+v", r)
	}
	if txt, ok := fsKindText(r[1]); ok || !strings.Contains(txt, "FAIL") {
		t.Fatalf("kind 1 text %q ok=%v", txt, ok)
	}
	for _, k := range []int{0, 8, 9, 10} {
		if _, ok := fsKindText(fsRec{Kind: k}); !ok {
			t.Errorf("kind %d must count as ok", k)
		}
	}
	for _, k := range []int{1, 2, 3, 4, 5, 6, 7, 99} {
		if _, ok := fsKindText(fsRec{Kind: k}); ok {
			t.Errorf("kind %d must be a failure", k)
		}
	}
}

func mkFat(blocks int, ent int) *fatSum {
	f := &fatSum{Partition: 2, ClusterBytes: 16384, Clusters: 1000, EntryBytes: ent, RegionBytes: blocks*fatBlock - 100, BootCRC: 0xAABBCCDD}
	for i := 0; i < blocks; i++ {
		f.CRC = append(f.CRC, uint32(0x1000+i))
	}
	return f
}

func TestFatSumFileAndCompare(t *testing.T) {
	a := mkFat(10, 4)
	var buf bytes.Buffer
	a.write(&buf)
	back, err := parseFatSum(bytes.NewReader(buf.Bytes()))
	if err != nil || back.RegionBytes != a.RegionBytes || len(back.CRC) != 10 || back.CRC[7] != a.CRC[7] || back.BootCRC != a.BootCRC {
		t.Fatalf("round trip: %+v %v", back, err)
	}
	b := mkFat(10, 4)
	if boot, r, err := diffFatSum(a, b); err != nil || boot || len(r) != 0 {
		t.Fatalf("identical files differ: %v %v %v", boot, r, err)
	}
	b.CRC[0]++ // block 0 (boot sector + first entries)
	b.CRC[3]++
	b.CRC[4]++
	b.CRC[9]++ // the short last block
	b.BootCRC++
	boot, r, err := diffFatSum(a, b)
	if err != nil || !boot || len(r) != 3 {
		t.Fatalf("diff: %v %+v %v", boot, r, err)
	}
	per := int64(fatBlock / 4)
	if r[0].FirstBlock != 0 || r[0].FirstEntry != 0 || r[0].LastEntry != per-1-0x1000/4 {
		t.Errorf("block 0 range %+v (entries before the FAT start at 0x1000 are not entries)", r[0])
	}
	if r[1].FirstBlock != 3 || r[1].LastBlock != 4 || r[1].FirstEntry != 3*per-0x1000/4 || r[1].LastEntry != 5*per-0x1000/4-1 {
		t.Errorf("blocks 3..4 range %+v", r[1])
	}
	lastEnd := int64(a.RegionBytes-0x1000) / 4
	if r[2].FirstBlock != 9 || r[2].LastEntry != lastEnd-1 {
		t.Errorf("last block range %+v, want last entry %d", r[2], lastEnd-1)
	}
	c := mkFat(10, 2)
	if _, _, err := diffFatSum(a, c); err == nil {
		t.Error("files of different volumes were compared")
	}
	if _, err := parseFatSum(strings.NewReader("hello\n")); err == nil {
		t.Error("a foreign file was accepted")
	}
	short := buf.String()[:buf.Len()-9]
	if _, err := parseFatSum(strings.NewReader(short)); err == nil {
		t.Error("a truncated file was accepted")
	}
}
