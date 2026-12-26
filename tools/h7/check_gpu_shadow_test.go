package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestGPUShadowBlocksBypasses(t *testing.T) {
	cases := []struct {
		name string
		file string
		src  string
		want string
	}{
		{
			name: "raw_setvsc_addr",
			file: "src/late_sky.c",
			src:  "void f(u32 *r) { ((void(*)(int,const u32*,u32))0x183F90u)(-96, r, 8u); }\n",
			want: "bypasses g_vsm shadow",
		},
		{
			name: "direct_gc_setvsconst",
			file: "src/foo.c",
			src:  "void f(u32 *r) { GC_SETVSCONST(-96, r, 4u); }\n",
			want: "direct GC_SETVSCONST",
		},
		{
			name: "raw_nv2a_state_push",
			file: "src/lights.c",
			src:  "void f(u32 *p) { *p++ = 0x0004035Cu; *p++ = 0u; }\n",
			want: "raw NV2A shadowed state method header",
		},
		{
			name: "raw_1820a0_c_call",
			file: "src/foo.c",
			src:  "#define BAD ((void(*)(u32,u32))0x1820A0u)\n",
			want: "raw inline D3D RS push",
		},
		{
			name: "raw_1820a0_inline_asm_outside_late_sky",
			file: "src/foo.c",
			src:  "__asm__(\"call 0x1820A0\\n\");\n",
			want: "raw inline D3D RS push",
		},
		{
			name: "raw_183f90_in_asm",
			file: "src/asm/99_bad.asm",
			src:  "call 0x183F90\n",
			want: "bypasses g_vsm shadow",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got := judgeGPUShadowFile(tc.file, tc.src)
			if len(got) == 0 {
				t.Fatalf("expected finding containing %q, got none", tc.want)
			}
			if !strings.Contains(got[0].Msg, tc.want) {
				t.Fatalf("got msg %q, want substring %q", got[0].Msg, tc.want)
			}
		})
	}
}

func TestGPUShadowAllowsWrappersAndHAL(t *testing.T) {
	ok := []struct {
		name string
		file string
		src  string
	}{
		{
			name: "gpu_vsc_set_wrapper",
			file: "src/late_sky.c",
			src:  "void f(u32 *r) { gpu_vsc_set(-96, r, 8u); GC_SETRS(TF_RS_ZWRITE, 0u); }\n",
		},
		{
			name: "hal_whitelist",
			file: "src/gpu_preempt.c",
			src:  "void f(u32 *p) { *p++ = 0x0004035Cu; *p++ = 0u; }\n",
		},
		{
			name: "comments_ignored",
			file: "src/late_sky.c",
			src:  "/* 0x183F90 0x0004035Cu GC_SETVSCONST( */ \nvoid f(void) {}\n",
		},
	}
	for _, tc := range ok {
		t.Run(tc.name, func(t *testing.T) {
			if got := judgeGPUShadowFile(tc.file, tc.src); len(got) != 0 {
				t.Fatalf("expected 0 findings, got %+v", got)
			}
		})
	}
}

func TestGPUShadowCleanOnCurrentRepoSrc(t *testing.T) {
	root := filepath.Join("..", "..")
	srcDir := filepath.Join(root, "src")
	var all []Finding
	err := filepath.WalkDir(srcDir, func(p string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		rel, err := filepath.Rel(root, p)
		if err != nil {
			return err
		}
		rel = filepath.ToSlash(rel)
		if !isGPUShadowSource(rel) {
			return nil
		}
		b, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		all = append(all, judgeGPUShadowFile(rel, string(b))...)
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if len(all) != 0 {
		t.Fatalf("current src/ has gpu-shadow violations: %+v", all)
	}
}
