package hosttest

import (
	"bufio"
	"bytes"
	"fmt"
	"hash/crc32"
	"math/rand"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"
)

// #692 (D-arch-205): the halo_hd.ini text that reaches the asm parser. Like sv_scan_test.go, the console's own C runs here: the test cuts the ini
// cleaner (fx_crc, fx_ini_vs3 .. fx_ini_text) out of src/fsx.c and compiles it together with the whole of src/ui_opts.c (the registry the
// cleaner asks for each key's value count), behind a driver that feeds it file contents. Nothing is re-implemented in Go but the crc32 of the
// trailer, which is the standard IEEE crc32 that fx_crc computes.

const iniDriver = `
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <stdint.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef int32_t s32;
#define _Static_assert(...)                 /* the registry's layout checks are for the 32-bit console */
#define UD_HELP_N 10                        /* diskmode.h */
#define UD_LIST 7
static u16 stk_map_type;
#define STK_MAP_TYPE (&stk_map_type)
u32 fx_ini_state;
@CRC@
@REGISTRY@
@CLEANER@
static int hexv(int c) { return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c - 'A' + 10; }
int main(void)
{
    static char line[1 << 16]; static u8 buf[4096];
    while (fgets(line, sizeof line, stdin)) {
        size_t n = strlen(line); char *a;
        while (n && (line[n - 1] == '\n' || line[n - 1] == '\r')) line[--n] = 0;
        a = strchr(line, '\t'); if (a) *a++ = 0; else a = line + n;
        if (!strcmp(line, "cap")) printf("%u\n", ui_ini_cap((const u8 *)a, (u32)strlen(a)));
        else if (!strcmp(line, "ini")) {                     /* ini<TAB>hex: the file; read as fx_ini_load does (cap 4096: at most 4095 bytes) */
            u32 m = 0, r, i, s;
            while (a[0] && a[1]) { u8 c = (u8)(hexv(a[0]) * 16 + hexv(a[1])); if (m < sizeof buf - 1) buf[m++] = c; a += 2; }
            memset(buf + m, 0xAA, sizeof buf - m);           /* bytes past the read are never looked at */
            r = fx_ini_text(buf, m);
            printf("%u %u", fx_ini_state, r);
            for (i = 0; i < r; i++) {                        /* the lines the asm parser would act on: not a comment, not blank */
                s = i; while (i < r && buf[i] != 0x0A) i++;
                if (i > s && buf[s] != ';' && buf[s] != 0x0D) {
                    u32 e = i; if (buf[e - 1] == 0x0D) e--;
                    putchar('|');
                    for (; s < e; s++) { u8 c = buf[s]; if (c < 0x20 || c > 0x7E || c == '|' || c == '\\') printf("\\x%02X", c); else putchar(c); }
                }
            }
            if (buf[r]) printf(" UNTERMINATED");
            printf("\n");
        }
        else puts("bad");
    }
    return 0;
}
`

// cut returns the text of src from the line that starts with from up to (not including) the line that starts with to
func cut(t *testing.T, src, from, to string) string {
	t.Helper()
	i := strings.Index(src, "\n"+from)
	if i < 0 {
		t.Fatalf("src/fsx.c: %q not found", from)
	}
	j := strings.Index(src[i+1:], "\n"+to)
	if j < 0 {
		t.Fatalf("src/fsx.c: %q not found after %q", to, from)
	}
	return src[i+1 : i+1+j+1]
}

func buildIniDriver(t *testing.T) string {
	t.Helper()
	src, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	fb, err := os.ReadFile(filepath.Join(src, "fsx.c"))
	if err != nil {
		t.Fatal(err)
	}
	ub, err := os.ReadFile(filepath.Join(src, "ui_opts.c"))
	if err != nil {
		t.Fatal(err)
	}
	fsx := strings.ReplaceAll(string(fb), "\r\n", "\n")
	var defs strings.Builder
	for _, m := range regexp.MustCompile(`(?m)^#define (FX_INI_SIZE|FX_INI_BODY)\s.*$`).FindAllString(fsx, -1) {
		defs.WriteString(m + "\n")
	}
	crc := regexp.MustCompile(`(?s)static u32 [^\n]*fx_crc\(const u8 \*p, u32 n\)[^\n]*\n.*?\n}\n`).FindString(fsx)
	if crc == "" || !strings.Contains(defs.String(), "FX_INI_BODY") {
		t.Fatal("src/fsx.c: fx_crc or the FX_INI_SIZE / FX_INI_BODY defines not found")
	}
	crc = strings.Replace(crc, `__attribute__((target("no-sse,no-mmx"))) `, "", 1)
	ini := cut(t, fsx, "static void fx_ini_vs3(", "#ifdef SAVES_FOLDER")
	// the registry, whole: its GCC pragmas are for the console's compiler
	ui := regexp.MustCompile(`(?m)^#pragma GCC.*$`).ReplaceAllString(strings.ReplaceAll(string(ub), "\r\n", "\n"), "")
	dir := t.TempDir()
	c := filepath.Join(dir, "ini.c")
	if err := os.WriteFile(c, []byte(strings.NewReplacer("@CRC@", defs.String()+crc, "@REGISTRY@", ui, "@CLEANER@", ini).Replace(iniDriver)), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "ini")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-Wall", "-Werror", "-Wno-unused-function", "-Wno-unused-variable", "-Wno-unused-const-variable", "-O1", "-o", exe, c)
		cmd.Env = append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		out, err := cmd.CombinedOutput()
		if err == nil {
			return exe
		}
		fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
	}
	t.Fatalf("no host C compiler built the ini cleaner of src/fsx.c with src/ui_opts.c (set H7_HOST_CC to one that has the C library headers):\n%s", tried.String())
	return ""
}

func iniAsk(t *testing.T, exe string, lines []string) []string {
	t.Helper()
	cmd := exec.Command(exe)
	cmd.Stdin = strings.NewReader(strings.Join(lines, "\n") + "\n")
	var out bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = os.Stderr
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver: %v", err)
	}
	var got []string
	sc := bufio.NewScanner(&out)
	sc.Buffer(make([]byte, 1<<20), 1<<20)
	for sc.Scan() {
		got = append(got, sc.Text())
	}
	if len(got) != len(lines) {
		t.Fatalf("%d answers for %d questions:\n%v", len(got), len(lines), got)
	}
	return got
}

// iniFile is the file fx_ini_save writes: the text, padded with spaces to FX_INI_BODY (3986), "sum=" + the crc32 in upper case hex + CR LF
func iniFile(text string) []byte {
	b := []byte(text + strings.Repeat(" ", 3986-len(text)))
	return append(b, []byte(fmt.Sprintf("sum=%08X\r\n", crc32.ChecksumIEEE(b)))...)
}

func iniHex(b []byte) string { return fmt.Sprintf("ini\t%x", b) }

func TestIniKeyCaps(t *testing.T) {
	exe := buildIniDriver(t)
	// the value count of each key's list (release: no DEV stats level); the AA rows one more (ini 10 loads as GEAA); 0 = not a registry key
	cases := map[string]string{
		"rm3_menu": "4", "rm3_mp": "4", "msaa_menu": "11", "msaa_sp": "11", "debug_stats": "3", "screenshot_keys": "4",
		"vsyn3_menu": "3", "fps_mp": "2", "dynres_sp": "2", "dynres_mp": "2", "dynres_max": "0", "dynres_min": "0",
		"aniso": "4", "tfilt": "3", "tfilt_adapt": "2",
		"adaptive_quality": "2", "dynres_menu": "2", "disk_speed": "7", "disk_try": "2",
		"fan_floor": "9", "temp_cpu": "5", "temp_board": "5", "temp_hdd": "5",
		"res_menu": "0", "wide_filter": "0", "texture_filter_sp": "0", "occlusion_culling": "0",
		"vsync_menu": "0", "res_men": "0", "res_menu_": "0", "RES_MENU": "0", "disk_slow": "0", "sum": "0", "": "0",
	}
	var keys, in []string
	for k := range cases {
		keys = append(keys, k)
		in = append(in, "cap\t"+k)
	}
	for i, g := range iniAsk(t, exe, in) {
		if g != cases[keys[i]] {
			t.Errorf("cap(%q) = %s, want %s", keys[i], g, cases[keys[i]])
		}
	}
}

func TestIniText(t *testing.T) {
	exe := buildIniDriver(t)
	good := iniFile("rm3_menu=1\r\nmsaa_sp=9\r\nvsyn3_mp=2\r\n")
	flip := append([]byte(nil), good...)
	flip[4] ^= 1 // rm3_menu=0: a damaged byte
	lower := []byte(strings.ToLower(string(good[3986:])))
	lowerFile := append(append([]byte(nil), good[:3986]...), lower...)
	longer := append(append([]byte(nil), good...), []byte("rm3_menu=2\r\n")...)
	cases := []struct {
		name string
		file []byte
		want string
	}{
		{"a file the mod wrote", good, "1 4000|rm3_menu=1|msaa_sp=9|vsyn3_mp=2"},
		{"the crc32 in lower case", lowerFile, "1 4000|rm3_menu=1|msaa_sp=9|vsyn3_mp=2"},
		{"one byte damaged: nothing is read", flip, "3 0"},
		{"a damaged trailer", append(append([]byte(nil), good[:3990]...), []byte("ZZZZZZZZ\r\n")...), "3 0"},
		{"stale bytes after the trailer never count", longer, "1 4000|rm3_menu=1|msaa_sp=9|vsyn3_mp=2"},
		{"cut short: read key by key", good[:2000], "2 2000|rm3_menu=1|msaa_sp=9|vsyn3_mp=2"},
		{"cut in the middle of a value", []byte("rm3_menu=1\r\nfps_sp="), "2 19|rm3_menu=1"},
		{"empty file", nil, "2 0"},
		{"an older file without the trailer", []byte("res_menu=3\nfps_sp=1\n"), "2 20|rm3_menu=1|fps_sp=1"},
		{"values past the list", []byte("res_menu=6\nres_sp=4\nmsaa_menu=10\nmsaa_mp=11\nvsyn3_sp=3\ndebug_stats=3\ndisk_speed=7\ndisk_try=2\ndynres_min=8\n"),
			"2 106|rm3_sp=2|msaa_menu=10|dynres_min=8"},
		{"numbers too long or wrapping", []byte("res_menu=9999999999\nres_sp=000000003\nres_mp=4294967299\n"), "2 55|rm3_sp=000000001"},
		{"keys the registry does not know are left to their readers", []byte("disk_slow=2\nfoo=7\n"), "2 18|disk_slow=2|foo=7"},
		{"a repeated key: the last line wins", []byte("res_menu=1\nfps_sp=1\nres_menu=4\n"), "2 31|fps_sp=1|rm3_menu=2"},
		{"the last line wins over an earlier one past its list", []byte("res_menu=3\nres_menu=9\n"), "2 22|rm3_menu=1"},
		{"an older vsync key and its new name are one key", []byte("vsync_sp=2\nvsyn3_sp=0\n"), "2 22|vsyn3_sp=0"},
		{"the older name later wins", []byte("vsyn3_sp=0\nvsync_sp=3\n"), "2 22|vsyn3_sp=2"},
		{"an older vsync value past ADAPTIVE", []byte("vsync_mp=4\n"), "2 11"},
		{"legacy res_menu 0/1 migrate to 480P WIDE (0)", []byte("res_menu=0\nres_sp=1\nres_mp=2\n"), "2 29|rm3_menu=0|rm3_sp=0|rm3_mp=0"},
		{"malformed lines", []byte("res_menu=abc\n=5\n res_menu=1\nres menu=1\nres_menu=\nres_menu=1x\nres\x01menu=1\nres_menu=-1\n"), "2 84"},
		{"what may follow a value", []byte("res_menu=1 ; comment\nres_sp=2;x\nres_mp=3\r\n"), "2 42|rm3_menu=0 ; comment|rm3_sp=0;x|rm3_mp=1"},
		{"comments and blank lines", []byte("; res_menu=4\n\n\r\nres_sp=3\n"), "2 25|rm3_sp=1"},
		{"a NUL ends the text", []byte("rm3_menu=1\n\x00fps_sp=1\n"), "2 11|rm3_menu=1"},
		{"a lone CR ends a line too", []byte("rm3_menu=1\rrm3_sp=9\rfps_sp=1\r\n"), "2 30|rm3_menu=1|fps_sp=1"},
		{"one line longer than the buffer", bytes.Repeat([]byte("a"), 9000), "2 4095"},
		{"a file longer than the buffer is read to 4095 bytes", append(bytes.Repeat([]byte(";"), 4086), []byte("\nfps_sp=1\n")...), "2 4095|fps_sp=1"},
	}
	var in []string
	for _, c := range cases {
		in = append(in, iniHex(c.file))
	}
	for i, g := range iniAsk(t, exe, in) {
		if g != cases[i].want {
			t.Errorf("%s: %q, want %q", cases[i].name, g, cases[i].want)
		}
	}
}

// Any bytes at all: the cleaner ends, keeps the text NUL terminated inside the buffer, and lets through only well-formed lines whose registry
// key is in range and appears once.
func TestIniGarbage(t *testing.T) {
	exe := buildIniDriver(t)
	keys := []string{"res_menu", "msaa_sp", "vsyn3_mp", "vsync_sp", "disk_speed", "debug_stats", "foo"}
	caps := map[string]int{"res_menu": 5, "msaa_sp": 11, "vsyn3_mp": 3, "vsyn3_sp": 3, "disk_speed": 7, "debug_stats": 3}
	rng := rand.New(rand.NewSource(692))
	var in []string
	for n := 0; n < 300; n++ {
		var b []byte
		size := rng.Intn(6000)
		for len(b) < size {
			switch rng.Intn(6) {
			case 0: // a plausible line
				b = append(b, []byte(fmt.Sprintf("%s=%d", keys[rng.Intn(len(keys))], rng.Intn(14)))...)
			case 1:
				b = append(b, "\r\n\n\r ;="[rng.Intn(7)])
			case 2: // binary, NUL rarely
				c := byte(rng.Intn(256))
				if c == 0 && rng.Intn(8) != 0 {
					c = 1
				}
				b = append(b, c)
			default:
				b = append(b, byte('0'+rng.Intn(10)))
			}
		}
		if n%10 == 0 && len(b) < 3986 { // some with a good trailer: the same rules apply to a trusted file
			b = iniFile(string(b))
		}
		in = append(in, iniHex(b))
	}
	line := regexp.MustCompile(`^([A-Za-z0-9_]+)=([0-9]{1,9})([ ;].*)?$`)
	for i, g := range iniAsk(t, exe, in) {
		if strings.Contains(g, "UNTERMINATED") {
			t.Errorf("file %d: the text is not NUL terminated: %q", i, g)
		}
		parts := strings.Split(g, "|")
		seen := map[string]bool{}
		for _, l := range parts[1:] {
			m := line.FindStringSubmatch(l)
			if m == nil {
				t.Errorf("file %d: malformed line let through: %q", i, l)
				continue
			}
			if seen[m[1]] {
				t.Errorf("file %d: key %s let through twice", i, m[1])
			}
			seen[m[1]] = true
			if c, ok := caps[m[1]]; ok {
				v := 0
				fmt.Sscan(m[2], &v)
				if v >= c {
					t.Errorf("file %d: %s=%d let through (its list has %d values)", i, m[1], v, c)
				}
			}
		}
	}
}
