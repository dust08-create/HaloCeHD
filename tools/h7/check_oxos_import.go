package main

import (
	"bytes"
	"context"
	_ "embed"
	"fmt"
	"path"
	"regexp"
	"strings"
	"time"
)

// oxos-import (#820, #807, D-arch-297): the OXOS fork source lives under oxos/ in this public repo (#152: no
// secrets, no game, kernel or BIOS bytes). This check refuses what the #807 audit kept out: key patterns (a hex
// run of 32+ digits, 16+ consecutive 0x bytes, 16+ spaced hex bytes, a base64-like run of 40+ with digits), kernel
// or BIOS sized binary blobs, and the excluded paths. File-name rules hold for the whole repository (a ROM, a
// kernel image, an EEPROM or key dump); content rules hold for text under oxos/ and for commit messages. Findings
// name file and line, never the matched text. data/oxos_import.allow lists files known to hold public table data
// (a path or a path/ prefix, then the rules it may break: hex, bytes, base64, blob).

//go:embed data/oxos_import.allow
var oxosImportAllow string

const oxosRoot = "oxos/"

// oxosBlobMax is the size from which a binary file under oxos/ counts as a kernel or BIOS sized blob.
const oxosBlobMax = 64 * 1024

var (
	oxosHexRun   = regexp.MustCompile(`[0-9A-Fa-f]{32,}`)
	oxosByteList = regexp.MustCompile(`(?:0[xX][0-9A-Fa-f]{2}\s*,\s*){15}0[xX][0-9A-Fa-f]{2}`)
	oxosSpaced   = regexp.MustCompile(`(?:\b[0-9A-Fa-f]{2}\b[ \t]){15}\b[0-9A-Fa-f]{2}\b`)
	oxosB64      = regexp.MustCompile(`[A-Za-z0-9+/]{40,}={0,2}`)
	oxosDigit    = regexp.MustCompile(`[0-9]`)
	oxosUpper    = regexp.MustCompile(`[A-Z]`)
	oxosLower    = regexp.MustCompile(`[a-z]`)
)

// oxosBannedExt are file types that are never source under oxos/: ROMs, images, binaries, media.
var oxosBannedExt = map[string]bool{".bin": true, ".rom": true, ".xbe": true, ".img": true, ".iso": true, ".qcow2": true,
	".cab": true, ".dll": true, ".elf": true, ".o": true, ".mpg": true, ".png": true, ".jpg": true, ".jpeg": true, ".gif": true}

// oxosBannedPrefix are the paths the #807 audit excluded (relative to oxos/); a trailing / is a folder.
var oxosBannedPrefix = []string{"spec/stock/01_boot.md", "tools/mkbios.py", "third_party/xbox_trainers/", "third_party/cromwell/",
	"tools/mcpx_dump/", "build/", "xbox_files/", "xiso/", "xemu_state/"}

func init() {
	registerCheck(&Check{
		ID:        "oxos-import",
		Short:     "no key pattern, kernel or BIOS sized blob or audit-excluded path in the OXOS fork import (oxos/)",
		Rule:      "D-arch-297, #807",
		Always:    true,
		AlwaysWhy: "judges names and content of changed files and the commit messages of the range, whatever their paths",
		Budget:    20 * time.Second,
		Run:       checkOxosImport,
	})
}

// oxosAllowRules parses the allow file: "<path or prefix/> rule rule ..." per line, `#` starts a comment.
func oxosAllowRules(text string) map[string]map[string]bool {
	out := map[string]map[string]bool{}
	for _, l := range strings.Split(text, "\n") {
		l, _, _ = strings.Cut(l, "#")
		f := strings.Fields(l)
		if len(f) == 0 {
			continue
		}
		m := out[f[0]]
		if m == nil {
			m = map[string]bool{}
			out[f[0]] = m
		}
		for _, r := range f[1:] {
			m[r] = true
		}
	}
	return out
}

func oxosAllowed(allow map[string]map[string]bool, p, rule string) bool {
	for pre, rules := range allow {
		if (p == pre || strings.HasSuffix(pre, "/") && strings.HasPrefix(p, pre)) && rules[rule] {
			return true
		}
	}
	return false
}

// oxosNameProblem judges a repository path (no content). It returns a reason or "".
func oxosNameProblem(p string) string {
	lp := strings.ToLower(p)
	base := path.Base(lp)
	ext := path.Ext(base)
	switch {
	case base == "xboxkrnl.exe":
		return "a kernel image name"
	case strings.HasPrefix(base, "mcpx") && oxosBannedExt[ext]:
		return "an MCPX ROM or dump name"
	case strings.Contains(base, "key") && oxosBannedExt[ext], base == "eeprom.bin", base == "eeprom":
		return "a key or EEPROM dump name"
	case ext == ".rom":
		return "a ROM file type"
	}
	if strings.HasPrefix(p, oxosRoot) {
		rel := p[len(oxosRoot):]
		for _, pre := range oxosBannedPrefix {
			if rel == pre || strings.HasSuffix(pre, "/") && strings.HasPrefix(rel, pre) {
				return "a path the #807 audit excluded"
			}
		}
		switch {
		case ext == ".py":
			return "Python (D-proc-142: PC-side programs are Go; the kernel is built by tools/oxosbuild)"
		case oxosBannedExt[ext]:
			return "a binary or media file type (" + ext + ")"
		case strings.Contains(base, "keys"):
			return "a *keys* file name"
		case strings.HasPrefix(base, "mcpx") && ext != ".md":
			return "an mcpx* file name"
		}
	}
	return ""
}

func oxosIsBinary(body []byte) bool {
	return bytes.IndexByte(body[:min(len(body), 8000)], 0) >= 0
}

// oxosContentHits returns the rule and line of each offending line of a text body. Never the matched text.
func oxosContentHits(body []byte, skip map[string]bool) (rules []string, lines []int) {
	for i, l := range strings.Split(string(body), "\n") {
		hit := ""
		switch {
		case !skip["hex"] && oxosHexRun.MatchString(l):
			hit = "hex"
		case !skip["bytes"] && (oxosByteList.MatchString(l) || oxosSpaced.MatchString(l)):
			hit = "bytes"
		case !skip["base64"]:
			for _, m := range oxosB64.FindAllString(l, -1) {
				// base64 shape: all three letter/digit classes and a +, / or = (a plain identifier has none)
				if oxosDigit.MatchString(m) && oxosUpper.MatchString(m) && oxosLower.MatchString(m) && !strings.Contains(m, "//") &&
					strings.ContainsAny(m, "+/=") {
					hit = "base64"
					break
				}
			}
		}
		if hit != "" {
			rules, lines = append(rules, hit), append(lines, i+1)
		}
	}
	return
}

var oxosRuleText = map[string]string{
	"hex":    "a hex run of 32 or more digits (a key or hash shape)",
	"bytes":  "a list of 16 or more hex bytes (a key or table shape)",
	"base64": "a base64-like run of 40 or more characters with digits",
	"blob":   "a binary file of 64 KiB or more (kernel or BIOS sized)",
}

// judgeOxosImport judges paths and (for paths under oxos/) their contents; bodies[i] is nil when not read.
func judgeOxosImport(paths []string, bodies [][]byte, allowText string) []Finding {
	allow := oxosAllowRules(allowText)
	var out []Finding
	for i, p := range paths {
		if why := oxosNameProblem(p); why != "" {
			out = append(out, Finding{File: p, Rule: "oxos-import", Msg: "the path is " + why,
				Fix: "remove the file from every commit of the branch; the audit list is on #807"})
			continue
		}
		if !strings.HasPrefix(p, oxosRoot) || i >= len(bodies) || bodies[i] == nil {
			continue
		}
		body := bodies[i]
		if oxosIsBinary(body) {
			if len(body) >= oxosBlobMax && !oxosAllowed(allow, p, "blob") {
				out = append(out, Finding{File: p, Rule: "oxos-import", Msg: "the file is " + oxosRuleText["blob"],
					Fix: "do not import it; or list the path with the rule blob in data/oxos_import.allow with the owner's OK"})
			}
			continue
		}
		skip := map[string]bool{}
		for _, r := range []string{"hex", "bytes", "base64"} {
			skip[r] = oxosAllowed(allow, p, r)
		}
		rules, lines := oxosContentHits(body, skip)
		if len(rules) > 0 {
			out = append(out, Finding{File: p, Line: lines[0], Rule: "oxos-import",
				Msg: fmt.Sprintf("%d line(s) hold a key-like pattern; first: %s", len(rules), oxosRuleText[rules[0]]),
				Fix: "remove the value (a build reads it from outside the repo); if it is public table data, list the path with that rule in data/oxos_import.allow"})
		}
	}
	return out
}

// judgeOxosMessages scans commit messages (records "\x01sha\x02message") for key-like runs.
func judgeOxosMessages(log string) []Finding {
	var out []Finding
	for _, rec := range strings.Split(log, "\x01") {
		sha, msg, _ := strings.Cut(rec, "\x02")
		sha = strings.TrimSpace(sha)
		if sha == "" {
			continue
		}
		if rules, _ := oxosContentHits([]byte(msg), nil); len(rules) > 0 {
			out = append(out, Finding{Rule: "oxos-import", Msg: fmt.Sprintf("commit %s message holds a key-like pattern (%s)", short(sha), rules[0]),
				Fix: "reword the message without the value"})
		}
	}
	return out
}

func checkOxosImport(ctx context.Context, e *Env) ([]Finding, error) {
	var paths []string
	if e.Mode == ModeGate { // the merge verdict sweeps the whole committed tree
		ls, err := e.Git(ctx, "ls-tree", "-r", "-z", "--name-only", "HEAD")
		if err != nil {
			return nil, err
		}
		for _, p := range strings.Split(string(ls), "\x00") {
			if p != "" {
				paths = append(paths, p)
			}
		}
	} else {
		for _, ch := range e.Changes {
			if ch.Status != 'D' {
				paths = append(paths, ch.Path)
			}
		}
	}
	var rd []string // content is read only for files under oxos/ that the name rules let through
	for _, p := range paths {
		if strings.HasPrefix(p, oxosRoot) && oxosNameProblem(p) == "" {
			rd = append(rd, p)
		}
	}
	bodies, err := e.ReadMany(ctx, rd)
	if err != nil {
		return nil, err
	}
	byPath := make(map[string][]byte, len(rd))
	for i, p := range rd {
		byPath[p] = bodies[i]
	}
	all := make([][]byte, len(paths))
	for i, p := range paths {
		all[i] = byPath[p]
	}
	out := judgeOxosImport(paths, all, oxosImportAllow)
	log, err := e.Git(ctx, "log", "--format=%x01%H%x02%B", e.MergeBase+"..HEAD", "--")
	if err != nil {
		return nil, err
	}
	out = append(out, judgeOxosMessages(string(log))...)
	e.Note("oxos-import", "judged %d paths, read %d under oxos/", len(paths), len(rd))
	return out, nil
}
