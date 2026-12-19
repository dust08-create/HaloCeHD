package main

import (
	"bytes"
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"slices"
	"sync"
	"time"
)

// refused is a build that did not start (a bad flag or tag, a dirty tree, an output that exists): exit 2.
type refused struct{ error }

// runContext is the context of one run: cancelled by Ctrl-C (the running tools are killed and the h7-* temp
// directories removed as the steps return) and by --timeout.
func runContext(a *buildArgs) (context.Context, context.CancelFunc) {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	if a.timeout <= 0 {
		return ctx, stop
	}
	tctx, cancel := context.WithTimeout(ctx, time.Duration(a.timeout)*time.Second)
	return tctx, func() { cancel(); stop() }
}

func setFlag(dst *string, set *bool) func(string) error {
	return func(s string) error { *dst, *set = s, true; return nil }
}

func buildFlags(fs *flag.FlagSet, a *buildArgs) {
	boolVar, stringVar := fs.BoolVar, fs.StringVar
	fs.IntVar(&a.timeout, "timeout", 300, "seconds the whole run may take before the tools are killed (0 = no limit)")
	stringVar(&a.flavour, "flavour", "", "release, playtest or dev (default: release)")
	boolVar(&a.playtest, "playtest", false, "alias of --flavour playtest (h720-build)")
	boolVar(&a.dev, "dev", false, "alias of --flavour dev (h720-build)")
	boolVar(&a.ownerTest, "owner-test", false, "playtest or dev: the owner's pad switches (OWNERTEST); the tag gets an o")
	boolVar(&a.dbgStats, "dbg-stats", false, "release or playtest: the debug lines of the stats page (PFDBG); the tag gets a d")
	boolVar(&a.detCtr, "det-ctr", false, "dev only: the detail counters inside GEAA and the culler (DETCTR, #779; a one-off measurement build); the tag gets a c")
	stringVar(&a.dbg, "dbg", "", "dev only: Tier 2 probes (arena,flight,nv2a,stack,d3d,memguard or all)")
	boolVar(&a.covBranch, "cov-branch", false, "dev only: enable -fsanitize-coverage=trace-pc branch coverage (#1099 Slice 2a)")
	stringVar(&a.covFiles, "cov-files", "", "dev only: comma-separated repo-relative .c files for --cov-branch")
	boolVar(&a.noKernel, "no-kernel", false, "no H7KRNL section and no kernel pin in the cave (a build on a machine without the pinned kernel's bytes; src/recipe/kernel.tsv, h7 kernel)")
	stringVar(&a.rate, "rate", "", "a rating build: pin one lever (rad, dec, res, shd, geaa, ip, ptl, tl, ai); owner-test playtest or dev")
	fs.Func("opt", "the C optimization: O2, Os or O3 (default: H720_COPT, else O2); appends -o2, -os or -o3 to the tag", setFlag(&a.opt, &a.optSet))
	stringVar(&a.root, "root", "", "the checkout (default: the current directory)")
	stringVar(&a.recipeDir, "recipe", "", "the recipe directory (default: ROOT/src/recipe)")
	fs.Func("cave-size", "override the cave size (int(x, 0): 0x..., 1_000)", setFlag(&a.caveSize, &a.caveSet))
}

func init() {
	register(&Cmd{
		Name:  "build",
		Short: "build the xbe of a flavour from src/recipe (xbe, map, syms, nm, json); cached",
		Usage: "h7 build [TAG] [--tag T] [--flavour F | --all] [--opt L] [--out FILE] [--owner-test] [--dbg-stats] [--det-ctr] [--dbg PROBES] [--rate LEVER] [--dirty] [--force] [--no-cache]",
		Help: `
Builds what h720-build builds, byte for byte (the S3 matrix of #734 proves it), reading only src/recipe/*.tsv:
the stock xbe + the .cave section, the C module (gcc), the asm (nasm), the hook patch. Outputs next to --out
(default builds/TAG.xbe): .xbe .map .syms .nm .json. Tags are never reused (--force overwrites).
  TAG / --tag T   the full tag of one flavour (dev needs "dev" in it, --owner-test an o, --dbg-stats a d before the flavour suffix,
                  as h720-build); with --all the base tag: each flavour adds its markers and suffix (t1 -> t1, t1p, t1dev).
  --all           the three flavours in parallel; --owner-test skips release, --dbg-stats skips dev (their rules).
  --rate LEVER    a rating build (#330, was H720_RATE); the lever is pinned under the owner's BACK + D-pad.
  --dirty         build from a dirty tree or outside git (local experiments only; never cached).
Cache: %LOCALAPPDATA%\h7\cache, keyed on the git tree id of src/, the stock sha, the toolchain versions and everything
that selects the bytes; the 12 newest entries are kept (cacheKeep). H7_CACHE=DIR moves it, H7_CACHE=off or --no-cache skips it.
Stock xbe (local only, sha-checked): H7_BASE_XBE=<file>, else <root>/base/ (the stock_name of src/recipe/image.tsv), else base/ of a parent folder or its main checkout
(the project folder), so a clean clone, a reviewer's checkout and the gate's merge worktree find it.
Environment: H720_CC, H720_LD, H720_NASM, H720_TOOLCHAIN (the tools: found by walking up from the current directory or this program to a toolchain/bin, so a checkout outside the project folder (outside wt/) needs H720_TOOLCHAIN=<project>/toolchain/bin, the folder holding i686-elf-gcc.exe), H720_COPT.
Exit: 0 built, 1 a build step failed, 2 refused (bad flag, bad tag, dirty tree, output exists).
Example: h7 build t744d --opt O3 --flavour playtest --dbg-stats`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var a buildArgs
			buildFlags(fs, &a)
			boolVar, stringVar := fs.BoolVar, fs.StringVar
			boolVar(&a.all, "all", false, "the three flavours, in parallel")
			stringVar(&a.out, "out", "", "the xbe path (default ROOT/builds/TAG.xbe); .map .syms .nm .json beside it")
			stringVar(&a.src, "src", "", "the asm entry (default src/halo720.asm; local experiments)")
			boolVar(&a.dirty, "dirty", false, "build from a dirty tree or outside git")
			boolVar(&a.force, "force", false, "overwrite existing outputs")
			boolVar(&a.noCache, "no-cache", false, "do not read or write the build cache")
			stringVar(&a.tag, "tag", "", "the tag (or give it as the first argument)")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 1 || len(pos) == 1 && a.tag != "" {
					return exitf(c.Err, ExitRefused, "h7 build: one tag, please (got %v and --tag %q)", pos, a.tag)
				}
				if len(pos) == 1 {
					a.tag = pos[0]
				}
				if a.tag == "" {
					return exitf(c.Err, ExitRefused, "h7 build: a tag is required (h7 build TAG)")
				}
				if a.all && (a.flavour != "" || a.playtest || a.dev || a.out != "" || a.src != "" || a.caveSet) {
					return exitf(c.Err, ExitRefused, "h7 build: --all builds the three flavours: no --flavour, --playtest, --dev, --out, --src or --cave-size")
				}
				return runBuild(c, &a)
			}
		},
	})
}

func resolveFlavourSpecs(c *Ctx, a *buildArgs, r *Recipe, root, cmdName string, fls []*Flavour) ([]*spec, bool) {
	if len(fls) == 0 {
		for i := range r.Flavours {
			fls = append(fls, &r.Flavours[i])
		}
	}
	var specs []*spec
	for _, f := range fls {
		if why := r.excluded(f, a.ownerTest, a.dbgStats, a.detCtr); why != "" {
			xfp(c.Err, "WARN: %s: skipped, %s\n", f.Name, why)
			continue
		}
		sp, err := resolve(a, r, root, f.Name, r.flavourTag(a.tag, f, a.ownerTest, a.dbgStats, a.detCtr))
		if err != nil {
			xfp(c.Err, "%s: %s: %v\n", cmdName, f.Name, err)
			return nil, false
		}
		specs = append(specs, sp)
	}
	return specs, true
}

func runSpecsConcurrently(a *buildArgs, n int, fn func(context.Context, int) error) ([]error, []bool) {
	pctx, stop := runContext(a)
	defer stop()
	ctx, cancel := context.WithCancel(pctx) // the first failed flavour cancels the others
	defer cancel()
	errs := make([]error, n)
	var wg sync.WaitGroup
	for i := range n {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if errs[i] = fn(ctx, i); errs[i] != nil {
				cancel()
			}
		}()
	}
	wg.Wait()
	shows := make([]bool, n)
	for i, err := range errs {
		if err == nil {
			continue
		}
		if pctx.Err() != nil {
			errs[i], shows[i] = ctxCause(pctx), true
		} else {
			shows[i] = !errors.Is(err, context.Canceled) // cancelled by a sibling's failure
		}
	}
	return errs, shows
}

func runBuild(c *Ctx, a *buildArgs) int {
	root, r, err := resolveRoot(a)
	if err != nil {
		return exitf(c.Err, ExitRefused, "h7 build: %v", err)
	}
	var specs []*spec
	if a.all {
		var ok bool
		if specs, ok = resolveFlavourSpecs(c, a, r, root, "h7 build", nil); !ok {
			return ExitRefused
		}
	} else if sp, err := resolve(a, r, root, a.flavour, a.tag); err != nil {
		return exitf(c.Err, ExitRefused, "h7 build: %v", err)
	} else {
		specs = []*spec{sp}
	}
	if len(specs) == 0 {
		return exitf(c.Err, ExitRefused, "h7 build: nothing was built: every flavour was skipped")
	}
	outs := make([]bytes.Buffer, len(specs))
	errs, shows := runSpecsConcurrently(a, len(specs), func(ctx context.Context, i int) error {
		return specs[i].buildOne(ctx, a, &outs[i])
	})
	code := ExitPass
	for i, sp := range specs {
		if len(specs) > 1 {
			xfp(c.Out, "== %s\n", sp.fl.Name)
		}
		io.Copy(c.Out, &outs[i])
		if shows[i] {
			xfp(c.Err, "h7 build: %s: %v\n", sp.fl.Name, errs[i])
			var rf refused
			if errors.As(errs[i], &rf) {
				code = max(code, ExitRefused)
			} else if code == ExitPass {
				code = ExitFail
			}
		}
	}
	return code
}

// excluded says why a flavour has no build under the variants of an --all run ("" = it has one).
func (r *Recipe) excluded(f *Flavour, owner, dbg, det bool) string {
	on := map[string]bool{}
	r.mark(on, *f)
	if v := r.variant("owner-test"); owner && !requiresMet(*v, on) {
		return "--owner-test needs " + fmt.Sprint(v.Requires)
	}
	if v := r.variant("det-ctr"); det && !requiresMet(*v, on) {
		return "--det-ctr needs " + fmt.Sprint(v.Requires)
	}
	if v := r.variant("dbg-stats"); dbg && slices.Contains(v.Refuses, f.Name) {
		return "--dbg-stats is refused on this flavour"
	}
	return ""
}
