package main

import (
	"context"
	"fmt"
	"path"
	"time"
)

// control_char (fragcheck rule, #209): a changed text file holds an ASCII control byte other than tab, LF and
// CR. Such bytes arrive when a shell mangles an escape (\t, \0) while writing a source file. One finding per
// file, naming the first byte. Unchanged files are not read; a deleted file has no head version.

var textSuffixes = []string{".md", ".tsv", ".toml", ".json", ".txt", ".c", ".h", ".asm", ".inc", ".py", ".rs", ".sh", ".ld", ".yml", ".go"}

func init() {
	inputs := make([]string, len(textSuffixes))
	for i, s := range textSuffixes {
		inputs[i] = "**/*" + s
	}
	registerCheck(&Check{
		ID:     "control_char",
		Short:  "no control byte (other than tab, LF, CR) in a changed text file",
		Rule:   "#209 fragcheck control_char",
		Inputs: inputs,
		Budget: 5 * time.Second,
		Run:    checkControlChar,
	})
}

func isTextFile(p string) bool {
	ext := path.Ext(p)
	for _, s := range textSuffixes {
		if ext == s {
			return true
		}
	}
	return false
}

// controlChars returns the 1-based line and byte column of each control byte other than tab, LF and CR.
func controlChars(text []byte) (line, col []int, val []byte) {
	l, c := 1, 0
	for _, b := range text {
		c++
		if b == '\n' {
			l++
			c = 0
		} else if b < 0x20 && b != '\t' && b != '\r' {
			line, col, val = append(line, l), append(col, c), append(val, b)
		}
	}
	return
}

func checkControlChar(ctx context.Context, e *Env) ([]Finding, error) {
	var out []Finding
	for _, ch := range e.Changes {
		if ch.Status == 'D' || !isTextFile(ch.Path) {
			continue
		}
		body, err := e.Read(ctx, ch.Path)
		if err != nil {
			if ctx.Err() != nil {
				return nil, ctx.Err()
			}
			return nil, fmt.Errorf("read %s: %v", ch.Path, err)
		}
		line, col, val := controlChars(body)
		if len(val) > 0 {
			out = append(out, Finding{
				File: ch.Path, Line: line[0], Rule: "control_char",
				Msg: fmt.Sprintf("%d control byte(s) other than tab, LF, CR; first 0x%02x at column %d", len(val), val[0], col[0]),
				Fix: "rewrite the line with the Edit or Write tool (a shell escape such as \\t or \\0 was mangled), then rerun h7 check control_char",
			})
		}
	}
	return out, nil
}
