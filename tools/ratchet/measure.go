package ratchet

import (
	"regexp"
	"strings"
)

// style is the comment style of a file name: "/" for // and /* */, "#", ";", or "" for none.
func style(name string) string {
	ext := name[strings.LastIndex(name, ".")+1:]
	switch ext {
	case "go", "c", "h":
		return "/"
	case "sh", "py", "tsv", "toml", "txt":
		return "#"
	case "asm", "inc":
		return ";"
	}
	return ""
}

// CodeLines counts the lines of text that are not blank and not only a comment.
func CodeLines(name, text string) int64 {
	st := style(name)
	var n int64
	block, raw := false, false
	for _, l := range strings.Split(text, "\n") {
		code := false
		for i := 0; i < len(l); i++ {
			c := l[i]
			switch {
			case raw:
				code = true
				if j := strings.IndexByte(l[i:], '`'); j < 0 {
					i = len(l)
				} else {
					i += j
					raw = false
				}
			case block:
				if j := strings.Index(l[i:], "*/"); j < 0 {
					i = len(l)
				} else {
					i += j + 1
					block = false
				}
			case c == ' ' || c == '\t' || c == '\r':
			case st == "/" && strings.HasPrefix(l[i:], "//"), st != "/" && st != "" && string(c) == st:
				i = len(l)
			case st == "/" && strings.HasPrefix(l[i:], "/*"):
				block = true
				i++
			case st == "/" && c == '`':
				code, raw = true, true
			case st == "/" && (c == '"' || c == '\''):
				code = true
				for i++; i < len(l) && l[i] != c; i++ {
					if l[i] == '\\' {
						i++
					}
				}
			default:
				code = true
			}
		}
		if code {
			n++
		}
	}
	return n
}

// AddedCodeLines counts code lines among lines taken out of a diff, where block comments cannot be tracked.
func AddedCodeLines(name, addedLines string) int64 {
	st := style(name)
	var n int64
	for _, l := range strings.Split(addedLines, "\n") {
		t := strings.TrimSpace(l)
		if t == "" || st == "/" && (strings.HasPrefix(t, "//") || strings.HasPrefix(t, "/*") || t[0] == '*') ||
			st != "/" && st != "" && t[:1] == st {
			continue
		}
		n++
	}
	return n
}

// Matches counts the case-insensitive matches of the patterns in text.
func Matches(text string, patterns []string) (int64, error) {
	var n int64
	for _, p := range patterns {
		re, err := regexp.Compile("(?i)" + p)
		if err != nil {
			return 0, err
		}
		n += int64(len(re.FindAllStringIndex(text, -1)))
	}
	return n, nil
}
