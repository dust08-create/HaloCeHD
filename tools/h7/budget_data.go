package main

import (
	"go/scanner"
	"go/token"
	"path"
	"regexp"
	"strings"

	"halo720/tools/ratchet"
)

// What the tool rows count (#915, D-proc-265, D-proc-266): code is measured in tokens, not lines, so packing lines pays
// nothing (Go: go/scanner tokens, comments and the semicolons it inserts at line ends left out, a string literal one more per
// 80 bytes so code moved into a string is not free; every other file: words and punctuation marks after its comments), and
// every non-test, non-data file under tools/ counts, Java and scripts included; one directly under tools/ only in tools/code.
// Data is counted in lines on its own row: tools/*/data/** and the baseline and allow files under tests/.

var (
	tokRe     = regexp.MustCompile(`\w+|[^\w\s]`)
	slashRe   = regexp.MustCompile(`(?s)/\*.*?\*/|//[^\n]*`)
	hashRe    = regexp.MustCompile(`(?m)#.*$`)
	testsData = regexp.MustCompile(`^tests/[^/]+_(baseline|allow)\.txt$`)
)

// isToolData: a file of a tool's data folder (a .go file there is code; targets.tsv is exempt), or a baseline or allow file of tests/.
func isToolData(p string) bool {
	if p == targetsFile {
		return false
	}
	d := strings.Split(p, "/")
	return len(d) > 3 && d[0] == "tools" && d[2] == "data" && path.Ext(p) != ".go" || testsData.MatchString(p)
}

// toolFile: a file under tools/ that is neither data, nor targets.tsv, nor test data, nor documentation.
func toolFile(p string) bool {
	return strings.HasPrefix(p, "tools/") && p != targetsFile && !isToolData(p) && !hasComponent(p, "testdata") && !strings.HasSuffix(p, ".md")
}

// isToolCode is a tool file that is not a Go test; isGoTest is a Go test of a tool.
func isToolCode(p string) bool { return toolFile(p) && !strings.HasSuffix(p, "_test.go") }
func isGoTest(p string) bool   { return toolFile(p) && strings.HasSuffix(p, "_test.go") }

// toolTokens is the size of a tool file: its tokens.
func toolTokens(p, s string) (n int64) {
	if path.Ext(p) == ".go" {
		var sc scanner.Scanner
		fs := token.NewFileSet()
		sc.Init(fs.AddFile(p, -1, len(s)), []byte(s), func(token.Position, string) {}, 0)
		for _, t, lit := sc.Scan(); t != token.EOF; _, t, lit = sc.Scan() {
			if t != token.SEMICOLON || lit != "\n" {
				n++
			}
			if t == token.STRING {
				n += int64(len(lit) / 80)
			}
		}
		return n
	}
	if path.Ext(p) == ".java" {
		s = slashRe.ReplaceAllString(s, "")
	} else {
		s = hashRe.ReplaceAllString(s, "")
	}
	return int64(len(tokRe.FindAllStringIndex(s, -1)))
}

// dataVals are the non-comment lines of the data files: the total, and per file under tools/data/ (the names of a FAIL).
func dataVals(files map[string]string) map[string]int64 {
	v := map[string]int64{}
	for p, s := range files {
		if isToolData(p) {
			n := ratchet.CodeLines("x.tsv", s) // # comments for every data file
			v["tools/data"] += n
			v["tools/data/"+strings.TrimPrefix(p, "tools/")] += n
		}
	}
	return v
}
