package main

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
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
	cc := toolCC(os.LookupEnv)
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
		"src/halo720.asm":      "%include \"gen/occ_syms.inc\"                   ; generated\n%include \"asm/a.asm\"             ; PART 1: a trailing comment after a quoted name\n%ifdef TELEM\n%include \"dev/62_telem.asm\"              ; TELEMETRY glue\n%endif\n",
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

// One fixture carries every fault at once and is preprocessed once (a run is a dozen gcc processes: the tests would
// otherwise cost more than the rest of the package). The findings must be exactly the injected sites: the shared
// ExAllocatePool (line 4), dv_pool_alloc (line 7) and the `%ifdef NOPE` slot must not be among them.
func TestAllocDevFaults(t *testing.T) {
	fs := allocRun(t, func(f map[string]string) {
		f["src/occ.c"] = "typedef unsigned int u32;\n#define GRAB(n) ((void *(**)(u32))0x1D66A0)\nvoid shared(void) { }\n" +
			"void shared_alloc(void) { ExAllocatePool(64u); }\n#include \"dev/dv_mem.c\"\n" +
			"#ifdef TELEM\nvoid tuser(void) { dv_pool_alloc(64u); }\nvoid bad1(void) { ExAllocatePool(64u); }\nvoid bad3(void) { GRAB(1); }\n#endif\n" +
			"#ifdef PLAYTEST\nvoid bad2(void) { ExAllocatePoolWithTag(64u, 1u); }\n#endif\n"
		f["src/dev/dv_mem.c"] = strings.Replace(f["src/dev/dv_mem.c"], "return (*", "fb_pool_alloc(1); return (*", 1) + "#ifdef TELEM\nu32 dv_other(u32 n) { return (*(u32 (**)(u32))0x1D6728)(n); }\n#endif\n"
		f["src/dev/xx.c"] = "/* ExAllocatePool 0x1D66A0 in a comment */\nconst char *s = \"MmAllocateContiguousMemory\";\n" +
			"void a(void) { kx_export(165); }\nvoid b(void) { kx_export(7); }\nvoid c(void) { kx_export( 0xB8 ); }\n" +
			"void d(void) { D3DDevice_CreateTexture(1); }\nvoid e(void) { dev->CreateVertexBuffer(1); }\nvoid f(void) { CreateWindow(1); }\n" +
			"void g(void) { RtlAllocateHeap(0, 0, 8); XMemAlloc(8); MmCreateKernelStack(1, 0); }\nvoid h(void) { u32 x = 0x1D6728u; }\n"
		f["src/dev/62_telem.asm"] = "a:\n    mov eax, 1D66A0h\nb:\n    dd 0x1D672815\n    mov ebx, 1926952\n    mov ecx, 0x001D66D4\n%if SOME > 4\n    ret\n%endif\n"
		f["src/asm/a.asm"] = "shared_asm:\n%ifdef TELEM\n    call [0x1D6728]\n%endif\n%ifdef NOPE\n    call [0x1D6688]\n%endif\n    call [0x1D6704]\n%if OTHER > 4\n    ret\n%endif\n"
	})
	got := map[string]bool{}
	for _, f := range fs {
		tok := "undecidable"
		if !strings.Contains(f.Msg, "cannot decide") {
			errIf(t, f.Rule != "alloc-dev" || !strings.Contains(f.Fix, "dv_pool_alloc"), "finding without its fix: %+v", f)
			tok = strings.SplitN(strings.SplitN(f.Msg, "`", 3)[1], "`", 2)[0]
		}
		got[f.File+":"+strconv.Itoa(f.Line)+" "+tok] = true
	}
	want := []string{
		"src/asm/a.asm:3 0x1D6728", "src/asm/a.asm:9 undecidable",
		"src/dev/62_telem.asm:2 1D66A0h", "src/dev/62_telem.asm:4 0x1D672815", "src/dev/62_telem.asm:5 1926952", "src/dev/62_telem.asm:6 0x001D66D4",
		"src/dev/dv_mem.c:2 fb_pool_alloc", "src/dev/dv_mem.c:6 0x1D6728", // a wrapper is not allowed even in dv_kmem
		"src/dev/xx.c:3 kx_export(165)", "src/dev/xx.c:5 kx_export(0xB8)", "src/dev/xx.c:6 D3DDevice_CreateTexture", "src/dev/xx.c:7 CreateVertexBuffer",
		"src/dev/xx.c:9 RtlAllocateHeap", "src/dev/xx.c:9 XMemAlloc", "src/dev/xx.c:9 MmCreateKernelStack", "src/dev/xx.c:10 0x1D6728u",
		"src/occ.c:8 ExAllocatePool", "src/occ.c:9 0x1D66A0", "src/occ.c:12 ExAllocatePoolWithTag",
	}
	for _, w := range want {
		errIf(t, !got[w], "missing %s", w)
		delete(got, w)
	}
	for g := range got {
		t.Errorf("false finding %s", g)
	}
}

// the region-setup function with no allocator left is a stale row
func TestAllocDevRegionSetupStale(t *testing.T) {
	fs := allocRun(t, func(f map[string]string) {
		f["src/dev/dv_mem.c"] = strings.Replace(f["src/dev/dv_mem.c"], "0x1D66A0", "0x1234", 1)
	})
	errIf(t, len(fs) != 1 || fs[0].File != allocatorsFile || !strings.Contains(fs[0].Msg, "holds no kernel allocator"), "%+v", fs)
}

// an include that does not resolve must not be skipped silently
func TestAllocDevUnresolvedIncludeIsAnError(t *testing.T) {
	cc := allocCC(t)
	tr, root := allocFixture(t, func(f map[string]string) {
		f["src/halo720.asm"] += "%include \"asm/missing.asm\"   ; typo\n"
	})
	if _, err := allocScan(context.Background(), tr, root, cc); err == nil || !strings.Contains(err.Error(), "missing.asm") {
		t.Errorf("err = %v", err)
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
		errIf(t, err != nil || len(fs) != 1 || fs[0].File != allocatorsFile, "%s: %+v %v", name, fs, err)
	}
}

// own and reldev read the definitions of the same views: the file of every name, and the names only a dev view defines.
func TestViewDefinitionsForOwnAndReldev(t *testing.T) {
	cc := allocCC(t)
	tr, root := allocFixture(t, nil)
	all, fns, err := ownCFiles(context.Background(), tr, root, cc)
	occ := fns["src/occ.c"]
	fatalIf(t, err != nil || occ["shared"] != "src/occ.c" || occ["dv_pool_alloc"] != "src/dev/dv_mem.c", "%v %v", fns, err)
	const sh = "src/features/shadows.c"
	fatalIf(t, all[sh]["shadows"] != sh || fns[sh]["shadows"] != "", "a variable is no function: %v %v", all, fns)
	set, err := reldevDerive(context.Background(), tr, root, cc)
	fatalIf(t, err != nil || len(set.C) != 3 || set.C["OCC_tuser"] != reldevSite{"src/occ.c", 5} || set.Asm["telem_glue"].Line != 1 || len(set.Asm) != 1, "%+v %v", set, err)
}

func TestAllocCFuncNames(t *testing.T) {
	src := "#pragma GCC target(\"no-sse\")\nstatic u32 a1(u32 n) { return 1; }\nvoid *__attribute__((stdcall)) b2(u32 n)\n{\n  if (n) { return 0; }\n  return 7;\n}\n" +
		"u32 tab[] = { 1, 2 };\n#define M(x) x\nstruct s { int a; };\nint c3(void);\nu32 d4(u32 x) { u32 k = 0x1D6728; return k; }\n"
	// a prototype and a directive are <top>, a header belongs to its function
	for m, w := range map[string]string{"return 1": "a1", "static u32 a1": "a1", "return 0": "b2", "return 7": "b2", "0x1D6728": "d4", "c3(void)": "<top>", "M(x)": "<top>"} {
		got := labelAt(cFuncLabels(src), strings.Index(src, m))
		errIf(t, got != w, "%q: %q, want %q", m, got, w)
	}
}
