package main

import (
	"strings"
	"testing"
)

// The values below are built at run time from repeated characters: no real key, hash or dump is in this file.
func TestOxosNameProblem(t *testing.T) {
	bad := []string{"oxos/spec/stock/01_boot.md", "oxos/tools/mkbios.py", "oxos/third_party/xbox_trainers/index.csv",
		"oxos/third_party/cromwell/x.c", "oxos/tools/mcpx_dump/mcpx_dump.py", "oxos/xbox_files/a.txt", "oxos/docs/shot.png",
		"oxos/kernel/splash/oxos_boot_video.mpg", "oxos/build/out.o", "oxos/tools/probe_keys.txt", "oxos/a/blob.bin",
		"x/xboxkrnl.exe", "anywhere/mcpx_1.0.bin", "anywhere/probe1_keys.bin", "anywhere/eeprom.bin", "anywhere/bios.rom"}
	for _, p := range bad {
		if oxosNameProblem(p) == "" {
			t.Errorf("%s: want a name problem", p)
		}
	}
	ok := []string{"oxos/kernel/src/crypto/public_key.cpp", "oxos/spec/stock/21_mcpx_bringup.md", "oxos/LICENSE",
		"oxos/spec/stock/02_boot.md", "tools/h7/hotkeys.go", "screenshots/a.png", "src/keyboard.c", "oxos/third_party/intel_ucode/license"}
	for _, p := range ok {
		if why := oxosNameProblem(p); why != "" {
			t.Errorf("%s: unexpected %q", p, why)
		}
	}
}

func TestOxosContentHits(t *testing.T) {
	hex32 := strings.Repeat("a1", 16)
	list16 := strings.TrimSuffix(strings.Repeat("0x5A, ", 16), ", ")
	list15 := strings.TrimSuffix(strings.Repeat("0x5A, ", 15), ", ")
	spaced16 := strings.TrimSuffix(strings.Repeat("5A ", 16), " ")
	b64 := strings.Repeat("Ab3/", 12)
	ident := strings.Repeat("Ab3x", 12)
	cases := []struct {
		name, line, want string
	}{
		{"hex run", "const k = \"" + hex32 + "\";", "hex"},
		{"31 digits", "x " + hex32[:31], ""},
		{"byte list", "static const UCHAR k[] = {" + list16 + "};", "bytes"},
		{"15 bytes", "static const UCHAR k[] = {" + list15 + "};", ""},
		{"spaced", "| row | " + spaced16 + " |", "bytes"},
		{"base64", "token " + b64, "base64"},
		{"identifier", "TEST(Time, " + ident + ") {", ""},
		{"prose", "the quick brown fox jumps over the lazy dog", ""},
	}
	for _, c := range cases {
		rules, lines := oxosContentHits([]byte("first\n"+c.line+"\n"), nil)
		got := ""
		if len(rules) > 0 {
			got = rules[0]
			if lines[0] != 2 {
				t.Errorf("%s: line %d, want 2", c.name, lines[0])
			}
		}
		if got != c.want {
			t.Errorf("%s: got %q want %q", c.name, got, c.want)
		}
	}
	if r, _ := oxosContentHits([]byte(hex32), map[string]bool{"hex": true}); len(r) != 0 {
		t.Errorf("skip rule ignored")
	}
}

func TestJudgeOxosImport(t *testing.T) {
	hex32 := strings.Repeat("0f", 16)
	blob := make([]byte, oxosBlobMax)
	small := make([]byte, 100)
	paths := []string{"oxos/a.cpp", "oxos/t/table.inc", "oxos/k.bin", "oxos/data/big.dat", "oxos/data/small.dat", "oxos/tools/mkbios.py", "src/a.c"}
	bodies := [][]byte{[]byte("// " + hex32), []byte("// " + hex32), []byte("x"), blob, small, nil, []byte(hex32)}
	f := judgeOxosImport(paths, bodies, "oxos/t/table.inc hex  # test\n")
	got := map[string]string{}
	for _, x := range f {
		got[x.File] = x.Msg
		if strings.Contains(x.Msg, hex32) || strings.Contains(x.Fix, hex32) {
			t.Errorf("finding repeats the value")
		}
	}
	for _, want := range []string{"oxos/a.cpp", "oxos/k.bin", "oxos/data/big.dat", "oxos/tools/mkbios.py"} {
		if got[want] == "" {
			t.Errorf("%s not refused (%v)", want, got)
		}
	}
	for _, no := range []string{"oxos/t/table.inc", "oxos/data/small.dat", "src/a.c"} {
		if got[no] != "" {
			t.Errorf("%s refused: %s", no, got[no])
		}
	}
	if f := judgeOxosImport([]string{"oxos/data/big.dat"}, [][]byte{blob}, "oxos/data/big.dat blob\n"); len(f) != 0 {
		t.Errorf("allowed blob refused")
	}
}

func TestJudgeOxosMessages(t *testing.T) {
	log := "\x01" + strings.Repeat("1", 40) + "\x02Probe 17: kernel id f55d7036 shown\n\n\x01" + strings.Repeat("2", 40) + "\x02secret " + strings.Repeat("ab", 16) + "\n"
	f := judgeOxosMessages(log)
	if len(f) != 1 || !strings.Contains(f[0].Msg, "22222222") {
		t.Errorf("findings %+v", f)
	}
}

func TestNoPythonSkipsOxos(t *testing.T) {
	f := judgeNoPython([]Change{{Status: 'A', Path: "oxos/tools/x.py"}, {Status: 'A', Path: "tools/x.py"}})
	if len(f) != 1 || f[0].File != "tools/x.py" {
		t.Errorf("findings %+v", f)
	}
}
