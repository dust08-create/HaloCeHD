package main

import (
	"context"
	"strings"
	"time"
)

// exec-bit (#155, replaces tests/host/test_shell_exec_bit.py): every tracked shell script under tools/ and every
// git hook under tools/hooks keeps git mode 100755. An edit from the Windows side silently drops the bit.

func init() {
	registerCheck(&Check{
		ID:     "exec-bit",
		Short:  "tracked tools/**/*.sh and tools/hooks/* keep git mode 100755",
		Rule:   "#155",
		Inputs: []string{"tools/**/*.sh", "tools/hooks/**"},
		Budget: 5 * time.Second,
		Run:    checkExecBit,
	})
}

// needsExec says which tracked paths must be executable.
func needsExec(p string) bool {
	return (strings.HasPrefix(p, "tools/") && strings.HasSuffix(p, ".sh")) || strings.HasPrefix(p, "tools/hooks/")
}

// judgeModes reads `git ls-tree -r -z` / `git ls-files -s -z` style records ("<mode> <type|sha...>\t<path>").
func judgeModes(records string) []Finding {
	var out []Finding
	for _, rec := range strings.Split(records, "\x00") {
		meta, p, ok := strings.Cut(rec, "\t")
		if !ok || !needsExec(p) {
			continue
		}
		mode, _, _ := strings.Cut(meta, " ")
		if mode == "120000" { // a symlink has no exec bit
			continue
		}
		if mode != "100755" {
			out = append(out, Finding{
				File: p, Rule: "exec-bit", Msg: "git mode is " + mode + ", want 100755",
				Fix: "git update-index --chmod=+x " + p,
			})
		}
	}
	return out
}

func checkExecBit(ctx context.Context, e *Env) ([]Finding, error) {
	args := []string{"ls-files", "-s", "-z", "--", "tools"}
	if e.Mode == ModeGate {
		args = []string{"ls-tree", "-r", "-z", "HEAD", "--", "tools"}
	}
	out, err := e.Git(ctx, args...)
	if err != nil {
		return nil, err
	}
	return judgeModes(string(out)), nil
}
