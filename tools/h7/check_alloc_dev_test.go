package main

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"testing"
)

// Tests of the alloc-dev check (#746). The preprocessor is the real one: a fixture repository is written to a
// temporary directory (the real src/recipe and the real tools/h7/data/allocators.tsv, a small src/) and judged by
// allocScan with the toolchain's gcc. No test here stubs the compiler it claims to check through.

var allocParallel sync.Map // test name -> true once the test went parallel (a test calls allocRun more than once)

func allocCC(t *testing.T) string {
	t.Helper()
	if _, again := allocParallel.LoadOrStore(t.Name(), true); !again {
		t.Parallel() // a run is a dozen gcc -E processes: the tests share the machine
	}
	cc := toolCC(os.Getenv)
	if err := exec.Command(cc, "-v").Run(); err != nil {
		t.Skipf("no C compiler (%s): %v; the alloc-dev tests need the toolchain", cc, err)
	}
	return cc
}

// fixtureFiles is a repository that passes: a shared file, the dev region file with its one region-setup function, a dev user of it.
func fixtureFiles() map[string]string {
	return map[string]string{
		"src/occ.c": `typedef unsigned int u32;
void shared(void) { }
#include "dev/dv_mem.c"
#ifdef TELEM
void tuser(void) { dv_pool_alloc(64u); }
#endif
`,
		"src/dev/dv_mem.c": `#if defined(TELEM) || defined(PLAYTEST)
static u32 dv_kmem(u32 n) { return (*(u32 (**)(u32))0x1D66A0)(n); }   /* ExAllocatePool */
u32 dv_pool_alloc(u32 n) { return dv_kmem(n); }
#endif
`,
		"src/dev/62_telem.asm": "telem_glue:\n    call OCC_dv_pool_alloc\n    ret\n",
		"src/halo720.asm":      "%include \"gen/occ_syms.inc\"\n%include \"asm/a.asm\"\n%ifdef TELEM\n%include \"dev/62_telem.asm\"\n%endif\n",
		"src/asm/a.asm":        "shared_asm:\n    ret\n",
	}
}

// allocFixture writes the fixture (plus the real recipe and allocator list) and returns its tree and root.
func allocFixture(t *testing.T, edit func(f map[string]string)) (*fileTree, string) {
	t.Helper()
	root := t.TempDir()
	f := fixtureFiles()
	if edit != nil {
		edit(f)
	}
	repo := filepath.Join("..", "..")
	for _, n := range []string{"flavours", "image", "cflags", "variants", "memory"} {
		b, err := os.ReadFile(filepath.Join(repo, "src", "recipe", n+".tsv"))
		if err != nil {
			t.Fatal(err)
		}
		f["src/recipe/"+n+".tsv"] = string(b)
	}
	f["src/recipe/sources.tsv"] = "# path\trole\tint_only\nsrc/features/shadows.c\tfeature\t0\nsrc/occ.c\tocc\t0\n"
	f["src/features/shadows.c"] = "int shadows;\n"
	if _, ok := f[allocatorsFile]; !ok {
		b, err := os.ReadFile(filepath.Join(repo, allocatorsFile))
		if err != nil {
			t.Fatal(err)
		}
		f[allocatorsFile] = string(b)
	}
	for p, s := range f {
		full := filepath.Join(root, filepath.FromSlash(p))
		if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(full, []byte(s), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	return newMemTree(f), root
}

func allocRun(t *testing.T, edit func(f map[string]string)) []Finding {
	t.Helper()
	cc := allocCC(t)
	tr, root := allocFixture(t, edit)
	fs, err := allocScan(context.Background(), tr, root, cc)
	if err != nil {
		t.Fatal(err)
	}
	return fs
}

func wantAlloc(t *testing.T, fs []Finding, file string, line int, tok string) {
	t.Helper()
	for _, f := range fs {
		if f.File == file && f.Line == line && strings.Contains(f.Msg, "`"+tok) && f.Rule == "alloc-dev" && strings.Contains(f.Fix, "dv_pool_alloc") {
			return
		}
	}
	t.Errorf("no finding for %s:%d %s in %+v", file, line, tok, fs)
}

func TestAllocDevCleanFixture(t *testing.T) {
	if fs := allocRun(t, nil); len(fs) != 0 {
		t.Errorf("a clean fixture has findings: %+v", fs)
	}
}

// the injected fault of the ticket: ExAllocatePool under #ifdef TELEM in a shared file
func TestAllocDevFaultIfdefTelemInSharedFile(t *testing.T) {
	fs := allocRun(t, func(f map[string]string) {
		f["src/occ.c"] += "#ifdef TELEM\nvoid bad(void) { ExAllocatePool(64u); }\n#endif\n"
	})
	wantAlloc(t, fs, "src/occ.c", 8, "ExAllocatePool")
	if len(fs) != 1 {
		t.Errorf("want exactly the injected site: %+v", fs)
	}
}

// the same call outside any dev conditional is a shared site: the manager check (S10) owns it, not alloc-dev
func TestAllocDevSharedSiteIsNotDevOnly(t *testing.T) {
	fs := allocRun(t, func(f map[string]string) {
		f["src/occ.c"] += "void shared_alloc(void) { ExAllocatePool(64u); }\n"
	})
	if len(fs) != 0 {
		t.Errorf("shared code flagged: %+v", fs)
	}
}

// PLAYTEST alone is a dev view too
func TestAllocDevFaultPlaytestOnly(t *testing.T) {
	fs := allocRun(t, func(f map[string]string) {
		f["src/occ.c"] += "#ifdef PLAYTEST\nvoid bad(void) { ExAllocatePoolWithTag(64u, 1u); }\n#endif\n"
	})
	wantAlloc(t, fs, "src/occ.c", 8, "ExAllocatePoolWithTag")
}

// the injected fault of the ticket: a raw asm slot call in src/dev
func TestAllocDevFaultRawAsmSlotInSrcDev(t *testing.T) {
	fs := allocRun(t, func(f map[string]string) {
		f["src/dev/62_telem.asm"] = "telem_glue:\n    call [0x1D6728]\n    ret\n"
	})
	wantAlloc(t, fs, "src/dev/62_telem.asm", 2, "0x1D6728")
	// another spelling, and the call encoding of the patch tables
	fs = allocRun(t, func(f map[string]string) {
		f["src/dev/62_telem.asm"] = "a:\n    mov eax, 1D66A0h\nb:\n    dd 0x1D672815\n    mov ebx, 1926952\n    mov ecx, 0x001D66D4\n"
	})
	wantAlloc(t, fs, "src/dev/62_telem.asm", 2, "1D66A0h")
	wantAlloc(t, fs, "src/dev/62_telem.asm", 4, "0x1D672815")
	wantAlloc(t, fs, "src/dev/62_telem.asm", 5, "1926952")
	wantAlloc(t, fs, "src/dev/62_telem.asm", 6, "0x001D66D4")
	for _, f := range fs {
		if f.File == "src/dev/62_telem.asm" && f.Line == 2 && !strings.Contains(f.Msg, " in a at ") {
			t.Errorf("function (label) is %q", f.Msg)
		}
	}
}

// a shared asm file: a slot under %ifdef TELEM is dev-only, under an undefined switch it is not compiled at all
func TestAllocDevSharedAsmConditional(t *testing.T) {
	fs := allocRun(t, func(f map[string]string) {
		f["src/asm/a.asm"] = "shared_asm:\n    ret\n%ifdef TELEM\n    call [0x1D66A0]\n%endif\n%ifdef NOPE\n    call [0x1D6688]\n%endif\n    call [0x1D6704]\n"
	})
	// MmAllocateSystemMemory at the last line is shared (every flavour): not dev-only; the TELEM one is
	wantAlloc(t, fs, "src/asm/a.asm", 4, "0x1D66A0")
	if len(fs) != 1 {
		t.Errorf("%+v", fs)
	}
}

// a macro of a shared header used under TELEM: the expansion is the site, at the use line
func TestAllocDevMacroExpandedInDevCode(t *testing.T) {
	fs := allocRun(t, func(f map[string]string) {
		f["src/occ.c"] = "typedef unsigned int u32;\n#define GRAB(n) ((void *(**)(u32))0x1D66A0)\nvoid shared(void) { }\n#include \"dev/dv_mem.c\"\n#ifdef TELEM\nvoid bad(void) { GRAB(1); }\n#endif\n"
	})
	wantAlloc(t, fs, "src/occ.c", 6, "0x1D66A0")
}

func TestAllocDevRegionSetupIsTheOnlyException(t *testing.T) {
	// a second kernel call in dv_mem.c, outside dv_kmem
	fs := allocRun(t, func(f map[string]string) {
		f["src/dev/dv_mem.c"] += "#ifdef TELEM\nu32 dv_other(u32 n) { return (*(u32 (**)(u32))0x1D6728)(n); }\n#endif\n"
	})
	wantAlloc(t, fs, "src/dev/dv_mem.c", 6, "0x1D6728")
	// a wrapper is never allowed, not even in the region-setup function
	fs = allocRun(t, func(f map[string]string) {
		f["src/dev/dv_mem.c"] = strings.Replace(f["src/dev/dv_mem.c"], "return (*(u32 (**)(u32))0x1D66A0)(n);", "return fb_pool_alloc(n);", 1)
	})
	wantAlloc(t, fs, "src/dev/dv_mem.c", 2, "fb_pool_alloc")
	// the function that holds no allocator any more: the row is stale
	fs = allocRun(t, func(f map[string]string) {
		f["src/dev/dv_mem.c"] = strings.Replace(f["src/dev/dv_mem.c"], "0x1D66A0", "0x1234", 1)
	})
	if len(fs) != 1 || fs[0].File != allocatorsFile || !strings.Contains(fs[0].Msg, "holds no kernel allocator") {
		t.Errorf("%+v", fs)
	}
}

func TestAllocDevOrdinalsMembersAndComments(t *testing.T) {
	fs := allocRun(t, func(f map[string]string) {
		f["src/dev/xx.c"] = "/* ExAllocatePool 0x1D66A0 in a comment */\nconst char *s = \"MmAllocateContiguousMemory\";\n" +
			"void a(void) { kx_export(165); }\nvoid b(void) { kx_export(7); }\nvoid c(void) { kx_export( 0xB8 ); }\n" +
			"void d(void) { D3DDevice_CreateTexture(1); }\nvoid e(void) { dev->CreateVertexBuffer(1); }\nvoid f(void) { CreateWindow(1); }\n" +
			"void g(void) { RtlAllocateHeap(0, 0, 8); XMemAlloc(8); MmCreateKernelStack(1, 0); }\nvoid h(void) { u32 x = 0x1D6728u; }\n"
	})
	got := map[string]bool{}
	for _, f := range fs {
		if f.File == "src/dev/xx.c" {
			got[strings.TrimSpace(f.Msg[:strings.Index(f.Msg, " (")])+"@"+strconv.Itoa(f.Line)] = true
		}
	}
	want := []string{"ordinal `kx_export(165)`@3", "ordinal `kx_export(0xB8)`@5", "member `D3DDevice_CreateTexture`@6", "member `CreateVertexBuffer`@7",
		"name `RtlAllocateHeap`@9", "name `XMemAlloc`@9", "name `MmCreateKernelStack`@9", "slot `0x1D6728u`@10"}
	for _, w := range want {
		if !got[w] {
			t.Errorf("missing %s in %v", w, got)
		}
	}
	if len(got) != len(want) { // not the comment (line 1), the string (2), kx_export(7), CreateWindow
		t.Errorf("%d sites, want %d: %v", len(got), len(want), got)
	}
}

func TestAllocDevBadAllocatorList(t *testing.T) {
	cc := allocCC(t)
	for name, mut := range map[string]func(string) string{
		"two region rows": func(s string) string { return s + "region-setup\tsrc/dev/x.c:f\t-\tx\n" },
		"no region row": func(s string) string {
			return strings.Replace(s, "region-setup\tsrc/dev/dv_mem.c:dv_kmem", "name\tZzz", 1)
		},
		"bad kind":      func(s string) string { return s + "thing\tx\tkernel\tx\n" },
		"bad class":     func(s string) string { return s + "name\tFoo\tdevil\tx\n" },
		"bad slot":      func(s string) string { return s + "slot\tzz\tkernel\tx\n" },
		"member kernel": func(s string) string { return s + "member\tCreateFoo\tkernel\tx\n" },
		"wrong columns": func(s string) string { return strings.Replace(s, "# kind\ttoken\tclass\twhat", "# kind\ttoken", 1) },
	} {
		b, err := os.ReadFile(filepath.Join("..", "..", allocatorsFile))
		if err != nil {
			t.Fatal(err)
		}
		tr, root := allocFixture(t, func(f map[string]string) { f[allocatorsFile] = mut(string(b)) })
		fs, err := allocScan(context.Background(), tr, root, cc)
		if err != nil || len(fs) != 1 || fs[0].File != allocatorsFile {
			t.Errorf("%s: %+v %v", name, fs, err)
		}
	}
}

func TestAllocCFuncNames(t *testing.T) {
	src := "#pragma GCC target(\"no-sse\")\nstatic u32 a1(u32 n) { return 1; }\nvoid *__attribute__((stdcall)) b2(u32 n)\n{\n  if (n) { return 0; }\n  return 7;\n}\n" +
		"u32 tab[] = { 1, 2 };\n#define M(x) x\nstruct s { int a; };\nint c3(void);\nu32 d4(u32 x) { u32 k = 0x1D6728; return k; }\n"
	t4 := []byte(src)
	want := map[string]string{"return 1": "a1", "return 0": "b2", "return 7": "b2", "0x1D6728": "d4", "c3(void)": "<top>", "M(x)": "<top>"} // a prototype and a directive are <top>
	var offs []int
	for m := range want {
		offs = append(offs, strings.Index(src, m))
	}
	sort.Ints(offs)
	got := allocCFuncs(t4, offs)
	for m, w := range want {
		if o := strings.Index(src, m); got[o] != w {
			t.Errorf("%q: %q, want %q", m, got[o], w)
		}
	}
}

// the repository's own tree passes: the check is also a regression test of src/ (real files, real recipe)
func TestAllocDevRealTree(t *testing.T) {
	cc := allocCC(t)
	root, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	var paths []string
	for _, top := range []string{"src", "tools/h7/data"} {
		filepath.Walk(filepath.Join(root, filepath.FromSlash(top)), func(p string, fi os.FileInfo, err error) error {
			if err == nil && fi.Mode().IsRegular() {
				rel, _ := filepath.Rel(root, p)
				paths = append(paths, filepath.ToSlash(rel))
			}
			return nil
		})
	}
	tr := newTree(paths, func(_ context.Context, rels []string) ([][]byte, error) {
		out := make([][]byte, len(rels))
		for i, r := range rels {
			b, err := os.ReadFile(filepath.Join(root, filepath.FromSlash(r)))
			if err != nil {
				return nil, err
			}
			out[i] = b
		}
		return out, nil
	})
	fs, err := allocScan(context.Background(), tr, root, cc)
	if err != nil {
		t.Fatal(err)
	}
	for _, f := range fs {
		t.Errorf("%s:%d %s", f.File, f.Line, f.Msg)
	}
}
