package main

import (
	"cmp"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"strings"
)

// decision: replaces tools/decision.py (#761, from #498). Prints the issue and comment lines that state one owner
// decision, for reviewers. Exact ID match: D-arch-16 never matches D-arch-160 or D-arch-16-b.

const decisionLimit = 2000

// originRepo is OWNER/NAME of the origin remote of the checkout in dir (the one place the tools learn the repository's
// name, for gh -R), "" when the folder has no such remote.
func originRepo(dir string) string {
	out, err := exec.Command("git", "-C", dir, "remote", "get-url", "origin").Output()
	u := strings.TrimSuffix(strings.TrimSpace(string(out)), ".git")
	if i := strings.LastIndexAny(u, ":/"); err == nil && i > 0 {
		return u[strings.LastIndexAny(u[:i], ":/")+1:]
	}
	return ""
}

var decisionIDRe = regexp.MustCompile(`^D-[A-Za-z0-9]+(-[A-Za-z0-9]+)*$`)

type ghIssue struct {
	Number   int    `json:"number"`
	Title    string `json:"title"`
	URL      string `json:"url"`
	Body     string `json:"body"`
	Comments []struct {
		Body string `json:"body"`
		URL  string `json:"url"`
	} `json:"comments"`
}

func decisionPattern(id string) *regexp.Regexp {
	// Go has no lookaround: match the ID with its neighbours and test them by hand in findDecision.
	return regexp.MustCompile(regexp.QuoteMeta(id))
}

// findDecision returns "#N title (body|comment url): line" for every line that names id exactly.
func findDecision(issues []ghIssue, id string) []string {
	pat := decisionPattern(id)
	isWord := func(b byte) bool {
		return b >= '0' && b <= '9' || b >= 'a' && b <= 'z' || b >= 'A' && b <= 'Z'
	}
	exact := func(line string) bool {
		for _, m := range pat.FindAllStringIndex(line, -1) {
			if m[0] > 0 && (isWord(line[m[0]-1]) || line[m[0]-1] == '-') {
				continue
			}
			if m[1] < len(line) {
				n := line[m[1]]
				if isWord(n) || n == '-' && m[1]+1 < len(line) && isWord(line[m[1]+1]) {
					continue
				}
			}
			return true
		}
		return false
	}
	var out []string
	for _, it := range issues {
		type part struct{ kind, url, text string }
		parts := []part{{"body", it.URL, it.Body}}
		for _, c := range it.Comments {
			parts = append(parts, part{"comment", c.URL, c.Body})
		}
		for _, p := range parts {
			for _, line := range strings.Split(p.text, "\n") {
				if exact(line) {
					out = append(out, fmt.Sprintf("#%d %s (%s %s): %s", it.Number, it.Title, p.kind, p.url, strings.TrimSpace(line)))
				}
			}
		}
	}
	return out
}

func init() {
	register(&Cmd{
		Name:  "decision",
		Short: "print the issue lines that state one owner decision (D-xxx-N)",
		Usage: "h7 decision D-arch-160 [--repo OWNER/NAME] [--json FILE]",
		Help: `
Exact ID match (D-arch-16 never matches D-arch-160 or D-arch-16-b) over the body and every comment of every issue,
open and closed, read with gh issue list --json (or from a saved gh JSON file with --json: no network). One line per
match: #N title (body|comment url): the line. Exit 0 with matches, 1 with none, 2 refused.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			repo := fs.String("repo", "", "the GitHub repository (default: the origin remote)")
			file := fs.String("json", "", "read the issues from this gh JSON file instead of gh")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 1 || !decisionIDRe.MatchString(pos[0]) {
					fmt.Fprintln(c.Err, "h7 decision: give exactly one decision ID such as D-arch-160")
					return ExitRefused
				}
				var raw []byte
				var err error
				if *file != "" {
					raw, err = os.ReadFile(*file)
				} else {
					raw, err = exec.Command("gh", "issue", "list", "-R", cmp.Or(*repo, originRepo(".")), "--state", "all", "--limit", fmt.Sprint(decisionLimit),
						"--json", "number,title,url,body,comments").Output()
				}
				if err != nil {
					fmt.Fprintf(c.Err, "h7 decision: cannot read the issues (%v); install the GitHub CLI or pass --json FILE\n", err)
					return ExitRefused
				}
				var issues []ghIssue
				if err := json.Unmarshal(raw, &issues); err != nil {
					fmt.Fprintf(c.Err, "h7 decision: bad JSON: %v\n", err)
					return ExitRefused
				}
				if *file == "" && len(issues) >= decisionLimit {
					fmt.Fprintf(c.Err, "h7 decision: gh returned %d issues, the limit: older ones may be missing\n", len(issues))
				}
				lines := findDecision(issues, pos[0])
				if len(lines) == 0 {
					fmt.Fprintf(c.Out, "h7 decision: no issue or comment states %s\n", pos[0])
					return ExitFail
				}
				fmt.Fprintln(c.Out, strings.Join(lines, "\n"))
				return ExitPass
			}
		},
	})
}
