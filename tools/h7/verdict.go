package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"strings"
)

// Verdicts, in the order of the exit codes.
const (
	VPass    = "PASS"
	VFail    = "FAIL"
	VRefused = "REFUSED"
	VBudget  = "BUDGET"
	VTool    = "TOOL"
	VSkipped = "SKIPPED"
)

// Exit codes (the contract every command keeps).
const (
	ExitPass    = 0 // every selected check passed
	ExitFail    = 1 // a check found a problem
	ExitRefused = 2 // h7 would not start (dirty tree, bad base, bad arguments): nothing was judged
	ExitBudget  = 3 // a check overran its budget: never a pass
	ExitTool    = 4 // a tool a check needs is missing or broke: nothing can be said about the change
)

// exitFor maps a verdict to its exit code.
func exitFor(v string) int {
	switch v {
	case VPass:
		return ExitPass
	case VFail:
		return ExitFail
	case VBudget:
		return ExitBudget
	case VTool:
		return ExitTool
	}
	return ExitRefused
}

// Finding is one problem a check found, with the line that tells the author how to fix it.
type Finding struct {
	File string `json:"file,omitempty"`
	Line int    `json:"line,omitempty"`
	Rule string `json:"rule"`
	Msg  string `json:"msg"`
	Fix  string `json:"fix"`
}

// CheckResult is one check's row in the report.
type CheckResult struct {
	ID             string    `json:"id"`
	Verdict        string    `json:"verdict"` // PASS FAIL BUDGET TOOL, or SKIPPED
	WallS          float64   `json:"wall_s"`
	FirstWallS     float64   `json:"first_wall_s,omitempty"` // the first, overrun run when the check was rerun alone (#866)
	BudgetS        float64   `json:"budget_s"`
	RanBecause     string    `json:"ran_because,omitempty"`
	SkippedBecause string    `json:"skipped_because,omitempty"`
	Findings       []Finding `json:"findings,omitempty"`
	ToolError      string    `json:"tool_error,omitempty"`
	Info           []string  `json:"info,omitempty"` // facts the check reports whatever its verdict (the release delta, the cave room)
}

// Report is the whole run.
type Report struct {
	Command   string        `json:"command"` // "check" or "gate"
	Verdict   string        `json:"verdict"`
	Message   string        `json:"message,omitempty"` // a refusal's reason
	WallS     float64       `json:"wall_s"`
	Base      string        `json:"base,omitempty"`
	BaseSHA   string        `json:"base_sha,omitempty"`
	MergeBase string        `json:"merge_base,omitempty"`
	Merge     bool          `json:"merge,omitempty"`  // gate --merge: the checks judged the merge result, not the head alone
	Merged    string        `json:"merged,omitempty"` // sha of the merge commit the checks judged
	Head      string        `json:"head,omitempty"`
	Checks    []CheckResult `json:"checks,omitempty"`
}

// aggregate is the run's verdict: a FAIL is definitive and wins, then an overrun, then a broken tool.
// Skipped checks do not count.
func aggregate(rs []CheckResult) string {
	var fail, budget, tool bool
	for _, r := range rs {
		switch r.Verdict {
		case VFail:
			fail = true
		case VBudget:
			budget = true
		case VTool:
			tool = true
		}
	}
	switch {
	case fail:
		return VFail
	case budget:
		return VBudget
	case tool:
		return VTool
	}
	return VPass
}

func short(sha string) string {
	if len(sha) > 8 {
		return sha[:8]
	}
	return sha
}

// Text renders the report: one verdict line, then one line per failure with its fix. verbose adds one line per check.
func (r *Report) Text(verbose bool) string {
	var b strings.Builder
	if r.Verdict == VRefused || (r.Verdict == VTool && len(r.Checks) == 0) {
		fmt.Fprintf(&b, "h7 %s: %s  %s\n", r.Command, r.Verdict, r.Message)
		return b.String()
	}
	if r.Message != "" { // a TOOL verdict reached after the checks ran (the stamp could not be written)
		fmt.Fprintf(&b, "h7 %s: %s  %s\n", r.Command, r.Verdict, r.Message)
		return b.String()
	}
	ran, skipped := 0, 0
	for _, c := range r.Checks {
		if c.Verdict == VSkipped {
			skipped++
		} else {
			ran++
		}
	}
	fmt.Fprintf(&b, "h7 %s: %s  base %s head %s%s  %d ran, %d skipped  %.1fs\n",
		r.Command, r.Verdict, short(r.MergeBase), short(r.Head), mergedNote(r), ran, skipped, r.WallS)
	for _, c := range r.Checks {
		if verbose {
			why := c.RanBecause
			if c.Verdict == VSkipped {
				why = c.SkippedBecause
			}
			fmt.Fprintf(&b, "  %-12s %-7s %5.2fs / %.0fs  %s\n", c.ID, c.Verdict, c.WallS, c.BudgetS, why)
		}
		for _, l := range c.Info {
			fmt.Fprintf(&b, "  %s\n", l)
		}
		for _, f := range c.Findings {
			loc := f.File
			if f.Line > 0 {
				loc = fmt.Sprintf("%s:%d", f.File, f.Line)
			}
			if loc != "" {
				loc += ": "
			}
			fmt.Fprintf(&b, "FAIL %s %s%s  fix: %s\n", c.ID, loc, f.Msg, f.Fix)
		}
		switch c.Verdict {
		case VBudget:
			fmt.Fprintf(&b, "BUDGET %s overran its %.0fs budget (first run %.1fs, rerun alone %.1fs, killed at the budget)  fix: it overran alone too, so the check is too slow for its budget: make it cheaper or raise Budget in its check_*.go\n", c.ID, c.BudgetS, c.FirstWallS, c.WallS)
		case VTool:
			fmt.Fprintf(&b, "TOOL %s %s  fix: install or repair the tool named\n", c.ID, c.ToolError)
		}
	}
	return b.String()
}

// JSON renders the report as indented JSON.
func (r *Report) JSON() []byte {
	b, _ := json.Marshal(r)
	var ind bytes.Buffer
	if json.Indent(&ind, b, "", "  ") != nil {
		return append(b, '\n')
	}
	ind.WriteByte('\n')
	return ind.Bytes()
}

// mergedNote is " merged <sha>" on a gate --merge report.
func mergedNote(r *Report) string {
	if !r.Merge {
		return ""
	}
	if r.Merged == "" {
		return " (merge)"
	}
	return " (merge result " + short(r.Merged) + ")"
}

const toolMsgLines, toolMsgBytes = 12, 2000

// capTool keeps a TOOL message readable: a failed build puts the whole compiler or linker log in the error. It keeps the
// first lines that name an error (error, undefined reference, fatal, cannot, ld:) and, failing that, the first lines.
func capTool(s string) string {
	lines := strings.Split(strings.TrimRight(s, "\r\n"), "\n")
	if len(lines) <= toolMsgLines && len(s) <= toolMsgBytes {
		return s
	}
	var keep []string
	for _, l := range lines {
		ll := strings.ToLower(l)
		if strings.Contains(ll, "error") || strings.Contains(ll, "undefined reference") || strings.Contains(ll, "fatal") ||
			strings.Contains(ll, "cannot") || strings.HasPrefix(ll, "ld:") {
			keep = append(keep, l)
		}
		if len(keep) == toolMsgLines {
			break
		}
	}
	if len(keep) == 0 {
		keep = lines[:min(toolMsgLines, len(lines))]
	}
	out := strings.Join(keep, "\n")
	if len(out) > toolMsgBytes {
		out = out[:toolMsgBytes]
	}
	return fmt.Sprintf("%s\n... (%d of %d lines shown; the full log is in the build's own output: rerun the build with h7 build)", out, len(keep), len(lines))
}
