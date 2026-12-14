package main

import (
	"fmt"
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
