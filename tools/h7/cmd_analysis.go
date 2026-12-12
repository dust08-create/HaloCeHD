package main

import (
	"context"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

func init() {
	register(&Cmd{
		Name:  "analysis",
		Short: "the analysis link of every flavour: what no root reaches, per-function byte hashes, call edges",
		Usage: "h7 analysis [--out DIR] [-C DIR] [--dirty]",
		Help: `
Compiles each flavour's C module with one section per function and nothing inlined, links it with --gc-sections and
writes, per flavour, <flavour>.gc.txt (symbols no root reaches), <flavour>.defs.txt (symbols the flavour compiles),
<flavour>.fnhash.txt (hash, bytes, name of every function) and <flavour>.calls.txt (caller, callee per translation
unit) into --out (default builds/analysis). The checks dead, dupbin and own read the same result in memory; this
command is for looking at it. Results are cached by the tree id of src/ (not for a dirty tree).
Exit: 0 written, 1 a tool failed, 2 bad arguments.
Example: h7 analysis --out builds/analysis`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var dir, out string
			var dirty bool
			fs.StringVar(&dir, "C", "", "the checkout (default: the current directory)")
			fs.StringVar(&out, "out", "", "where the lists go (default: builds/analysis of the checkout)")
			fs.BoolVar(&dirty, "dirty", false, "accept a dirty tree (no cache)")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 0 {
					fmt.Fprintf(c.Err, "h7 analysis: unexpected argument %q\n", pos[0])
					return ExitRefused
				}
				start := clk.Now()
				root := dir
				if root == "" {
					root = "."
				}
				root = absSlash(root)
				rs, err := analysisLink(context.Background(), root, dirty)
				if err != nil {
					fmt.Fprintf(c.Err, "h7 analysis: %v\n", err)
					return ExitFail
				}
				if out == "" {
					out = filepath.Join(root, "builds", "analysis")
				}
				if err := os.MkdirAll(out, 0o755); err != nil {
					fmt.Fprintf(c.Err, "h7 analysis: %v\n", err)
					return ExitFail
				}
				lines := func(v []string) string {
					if len(v) == 0 {
						return ""
					}
					return strings.Join(v, "\n") + "\n"
				}
				for _, r := range rs {
					var calls []string
					for _, k := range r.Calls {
						calls = append(calls, k.TU+" "+k.Caller+" "+k.Callee)
					}
					for ext, v := range map[string][]string{"gc": r.GC, "defs": r.Defs, "fnhash": r.Hash, "calls": uniq(calls)} {
						if err := os.WriteFile(filepath.Join(out, r.Flavour+"."+ext+".txt"), []byte(lines(v)), 0o644); err != nil {
							fmt.Fprintf(c.Err, "h7 analysis: %v\n", err)
							return ExitFail
						}
					}
					fmt.Fprintf(c.Out, "%s: %d discarded, %d compiled, %d functions hashed, %d call edges\n", r.Flavour, len(r.GC), len(r.Defs), len(r.Hash), len(r.Calls))
				}
				fmt.Fprintf(c.Out, "analysis: %d flavours in %.1f s -> %s\n", len(rs), clk.Now().Sub(start).Seconds(), out)
				return ExitPass
			}
		},
	})
}
