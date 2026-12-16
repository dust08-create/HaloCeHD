package main

import (
	"context"
	"flag"
	"fmt"
	"strings"
	"sync"
)

func init() {
	register(&Cmd{
		Name:  "cave",
		Short: "does each flavour fit its cave? (C module + asm, no image; all three in parallel)",
		Usage: "h7 cave [FLAVOUR...] [--opt L] [--tag T] [--owner-test] [--dbg-stats] [--cave-size N]",
		Help: `
Lays out the cave of each named flavour (default: all three, in parallel) exactly as h7 build does, without the image,
and prints one line each: "cave <flavour>: size 0x.., used 0x.., free N B". The cave sizes are in src/recipe/flavours.tsv
(cave_o2 for O2 and Os, cave_o3 for O3). A flavour that does not fit is a failure with the overflow in bytes and the
D-arch-13 fix: grow its cave in flavours.tsv by at least that much, page aligned.
  --tag T   the base tag (default h7cave): each flavour adds its markers and suffix, so the tag strings in the cave have the real length.
Exit: 0 every flavour fits, 1 one does not (or a step failed), 2 bad arguments.
Example: h7 cave dev --opt O3`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var a buildArgs
			buildFlags(fs, &a)
			fs.StringVar(&a.tag, "tag", "h7cave", "the base tag")
			return func(c *Ctx, pos []string) int {
				fail := func(f string, args ...any) int {
					fmt.Fprintf(c.Err, "h7 cave: "+f+"\n", args...)
					return ExitRefused
				}
				root, r, err := resolveRoot(&a)
				if err != nil {
					return fail("%v", err)
				}
				var fls []*Flavour
				for _, n := range pos {
					var f *Flavour
					for i := range r.Flavours {
						if r.Flavours[i].Name == n {
							f = &r.Flavours[i]
						}
					}
					if f == nil {
						return fail("unknown flavour %q", n)
					}
					fls = append(fls, f)
				}
				if len(fls) == 0 {
					for i := range r.Flavours {
						fls = append(fls, &r.Flavours[i])
					}
				}
				start := clk.Now()
				var specs []*spec
				for _, f := range fls {
					if why := r.excluded(f, a.ownerTest, a.dbgStats, a.detCtr); why != "" {
						fmt.Fprintf(c.Err, "WARN: %s: skipped, %s\n", f.Name, why)
						continue
					}
					sp, err := resolve(&a, r, root, f.Name, r.flavourTag(a.tag, f, a.ownerTest, a.dbgStats, a.detCtr))
					if err != nil {
						return fail("%s: %v", f.Name, err)
					}
					specs = append(specs, sp)
				}
				if len(specs) == 0 {
					return fail("nothing to check: every flavour was skipped")
				}
				pctx, stop := runContext(&a)
				defer stop()
				ctx, cancel := context.WithCancel(pctx) // the first failure cancels the others
				defer cancel()
				used := make([]int64, len(specs))
				errs := make([]error, len(specs))
				var wg sync.WaitGroup
				for i, sp := range specs {
					wg.Add(1)
					go func() {
						defer wg.Done()
						if used[i], errs[i] = sp.caveFit(ctx); errs[i] != nil {
							cancel()
						}
					}()
				}
				wg.Wait()
				code := ExitPass
				for i, sp := range specs {
					if e, show := buildItemErr(pctx, errs[i]); show {
						fmt.Fprintf(c.Err, "h7 cave: %s: %v\n", sp.fl.Name, e)
						code = ExitFail
						continue
					}
					if errs[i] != nil {
						continue
					}
					// the room is the page-rounded section, the size compile checks the bytes against
					fmt.Fprintln(c.Out, fitLine(sp.fl.Name, sp.caveRS(), used[i]))
					if over := caveOver(sp.caveRS(), used[i]); over > 0 {
						fmt.Fprintf(c.Err, "FAIL: cave overflow by %d bytes (0x%x). Fix (D-arch-13): grow cave_o2 (cave_o3 for O3) of %s in src/recipe/flavours.tsv by at least that, page aligned\n", over, over, sp.fl.Name)
						code = ExitFail
					}
				}
				verdict := "PASS"
				if code != ExitPass {
					verdict = "FAIL"
				}
				names := make([]string, len(specs))
				for i, sp := range specs {
					names[i] = sp.fl.Name
				}
				fmt.Fprintf(c.Out, "cave %s: %s -%s in %.1f s\n", verdict, strings.Join(names, " "), specs[0].opt, clk.Now().Sub(start).Seconds())
				return code
			}
		},
	})
}
