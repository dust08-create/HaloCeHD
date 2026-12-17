package main

import (
	"flag"
	"fmt"
	"os"
	"strings"
)

func init() {
	register(&Cmd{
		Name:  "info",
		Short: "what a build of one flavour is: defines, offsets, caves, C flags (from src/recipe)",
		Usage: "h7 info [--flavour F] [--playtest] [--dev] [--owner-test] [--dbg-stats] [--opt L] [--cave-size N] [--defines A,B] [--tag T] [--cc CC] [--copt -OX] [--root DIR] [--json]",
		Help: `
Derives the build recipe of one flavour from the data files in src/recipe/*.tsv. With --json it prints exactly the
line "h720-build --info" prints (same keys, order and separators): that is the parity proof for #741, and the answer
the build and cave commands will read (#734 S3). Without --json it prints a short summary.
  --flavour F     release, playtest or dev (the same as the switch; a contradicting switch is refused)
  --playtest --dev --owner-test --dbg-stats   the h720-build switches (--dev implies --playtest)
  --opt L         O2, Os or O3 (else H720_COPT, default -O2)    --tag T   applies the level suffix (-o2, -os, -o3)
  --cave-size N   overrides the cave size (int(x, 0): 0x..., 0o..., 0b..., 1_000)    --defines A,B   replaces the -D list
  --cc CC --copt -OX   the compiler (else H720_CC or the toolchain) and its default level
  --root DIR      the checkout (default: the current directory); --recipe DIR the data files (default: ROOT/src/recipe)
Environment: H720_CC, H720_COPT, H720_TOOLCHAIN, and H720_RATE (rating build, see variants.tsv).
A refused level or tag prints {"error": ...} and exits 0, as h720-build does.
Exit: 0 answered, 2 bad arguments or an unreadable or invalid recipe.
Example: h7 info --dev --opt O3 --tag t1 --json`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var a infoArgs
			var asJSON bool
			fs.StringVar(&a.flavour, "flavour", "", "")
			fs.BoolVar(&a.playtest, "playtest", false, "")
			fs.BoolVar(&a.dev, "dev", false, "")
			fs.BoolVar(&a.ownerTest, "owner-test", false, "")
			fs.BoolVar(&a.dbgStats, "dbg-stats", false, "")
			fs.BoolVar(&asJSON, "json", false, "print the h720-build --info line")
			fs.StringVar(&a.root, "root", "", "")
			fs.StringVar(&a.recipeDir, "recipe", "", "")
			fs.StringVar(&a.cc, "cc", "", "")
			fs.StringVar(&a.copt, "copt", "", "")
			fs.Func("opt", "", setFlag(&a.opt, &a.optSet))
			fs.Func("tag", "", setFlag(&a.tag, &a.tagSet))
			fs.Func("defines", "", setFlag(&a.defines, &a.defSet))
			fs.Func("cave-size", "", setFlag(&a.caveSize, &a.caveSet))
			return func(c *Ctx, pos []string) int {
				if len(pos) > 0 {
					return exitf(c.Err, ExitRefused, "h7 info: unexpected %s", pos[0])
				}
				root, r, err := resolveRoot(&buildArgs{root: a.root, recipeDir: a.recipeDir})
				if err != nil {
					return exitf(c.Err, ExitRefused, "h7 info: %v", err)
				}
				if a.root == "" {
					a.root = root
				}
				out, err := r.Info(a, os.LookupEnv)
				if err != nil {
					return exitf(c.Err, ExitRefused, "h7 info: %v", err)
				}
				if !asJSON {
					out = summary(out)
				}
				fmt.Fprint(c.Out, out)
				return ExitPass
			}
		},
	})
}

// summary prints the headline keys of an info line, one per row.
func summary(line string) string {
	var sb strings.Builder
	for _, k := range []string{"error", "opt", "tag", "flavour", "c_defines", "occ_off", "cave_size", "cc"} {
		if v, ok := jsonField(line, k); ok {
			fmt.Fprintf(&sb, "%-10s %s\n", k, v)
		}
	}
	return sb.String()
}

// jsonField returns the raw value text of a top-level key of one of our info lines (keys are plain ASCII words).
func jsonField(line, key string) (string, bool) {
	_, rest, ok := strings.Cut(line, `"`+key+`": `)
	if !ok {
		return "", false
	}
	if strings.HasPrefix(rest, "[") {
		return rest[:strings.Index(rest, "]")+1], true
	}
	if end := strings.Index(rest, `, "`); end >= 0 {
		return rest[:end], true
	}
	return strings.TrimRight(rest, "}\n"), true
}
