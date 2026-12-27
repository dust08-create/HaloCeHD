package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestNoStencilBlocksForbiddenPatterns(t *testing.T) {
	cases := []struct {
		name string
		file string
		src  string
		want string
	}{
		{
			name: "enable_tf_rs_sen_literal",
			file: "src/late_sky.c",
			src:  "void f(void) { GC_SETRS(TF_RS_SEN, 1u); }\n",
			want: "enabling stencil via GC_SETRS(TF_RS_SEN, 1u)",
		},
		{
			name: "enable_tf_rs_sen_var",
			file: "src/late_sky.c",
			src:  "void f(u32 en) { GC_SETRS(TF_RS_SEN, en); }\n",
			want: "enabling stencil via GC_SETRS(TF_RS_SEN, en)",
		},
		{
			name: "stencil_func_rs",
			file: "src/late_sky.c",
			src:  "void f(void) { GC_SETRS(0x7Du, 0x207u); }\n",
			want: "writing stencil render state 0x7Du",
		},
		{
			name: "stencil_halo_cache_word",
			file: "src/late_sky.c",
			src:  "void f(void) { *(volatile u32 *)0x001FB608u = 0xFFFFFFFFu; }\n",
			want: "forbidden Halo stencil state/helper address",
		},
		{
			name: "stencil_helper_call_asm",
			file: "src/asm/46_test.asm",
			src:  "call 0x0007F210\n",
			want: "forbidden Halo stencil state/helper address",
		},
		{
			name: "nv2a_stencil_method_push",
			file: "src/late_sky.c",
			src:  "void f(u32 *p) { *p++ = 0x00040364u; *p++ = 0x207u; }\n",
			want: "forbidden NV2A stencil method",
		},
		{
			name: "nv2a_stencil_enable_nonzero",
			file: "src/late_sky.c",
			src:  "void f(u32 *p) { *p++ = 0x0004032Cu; *p++ = 1u; }\n",
			want: "forbidden NV2A stencil method",
		},
		{
			name: "d3d_stencil_ident",
			file: "src/foo.c",
			src:  "u32 x = D3DCLEAR_STENCIL | D3DRS_STENCILENABLE;\n",
			want: "forbidden stencil identifier",
		},
		{
			name: "table_pair_nonzero",
			file: "src/seam.c",
			src:  "static const u32 st[][2] = { { TF_RS_SEN, 1 } };\n",
			want: "writing stencil state in table",
		},
		{
			name: "table_pair_numeric_sen_nonzero",
			file: "src/late_sky.c",
			src:  "static const u32 st[][2] = { { 0x7Cu, 1u } };\n",
			want: "writing stencil state in table",
		},
		{
			name: "table_pair_numeric_stencil_op",
			file: "src/late_sky.c",
			src:  "static const u32 st[][2] = { { 0x7Du, 0x1E00u }, { 68u, 0x1E00u } };\n",
			want: "writing stencil state in table",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got := judgeNoStencilFile(tc.file, tc.src)
			if len(got) == 0 {
				t.Fatalf("expected finding containing %q, got none", tc.want)
			}
			if !strings.Contains(got[0].Msg, tc.want) {
				t.Fatalf("got msg %q, want substring %q", got[0].Msg, tc.want)
			}
		})
	}
}

func TestNoStencilAllowsDisablesCommentsAndSaveRestore(t *testing.T) {
	okCases := []struct {
		name string
		file string
		src  string
	}{
		{
			name: "explicit_zero_disable",
			file: "src/occ_hyb.c",
			src:  "void f(void) { GC_SETRS(TF_RS_SEN, 0); GC_SETRS(0x7Cu, 0u); }\n",
		},
		{
			name: "state_table_zero_disable",
			file: "src/seam.c",
			src:  "static const u32 st[][2] = { { TF_RS_SEN, 0 } };\n",
		},
		{
			name: "comments_mentioning_stencil",
			file: "src/late_sky.c",
			src:  "/* D3DRS_STENCILENABLE 0x001FB608 0x00040364 */\n// D3DCLEAR_STENCIL\nvoid f(void) {}\n",
		},
		{
			name: "asm_comment_mentioning_stencil",
			file: "src/asm/32_res_switch.asm",
			src:  "push 0 ; stencil 0x001FB608\n",
		},
		{
			name: "save_restore_plumbing_allowed",
			file: "src/gpu_preempt.c",
			src:  "void f(u32 *p, u32 v) { *p++ = 0x0004032Cu; *p++ = v; }\n",
		},
		{
			name: "nv2a_explicit_zero_disable",
			file: "src/occ_hyb.c",
			src:  "\t*p++ = 0x0004032Cu; *p++ = 0u;\n",
		},
		{
			name: "define_tf_rs_sen",
			file: "src/gpu_rs.c",
			src:  "#define TF_RS_SEN 0x7Cu\n",
		},
	}
	for _, tc := range okCases {
		t.Run(tc.name, func(t *testing.T) {
			if got := judgeNoStencilFile(tc.file, tc.src); len(got) != 0 {
				t.Fatalf("expected 0 findings, got %+v", got)
			}
		})
	}
}

func TestNoStencilCleanOnCurrentRepoSrc(t *testing.T) {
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
		if !isStencilSourceFile(rel) {
			return nil
		}
		b, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		all = append(all, judgeNoStencilFile(rel, string(b))...)
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if len(all) != 0 {
		t.Fatalf("current src/ has stencil violations: %+v", all)
	}
}
