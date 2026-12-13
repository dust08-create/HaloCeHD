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

func buildFlags(fs *flag.FlagSet, a *buildArgs) {
	fs.IntVar(&a.timeout, "timeout", 300, "seconds the whole run may take before the tools are killed (0 = no limit)")
	fs.StringVar(&a.flavour, "flavour", "", "release, playtest or dev (default: release)")
	fs.BoolVar(&a.playtest, "playtest", false, "alias of --flavour playtest (h720-build)")
	fs.BoolVar(&a.dev, "dev", false, "alias of --flavour dev (h720-build)")
	fs.BoolVar(&a.ownerTest, "owner-test", false, "playtest or dev: the owner's pad switches (OWNERTEST); the tag gets an o")
	fs.BoolVar(&a.dbgStats, "dbg-stats", false, "release or playtest: the debug lines of the stats page (PFDBG); the tag gets a d")
	fs.BoolVar(&a.detCtr, "det-ctr", false, "dev only: the detail counters inside GEAA and the culler (DETCTR, #779; a one-off measurement build); the tag gets a c")
	fs.BoolVar(&a.noKernel, "no-kernel", false, "no H7KRNL section and no kernel pin in the cave (a build on a machine without the pinned kernel's bytes; src/recipe/kernel.tsv, h7 kernel)")
	fs.StringVar(&a.rate, "rate", "", "a rating build: pin one lever (rad, dec, res, shd, geaa, ip, ptl, tl, ai); owner-test playtest or dev")
	fs.Func("opt", "the C optimization: O2, Os or O3 (default: H720_COPT, else O2); appends -o2, -os or -o3 to the tag", func(s string) error { a.opt, a.optSet = s, true; return nil })
	fs.StringVar(&a.root, "root", "", "the checkout (default: the current directory)")
	fs.StringVar(&a.recipeDir, "recipe", "", "the recipe directory (default: ROOT/src/recipe)")
	fs.Func("cave-size", "override the cave size (int(x, 0): 0x..., 1_000)", func(s string) error { a.caveSize, a.caveSet = s, true; return nil })
}

func init() {
	register(&Cmd{
		Name:  "build",
		Short: "build the xbe of a flavour from src/recipe (xbe, map, syms, nm, json); cached",
		Usage: "h7 build [TAG] [--tag T] [--flavour F | --all] [--opt L] [--out FILE] [--owner-test] [--dbg-stats] [--det-ctr] [--rate LEVER] [--dirty] [--force] [--no-cache]",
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
Stock xbe (local only, sha-checked): H7_BASE_XBE=<file>, else <root>/base/defaultHaloCE.xbe, else base/ or HaloCeHD/base/ of a parent folder
(the project folder), so a clean clone, a reviewer's checkout and the gate's merge worktree find it.
Environment: H720_CC, H720_LD, H720_NASM, H720_TOOLCHAIN (the tools: found by walking up from the current directory or this program to a toolchain/bin, so a checkout outside the project folder (outside wt/) needs H720_TOOLCHAIN=<project>/toolchain/bin, the folder holding i686-elf-gcc.exe), H720_COPT, H720_CEXTRA, H720_LDEXTRA.
Exit: 0 built, 1 a build step failed, 2 refused (bad flag, bad tag, dirty tree, output exists).
Example: h7 build t744d --opt O3 --flavour playtest --dbg-stats`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var a buildArgs
			buildFlags(fs, &a)
			fs.BoolVar(&a.all, "all", false, "the three flavours, in parallel")
			fs.StringVar(&a.out, "out", "", "the xbe path (default ROOT/builds/TAG.xbe); .map .syms .nm .json beside it")
			fs.StringVar(&a.src, "src", "", "the asm entry (default src/halo720.asm; local experiments)")
			fs.StringVar(&a.imageSize, "image-size", "", "exact (default) or xploder")
			fs.BoolVar(&a.dirty, "dirty", false, "build from a dirty tree or outside git")
			fs.BoolVar(&a.force, "force", false, "overwrite existing outputs")
			fs.BoolVar(&a.noCache, "no-cache", false, "do not read or write the build cache")
			fs.StringVar(&a.tag, "tag", "", "the tag (or give it as the first argument)")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 1 || len(pos) == 1 && a.tag != "" {
					fmt.Fprintf(c.Err, "h7 build: one tag, please (got %v and --tag %q)\n", pos, a.tag)
					return ExitRefused
				}
				if len(pos) == 1 {
					a.tag = pos[0]
				}
				if a.tag == "" {
					fmt.Fprintln(c.Err, "h7 build: a tag is required (h7 build TAG)")
					return ExitRefused
				}
				if a.all && (a.flavour != "" || a.playtest || a.dev || a.out != "" || a.src != "" || a.caveSet) {
					fmt.Fprintln(c.Err, "h7 build: --all builds the three flavours: no --flavour, --playtest, --dev, --out, --src or --cave-size")
					return ExitRefused
				}
				return runBuild(c, &a)
			}
		},
	})
}

// planned is one build of a run: the spec and what to say if it was skipped.
type planned struct {
	sp   *spec
	skip string
	name string
}

func runBuild(c *Ctx, a *buildArgs) int {
	root, r, err := resolveRoot(a)
	if err != nil {
		fmt.Fprintf(c.Err, "h7 build: %v\n", err)
		return ExitRefused
	}
	var plan []planned
	if a.all {
		for i := range r.Flavours {
			f := &r.Flavours[i]
			tag := r.flavourTag(a.tag, f, a.ownerTest, a.dbgStats, a.detCtr)
			why := r.excluded(f, a.ownerTest, a.dbgStats, a.detCtr)
			if why != "" {
				plan = append(plan, planned{name: f.Name, skip: why})
				continue
			}
			sp, err := resolve(a, r, root, f.Name, tag)
			if err != nil {
				fmt.Fprintf(c.Err, "h7 build: %s: %v\n", f.Name, err)
				return ExitRefused
			}
			plan = append(plan, planned{sp: sp, name: f.Name})
		}
	} else {
		sp, err := resolve(a, r, root, a.flavour, a.tag)
		if err != nil {
			fmt.Fprintf(c.Err, "h7 build: %v\n", err)
			return ExitRefused
		}
		plan = append(plan, planned{sp: sp, name: sp.fl.Name})
	}
	outs := make([]bytes.Buffer, len(plan))
	errs := make([]error, len(plan))
	pctx, stop := runContext(a)
	defer stop()
	ctx, cancel := context.WithCancel(pctx) // the first failed flavour cancels the others
	defer cancel()
	var wg sync.WaitGroup
	built := 0
	for i, p := range plan {
		if p.sp == nil {
			fmt.Fprintf(c.Err, "WARN: %s: skipped, %s\n", p.name, p.skip)
			continue
		}
		built++
		wg.Add(1)
		go func() {
			defer wg.Done()
			if errs[i] = p.sp.buildOne(ctx, a, &outs[i]); errs[i] != nil {
				cancel()
			}
		}()
	}
	wg.Wait()
	code := ExitPass
	if built == 0 {
		fmt.Fprintln(c.Err, "h7 build: nothing was built: every flavour was skipped")
		return ExitRefused
	}
	for i, p := range plan {
		if p.sp == nil {
			continue
		}
		if len(plan) > 1 {
			fmt.Fprintf(c.Out, "== %s\n", p.name)
		}
		io.Copy(c.Out, &outs[i])
		if errs[i] != nil {
			if pctx.Err() != nil {
				errs[i] = ctxCause(pctx)
			} else if errors.Is(errs[i], context.Canceled) {
				continue // cancelled by a sibling's failure
			}
			fmt.Fprintf(c.Err, "h7 build: %s: %v\n", p.name, errs[i])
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
	if v := r.variant("dbg-stats"); dbg && contains(v.Refuses, f.Name) {
		return "--dbg-stats is refused on this flavour"
	}
	return ""
}
