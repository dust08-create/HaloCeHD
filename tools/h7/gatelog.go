package main

import (
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// h7Local is %LOCALAPPDATA%/h7/<name> (the user cache directory when that is unset), "" when neither exists.
func h7Local(name string) string {
	base := os.Getenv("LOCALAPPDATA")
	if base == "" {
		var err error
		if base, err = os.UserCacheDir(); err != nil {
			return ""
		}
	}
	return filepath.Join(base, "h7", name)
}

// stateDir is H7_STATE, default %LOCALAPPDATA%/h7/state: the machine-local files the gate and its stages share.
func stateDir() string {
	if d := os.Getenv("H7_STATE"); d != "" {
		return d
	}
	return h7Local("state")
}

// appendState adds text to a file of the state directory. A log that cannot be written is not a verdict: it is skipped.
func appendState(name, text string) {
	dir := stateDir()
	if dir == "" || os.MkdirAll(dir, 0o755) != nil {
		return
	}
	if f, err := os.OpenFile(filepath.Join(dir, name), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644); err == nil {
		defer f.Close()
		f.WriteString(text)
	}
}

// expiryRuns is how many merge runs a check may go without a FAIL (D-proc-290).
const expiryRuns = 50

// expiredChecks lists the checks that ran since the expiryRuns-th most recent merge run of gate.tsv and never FAILed
// in it (a TOOL row is no catch). With fewer merge runs in the log nothing expires; early rows wrote the merge flag as 1.
func expiredChecks() map[string]bool {
	b, _ := os.ReadFile(filepath.Join(stateDir(), "gate.tsv"))
	var rows [][]string
	var times []string
	for _, r := range strings.Split(string(b), "\n") {
		f := strings.Split(r, "\t")
		if len(f) < 5 {
			continue
		}
		rows = append(rows, f)
		if (f[2] == "true" || f[2] == "1") && (len(times) == 0 || times[len(times)-1] != f[0]) {
			times = append(times, f[0])
		}
	}
	if len(times) < expiryRuns {
		return nil
	}
	clean := map[string]bool{} // ran since then, and never FAILed
	for _, f := range rows {
		if v, ran := clean[f[3]]; f[0] >= times[len(times)-expiryRuns] {
			clean[f[3]] = (v || !ran) && f[4] != VFail
		}
	}
	maps.DeleteFunc(clean, func(_ string, v bool) bool { return !v })
	return clean
}

// appendGateLog adds one line per check row that ran to H7_STATE/gate.tsv: time, head, merge (true/false), check, verdict, wall_s,
// cpu_s, the same fields as the stamp's rows.
func appendGateLog(rep *Report) {
	var b strings.Builder
	now := time.Now().UTC().Format(time.RFC3339)
	for _, c := range rep.Checks {
		if c.Verdict != VSkipped {
			fmt.Fprintf(&b, "%s\t%s\t%t\t%s\t%s\t%.2f\t%.2f\n", now, short(rep.Head), rep.Merge, c.ID, c.Verdict, c.WallS, c.CPUS)
		}
	}
	appendState("gate.tsv", b.String())
}
