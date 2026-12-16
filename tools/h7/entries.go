package main

import (
	"fmt"
	"strings"
)

// parseEntries reads entries.toml: `module = ["symbol", ...]`, a list may span lines, `#` starts a comment.
func parseEntries(text string) (map[string][]string, error) {
	out := map[string][]string{}
	var key string
	var buf strings.Builder
	depth := 0
	flush := func(line int) error {
		body := buf.String()
		i := strings.IndexByte(body, '[')
		j := strings.LastIndexByte(body, ']')
		if i < 0 || j < i {
			return fmt.Errorf("%s:%d: expected `module = [\"symbol\", ...]`", mapEntriesTOML, line)
		}
		var syms []string
		rest := body[i+1 : j]
		for {
			a := strings.IndexByte(rest, '"')
			if a < 0 {
				break
			}
			b := strings.IndexByte(rest[a+1:], '"')
			if b < 0 {
				return fmt.Errorf("%s:%d: unterminated string", mapEntriesTOML, line)
			}
			syms = append(syms, rest[a+1:a+1+b])
			rest = rest[a+b+2:]
		}
		if _, dup := out[key]; dup {
			return fmt.Errorf("%s:%d: module %s is listed twice", mapEntriesTOML, line, key)
		}
		out[key] = syms
		return nil
	}
	for n, raw := range strings.Split(text, "\n") {
		line := raw
		inStr := false
		for k := 0; k < len(line); k++ {
			if line[k] == '"' {
				inStr = !inStr
			} else if line[k] == '#' && !inStr {
				line = line[:k]
				break
			}
		}
		if depth == 0 {
			l := strings.TrimSpace(line)
			if l == "" {
				continue
			}
			k, v, ok := strings.Cut(l, "=")
			k, v = strings.TrimSpace(k), strings.TrimSpace(v)
			if !ok || k == "" || !strings.HasPrefix(v, "[") {
				return nil, fmt.Errorf("%s:%d: expected `module = [\"symbol\", ...]`", mapEntriesTOML, n+1)
			}
			key = k
			buf.Reset()
			line = v
		}
		buf.WriteString(line + "\n")
		inStr = false
		for k := 0; k < len(line); k++ {
			switch c := line[k]; {
			case c == '"':
				inStr = !inStr
			case inStr:
			case c == '[':
				depth++
			case c == ']':
				depth--
			}
		}
		if depth == 0 {
			if err := flush(n + 1); err != nil {
				return nil, err
			}
		}
	}
	if depth != 0 {
		return nil, fmt.Errorf("%s: unbalanced [ ] (a list is not closed)", mapEntriesTOML)
	}
	return out, nil
}
