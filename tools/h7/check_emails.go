package main

import (
	"context"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"fmt"
	"strings"
	"time"
)

// emails (D-proc-103, #245): every commit in base..HEAD has an author and a committer email on the allowlist
// data/commit_emails.allow. The file holds SHA-256 hashes of the lower-cased addresses, not the addresses: the
// repo is public and must not carry the owner's personal email. Co-Authored-By trailers are not read, only the
// two identity fields git records. No baseline: nothing is grandfathered.

//go:embed data/commit_emails.allow
var emailAllow string

func init() {
	registerCheck(&Check{
		ID:        "emails",
		Short:     "every commit's author and committer email is on the allowlist",
		Rule:      "D-proc-103",
		Always:    true,
		AlwaysWhy: "judges the commits of the range, not files",
		Budget:    5 * time.Second,
		Run:       checkEmails,
	})
}

func emailDigest(email string) string {
	h := sha256.Sum256([]byte(strings.ToLower(email)))
	return hex.EncodeToString(h[:])
}

// parseAllow reads the allowlist: the first word of each line, `#` starts a comment, blank lines ignored.
func parseAllow(text string) map[string]bool {
	out := map[string]bool{}
	for _, l := range strings.Split(text, "\n") {
		l, _, _ = strings.Cut(l, "#")
		if f := strings.Fields(l); len(f) > 0 {
			out[strings.ToLower(f[0])] = true
		}
	}
	return out
}

// judgeEmails turns `git log --format=%H%x09%ae%x09%ce` output into findings.
// A non-empty line that does not have 3 tab-separated fields is an error (TOOL): the check cannot judge it.
func judgeEmails(log, allowText string) ([]Finding, error) {
	allow := parseAllow(allowText)
	var out []Finding
	for _, line := range strings.Split(log, "\n") {
		line = strings.TrimRight(line, "\r")
		if line == "" {
			continue
		}
		f := strings.Split(line, "\t")
		if len(f) != 3 {
			return nil, fmt.Errorf("unreadable git log line %q (want sha, author email, committer email)", line)
		}
		for i, role := range []string{"author", "committer"} {
			if !allow[emailDigest(f[i+1])] {
				out = append(out, Finding{
					Rule: "emails",
					Msg:  fmt.Sprintf("commit %s %s email %q is not on the D-proc-103 allowlist", short(f[0]), role, f[i+1]),
					Fix:  "git config user.email agent@halo720.local, then git rebase BASE --exec \"git commit --amend --no-edit --reset-author\" (or add its hash to tools/h7/data/commit_emails.allow with the owner's OK)",
				})
			}
		}
	}
	return out, nil
}

func checkEmails(ctx context.Context, e *Env) ([]Finding, error) {
	if len(parseAllow(emailAllow)) == 0 {
		return []Finding{{Rule: "emails", File: "tools/h7/data/commit_emails.allow", Msg: "the allowlist is empty", Fix: "restore tools/h7/data/commit_emails.allow from main"}}, nil
	}
	out, err := e.Git(ctx, "log", "--format=%H%x09%ae%x09%ce", e.MergeBase+"..HEAD", "--")
	if err != nil {
		return nil, err
	}
	return judgeEmails(string(out), emailAllow)
}
