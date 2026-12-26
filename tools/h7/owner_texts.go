package main

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

// Owner grants and valves outside the repository (#931): the local files H7_STATE/granted.tsv and
// H7_STATE/owner.tsv are kept for unit tests and offline use, and the ticket's GitHub issue comments
// add the same rows when they are authored by the repo owner. A grant comment line is
// "Grant #N: KEY +AMOUNT" (converted to a granted.tsv row for ticket N); a valve comment line is
// "valve KEY TOKEN". Comments by anyone else, and grants for another ticket, are ignored.
// Fetching is best-effort: no remote, no gh, or any error means only the local files count.

const (
	repoOwner = "dust08-create"
	repoSlug  = "dust08-create/HaloCeHD"
)

var (
	reGrantLine   = regexp.MustCompile(`(?m)^[ \t]*(?:Grant|Trade) #(\d+): ([^\s*]+) \+(\d+)[ \t]*$`)
	reApproveLine = regexp.MustCompile(`(?mi)^[ \t]*(valve \S+ [0-9a-f]{8}|backoff \S+|tradeoff \S+(?: \+\d+)?|hw-waive(?:\s+\S+)?|branch-waive \S+|motion-waive(?:\s+\S+)?|lever-waive \S+|tool-waive(?:\s+\S+)?|no-ram-bank|mem-contract-ok \S+)[ \t]*$`)
)

type ghComment struct {
	Login     string
	Body      string
	CreatedAt time.Time
}

// ghOwnerComments is the seam tests replace; the real one reads the ticket's issue comments via gh.
var ghOwnerComments = func(ctx context.Context, root, ticket string) ([]ghComment, error) {
	if ticket == "" || originRepo(root) != repoSlug {
		return nil, nil
	}
	so, _, err := runCmd(ctx, root, nil, "gh", "issue", "view", ticket, "-R", repoSlug, "--json", "comments")
	if err != nil {
		return nil, err
	}
	var v struct {
		Comments []struct {
			Author struct {
				Login string `json:"login"`
			} `json:"author"`
			Body      string    `json:"body"`
			CreatedAt time.Time `json:"createdAt"`
		} `json:"comments"`
	}
	if err := json.Unmarshal(so, &v); err != nil {
		return nil, err
	}
	out := make([]ghComment, 0, len(v.Comments))
	for _, c := range v.Comments {
		out = append(out, ghComment{Login: c.Author.Login, Body: c.Body, CreatedAt: c.CreatedAt})
	}
	return out, nil
}

// parseOwnerComments converts owner-authored comments for ticket into granted.tsv rows and valve lines.
func parseOwnerComments(cs []ghComment, ticket string) (grants, approvals []byte) {
	var g, a strings.Builder
	for _, c := range cs {
		if !strings.EqualFold(c.Login, repoOwner) {
			continue
		}
		when := c.CreatedAt.UTC().Format("2006-01-02T15:04")
		body := normNL(c.Body)
		for _, m := range reGrantLine.FindAllStringSubmatch(body, -1) {
			if m[1] == ticket {
				xfp(&g, "%s\t%s\t%s\t%s\n", when, m[1], m[2], m[3])
			}
		}
		for _, m := range reApproveLine.FindAllStringSubmatch(body, -1) {
			a.WriteString(m[1] + "\n")
		}
	}
	return []byte(g.String()), []byte(a.String())
}

// ownerTexts is the grants and approvals the budget and cover checks judge with: local files plus GitHub.
func ownerTexts(ctx context.Context, e *Env, ticket string) (grants, approvals []byte) {
	grants, _ = os.ReadFile(filepath.Join(stateDir(), "granted.tsv"))
	approvals, _ = os.ReadFile(filepath.Join(stateDir(), "owner.tsv"))
	if cs, err := ghOwnerComments(ctx, e.Root, ticket); err == nil {
		g, a := parseOwnerComments(cs, ticket)
		if len(g) > 0 && len(grants) > 0 && grants[len(grants)-1] != '\n' {
			grants = append(grants, '\n')
		}
		if len(a) > 0 && len(approvals) > 0 && approvals[len(approvals)-1] != '\n' {
			approvals = append(approvals, '\n')
		}
		grants = append(grants, g...)
		approvals = append(approvals, a...)
	}
	return grants, approvals
}

// branchWaivesFrom extracts the normalized (slash, trimmed) targets of owner `branch-waive <file:line>` lines
// (#1222); the target `*` waives every block.
func branchWaivesFrom(approvals []string) map[string]bool {
	out := map[string]bool{}
	for _, a := range approvals {
		for l := range strings.SplitSeq(normNL(a), "\n") {
			f := strings.Fields(l)
			if len(f) == 2 && strings.EqualFold(f[0], "branch-waive") {
				out[normBlock(f[1])] = true
			}
		}
	}
	return out
}

// normBlock normalizes a coverage block key ("path:line") to slashes without a leading "./".
func normBlock(s string) string {
	return strings.TrimPrefix(strings.ReplaceAll(strings.TrimSpace(s), "\\", "/"), "./")
}

// motionWaivedFrom reports whether an owner `motion-waive` line is present (#1237).
func motionWaivedFrom(approvals []string) bool {
	for _, a := range approvals {
		for l := range strings.SplitSeq(normNL(a), "\n") {
			if f := strings.Fields(l); len(f) > 0 && strings.EqualFold(f[0], "motion-waive") {
				return true
			}
		}
	}
	return false
}

// leverWaivesFrom extracts uppercased lever names (or "*") from owner `lever-waive <LEVER>` lines (#1375).
func leverWaivesFrom(approvals []string) map[string]bool {
	out := map[string]bool{}
	for _, a := range approvals {
		for l := range strings.SplitSeq(normNL(a), "\n") {
			f := strings.Fields(l)
			if len(f) == 2 && strings.EqualFold(f[0], "lever-waive") {
				out[strings.ToUpper(strings.TrimSpace(f[1]))] = true
			}
		}
	}
	return out
}
