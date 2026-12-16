package main

import (
	"strings"
	"testing"
)

// The source index behind `h7 map` (sxBuild): C and asm symbols, globals, call edges and the knob list, over a
// synthetic tree (no compiler, no git).
func TestSxBuildIndexesCAndAsm(t *testing.T) {
	t.Parallel()
	files := map[string]string{
		"src/hal/fctx.h": "struct fc_win { int pv; int ok; };\nextern struct fc_win fc_w;\nextern int set_quality;\nint proj_view(int *pv);\n",
		"src/fctx.c": "#include \"hal/fctx.h\"\nstruct fc_win fc_w;\nint set_quality = 1;\nstatic int helper(int x) { return x + fc_w.ok; }\n" +
			"int proj_view(int *pv) { return pv != 0; }\nvoid fc_window(void)\n{\n    if (set_quality) { fc_w.ok = helper(proj_view(&fc_w.pv)); }\n}\n",
		"src/tick.c":     "#ifdef FOO\nint tk_foo(void) { return 1; }\n#else\nstatic int __attribute__((unused)) tk_aux(int a) { return a; }\nint tk_step(void) { static int local_s = 0; return fc_w.ok + local_s; }\n#endif\n",
		"src/asm/a.asm":  "hook:\n    call OCC_fc_window\n    jmp done\ndone:\n    ret\ntable: dd 0\n",
		"src/gen/skip.c": "int skipped(void) { return 0; }\n",
		"README.md":      "not source\n",
	}
	ix := sxBuild(files)
	if len(ix.Files) != 4 || ix.Files["src/gen/skip.c"] != "" {
		t.Errorf("only the src files outside gen are indexed: %v", ix.FileNames)
	}
	byName := map[string]*sxSym{}
	for _, s := range ix.Syms {
		byName[s.Name] = s
	}
	for _, n := range []string{"proj_view", "fc_window", "helper", "tk_step", "tk_aux", "hook", "done"} {
		if byName[n] == nil {
			t.Errorf("symbol %s missing: %v", n, ix.ByName)
		}
	}
	if byName["skipped"] != nil {
		t.Error("a file under src/gen is not indexed")
	}
	var globs []string
	for _, g := range ix.Globals {
		globs = append(globs, g.Name)
	}
	if !strings.Contains(strings.Join(globs, " "), "fc_w") || !strings.Contains(strings.Join(globs, " "), "set_quality") {
		t.Errorf("globals: %v", globs)
	}
	// fc_window calls helper and proj_view
	fw := byName["fc_window"]
	if !strings.Contains(strings.Join(fw.Calls, " "), "helper") {
		t.Errorf("fc_window edges: %+v", fw)
	}
	foundCall := false
	for _, c := range ix.Calls {
		if strings.Contains(c[0], "fc_window") && strings.Contains(c[1], "proj_view") {
			foundCall = true
		}
	}
	if !foundCall {
		t.Errorf("call edges: %v", ix.Calls)
	}
	mods, err := sxParseModules(`{"hal": ["src/hal/*"], "core": ["src/*.c", "src/asm/*"]}`)
	if err != nil {
		t.Fatal(err)
	}
	knobs := sxControls(ix, mods)
	var names []string
	for _, k := range knobs {
		names = append(names, k.Name)
	}
	if !strings.Contains(strings.Join(names, " "), "set_quality") {
		t.Errorf("the gated set_ global is a knob: %v", names)
	}
	if got := sxOwner("src/fctx.c", mods); got != "core" {
		t.Errorf("owner of src/fctx.c = %q", got)
	}
}
