package main

import (
	"bufio"
	"bytes"
	"context"
	"path"
	"slices"
	"strconv"
	"strings"
)

// gotest (#818): `go test` for every Go package the change touches. The gate used to judge the tool's own tests never
// (h7 passed while `go test ./...` in tools/h7 failed). Author pass and plain gate: the packages with a changed .go
// file. `gate --merge`: the same, read from the merge result. go.mod or go.sum changed: the whole tools/ module.
// The whole module on every Go change was measured (#818): 115 s cold, 230 s on the gate (tools/scratch and tools/xbx run
// 94 s each, and a fresh merge worktree has new file mtimes, so Go's test cache misses): too close to any budget. Go's test cache keeps a repeat run to a lookup; the
// tests behind -tags e2e / -tags real are not run (see docs/modules/gate.md, Budgets).

func init() {
	registerCheck(&Check{
		ID:     "gotest",
		Short:  "go test passes for every changed Go package under tools/",
		Rule:   "#818",
		Core:   true, // #923: the tests and their coverage are not judged away by expiry
		Inputs: append([]string{"**/*.go", "go.mod", "go.sum"}, hostSrc...),
		Run:    checkGoTest,
	})
}

const gotestMaxSec = 120.0

// hostSrc is the console C that tools/hosttest compiles or reads: a change to one runs that package, though no .go file changed.
var hostSrc = []string{
	"src/diskmode.h", "src/pf_cal.h", "src/sv_path.h", "src/sv_scan.h", "src/sv_scan.c",
	"src/sv_imp.h", "src/sv_ui.h", "src/fsx.c",
	"src/mem_contract.h", "src/memory.h", "src/memory.c", "src/gov.h", "src/gov.c", "src/occ_*.c",
}

func hostSrcMatch(p string) bool {
	for _, pat := range hostSrc {
		if ok, _ := path.Match(pat, p); ok {
			return true
		}
	}
	return false
}

// goTestTargets turns the changes into `go test` package arguments: "./dir" per changed directory, or "./tools/..."
// for everything. A deleted file still names its directory (the package may fail without it); testdata is no package.
func goTestTargets(changes []Change, whole bool) []string {
	dirs := map[string]bool{}
	touched := false
	for _, c := range changes {
		for _, p := range []string{c.Path, c.Old} {
			if p == "" {
				continue
			}
			if p == "go.mod" || p == "go.sum" {
				touched, whole = true, true
				continue
			}
			if hostSrcMatch(p) {
				touched = true
				dirs["tools/hosttest"] = true
			}
			if path.Ext(p) != ".go" {
				continue
			}
			d := path.Dir(p)
			if d != "tools" && !strings.HasPrefix(d, "tools/") {
				continue // only the tools/ module is gated
			}
			if i := strings.Index(d+"/", "/testdata/"); i >= 0 {
				continue
			}
			touched = true
			dirs[d] = true
		}
	}
	if !touched {
		return nil
	}
	if whole {
		return []string{"./tools/..."}
	}
	var out []string
	for d := range dirs {
		out = append(out, "./"+d)
	}
	slices.Sort(out)
	return out
}

func checkGoTest(ctx context.Context, e *Env) ([]Finding, error) {
	args := goTestTargets(e.Changes, false)
	if len(args) == 0 {
		return nil, nil
	}
	prog, env := goTool(selfStarts(e.Root)...)
	if prog == "" {
		return nil, xef("no Go toolchain: put go on PATH or keep toolchain/go/bin in the project folder")
	}
	env = append(slices.Clone(env), "GOMEMLIMIT=192MiB")
	pre := []string{"test", "-short", "-trimpath", "-ldflags=-s -w", "-cover", "-count=1"} // skip DWARF gen + testlog hashing (#940, #1245)
	out, err := goTestRun(ctx, e, func(a ...string) ([]byte, error) { return runGo(ctx, e.Root, prog, env, a...) }, append(pre, args...))
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	if err == nil {
		e.Note("gotest", "go test %s: ok", strings.Join(args, " "))
		fs, cerr := coverFindings(ctx, e, parseCover(out))
		return append(fs, goTestDurationFindings(e, out)...), cerr
	}
	var fs []Finding
	sc := bufio.NewScanner(bytes.NewReader(out))
	sc.Buffer(make([]byte, 1<<20), 1<<20)
	for sc.Scan() {
		l := strings.TrimRight(sc.Text(), "\r")
		if strings.HasPrefix(l, "--- FAIL") || strings.HasPrefix(l, "FAIL\t") || strings.HasPrefix(l, "panic:") {
			fs = append(fs, Finding{Rule: "gotest", Msg: l, Fix: "run `go test " + strings.Join(args, " ") + "` in the checkout, fix the failing test or the code it judges"})
			if len(fs) >= 12 {
				break
			}
		}
	}
	if len(fs) == 0 { // a build or vet error prints no FAIL line of its own
		msg := trimS(out)
		if len(msg) > 600 {
			msg = msg[:600] + " ..."
		}
		fs = append(fs, Finding{Rule: "gotest", Msg: "go test failed: " + msg, Fix: "run `go test " + strings.Join(args, " ") + "` in the checkout and fix what it prints"})
	}
	return fs, nil
}

// failedPackages lists the packages `go test` reported as "FAIL\t<import path>\t<time>" as ./dir arguments. A build failure
// ("FAIL\t<pkg> [build failed]") counts too; it fails the rerun the same way.
func failedPackages(out []byte) []string {
	var pk []string
	for _, l := range strings.Split(string(out), "\n") {
		f := strings.Split(strings.TrimRight(l, "\r"), "\t")
		if len(f) >= 2 && f[0] == "FAIL" && strings.HasPrefix(f[1], "halo720/") {
			pk = append(pk, "./"+strings.TrimPrefix(strings.Fields(f[1])[0], "halo720/"))
		}
	}
	return pk
}

// goTestRun runs go test; a package that failed gets one fresh run (-count=1): tools/scratch counts every process of the
// machine and fails on a busy one. A real failure fails twice, a pass is noted so the flake stays visible; the output of the
// rerun is kept (its coverage lines are the package's).
func goTestRun(ctx context.Context, e *Env, run func(...string) ([]byte, error), args []string) ([]byte, error) {
	out, err := run(args...)
	if bad := failedPackages(out); err != nil && ctx.Err() == nil && len(bad) > 0 {
		out2, err2 := run(append([]string{"test", "-short", "-trimpath", "-ldflags=-s -w", "-cover", "-count=1"}, bad...)...)
		out = append(out, out2...)
		if err2 == nil {
			e.Note("gotest", "flaky: %s failed once and passed on a rerun", strings.Join(bad, " "))
			err = nil
		}
	}
	return out, err
}

func goTestDurationFindings(e *Env, out []byte) (fs []Finding) {
	for l := range strings.SplitSeq(string(out), "\n") {
		f := strings.Split(strings.TrimRight(l, "\r"), "\t")
		if len(f) < 3 || f[0] != "ok" || !strings.HasPrefix(f[1], "halo720/") {
			continue
		}
		secStr, ok := strings.CutSuffix(strings.TrimSpace(f[2]), "s")
		if !ok {
			continue
		}
		if sec, err := strconv.ParseFloat(secStr, 64); err == nil {
			e.Note("gotest", "%s: %.2fs", f[1], sec)
			if sec > gotestMaxSec {
				fs = append(fs, Finding{Rule: "gotest", Msg: xsp("%s took %.1fs (> %.0fs ceiling)", f[1], sec, gotestMaxSec), Fix: "parallelize or trim slow fixtures in " + f[1]})
			}
		}
	}
	return fs
}
