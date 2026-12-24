package main

import (
	"encoding/json"
	"strings"

	"halo720/tools/ratchet"
)

// Verdicts, in the order of the exit codes.
const (
	VPass    = "PASS"
	VFail    = "FAIL"
	VRefused = "REFUSED"
	VTool    = "TOOL"
	VSkipped = "SKIPPED"
)

// Exit codes (the contract every command keeps).
const (
	ExitPass    = 0 // every selected check passed
	ExitFail    = 1 // a check found a problem
	ExitRefused = 2 // h7 would not start (dirty tree, bad base, bad arguments): nothing was judged
	ExitTool    = 4 // a tool a check needs is missing or broke, or the whole gate passed 600 s: nothing can be said (3 is retired)
)

// exitFor maps a verdict to its exit code.
func exitFor(v string) int {
	switch v {
	case VPass:
		return ExitPass
	case VFail:
		return ExitFail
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
	Verdict        string    `json:"verdict"` // PASS FAIL TOOL, or SKIPPED
	WallS          float64   `json:"wall_s"`
	CPUS           float64   `json:"cpu_s"` // CPU seconds (user + kernel) of the process trees the check started
	RanBecause     string    `json:"ran_because,omitempty"`
	SkippedBecause string    `json:"skipped_because,omitempty"`
	Findings       []Finding `json:"findings,omitempty"`
	ToolError      string    `json:"tool_error,omitempty"`
	Info           []string  `json:"info,omitempty"` // facts the check reports whatever its verdict (the release delta, the cave room)
}

// Report is the whole run.
type Report struct {
	Command        string                   `json:"command"` // "check" or "gate"
	Verdict        string                   `json:"verdict"`
	Message        string                   `json:"message,omitempty"` // a refusal's reason
	WallS          float64                  `json:"wall_s"`
	CPUS           float64                  `json:"cpu_s,omitempty"`   // CPU seconds of the whole run: h7 itself plus the process trees of its checks
	Ratchet        *ratchet.Report          `json:"ratchet,omitempty"` // the budget stage's judgement of targets.tsv
	Base           string                   `json:"base,omitempty"`
	BaseSHA        string                   `json:"base_sha,omitempty"`
	MergeBase      string                   `json:"merge_base,omitempty"`
	Merge          bool                     `json:"merge,omitempty"`  // gate --merge: the checks judged the merge result, not the head alone
	Merged         string                   `json:"merged,omitempty"` // sha of the merge commit the checks judged
	Head           string                   `json:"head,omitempty"`
	ReleaseChanged bool                     `json:"release_changed,omitempty"` // release XBE bytes differ from main
	NoRAMBank      bool                     `json:"no_ram_bank,omitempty"`     // owner reverse waiver: lower best RAM without banking
	HWBank         *HWBankStamp             `json:"hw_bank,omitempty"`         // #1222: console release XBE exchange-rate bank, settled on merge
	ToolBanks      []ratchet.ToolBankResult `json:"tool_banks,omitempty"`      // #1222: one isolated bank per touched PC tool executable
	ChangedFuncs   *[]string                `json:"changed_funcs,omitempty"`   // changed C funcs in dev .cave text (#964)
	Checks         []CheckResult            `json:"checks,omitempty"`
}

// aggregate is the run's verdict: a FAIL is definitive and wins, then a broken tool. Skipped checks do not count.
func aggregate(rs []CheckResult) string {
	v := VPass
	for _, r := range rs {
		if r.Verdict == VFail {
			return VFail
		}
		if r.Verdict == VTool {
			v = VTool
		}
	}
	return v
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
	if r.Verdict == VRefused || (r.Verdict == VTool && len(r.Checks) == 0) || r.Message != "" {
		return xsp("h7 %s: %s  %s\n", r.Command, r.Verdict, r.Message)
	}
	skipped := 0
	for _, c := range r.Checks {
		if c.Verdict == VSkipped {
			skipped++
		}
	}
	note := ""
	if r.Merge {
		note = " (merge)"
		if r.Merged != "" {
			note = " (merge result " + short(r.Merged) + ")"
		}
	}
	xfp(&b, "h7 %s: %s  base %s head %s%s  %d ran, %d skipped  %.1fs\n",
		r.Command, r.Verdict, short(r.MergeBase), short(r.Head), note, len(r.Checks)-skipped, skipped, r.WallS)
	for _, c := range r.Checks {
		if verbose {
			why := c.RanBecause
			if c.Verdict == VSkipped {
				why = c.SkippedBecause
			}
			xfp(&b, "  %-12s %-7s %6.2fs wall %6.2fs cpu  %s\n", c.ID, c.Verdict, c.WallS, c.CPUS, why)
		}
		for _, l := range c.Info {
			xfp(&b, "  %s\n", l)
		}
		for _, f := range c.Findings {
			loc := f.File
			if f.Line > 0 {
				loc = xsp("%s:%d", f.File, f.Line)
			}
			if loc != "" {
				loc += ": "
			}
			xfp(&b, "FAIL %s %s%s  fix: %s\n", c.ID, loc, f.Msg, f.Fix)
		}
		if c.Verdict == VTool {
			xfp(&b, "TOOL %s %s  fix: install or repair the tool named\n", c.ID, c.ToolError)
		}
	}
	return b.String()
}

// JSON renders the report as indented JSON.
func (r *Report) JSON() []byte {
	b, _ := json.MarshalIndent(r, "", "  ")
	return append(b, '\n')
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
	out = out[:min(len(out), toolMsgBytes)]
	return xsp("%s\n... (%d of %d lines shown; the full log is in the build's own output: rerun the build with h7 build)", out, len(keep), len(lines))
}
