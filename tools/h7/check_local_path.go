package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"fmt"
	"regexp"
	"strings"
	"time"
)

// local_path (#9): the repo is public, so a changed text file must not hold a local user folder (C:\Users\NAME,
// C:/Users/NAME, /c/Users/NAME, /mnt/c/Users/NAME, /home/NAME, /Users/NAME) or the owner's user name. A folder is
// fine when NAME is a placeholder (USER, me, public, ...). The user name itself is held as a SHA-256 in
// data/user_names.deny, like the email allowlist, and compared with every word. History is not rewritten.

//go:embed data/user_names.deny
var userNameDeny string

var localPathRe = regexp.MustCompile(`(?i)(?:\b[a-z]:[\\/]+(?:users)|/[a-z]/users|/mnt/[a-z]/users|(?:^|[\s"'=(])/(?:users|home))[\\/]+([^\\/\s"'<>|:*?$%{}()\[\],;]+)`)

var placeholderUsers = map[string]bool{"user": true, "users": true, "me": true, "you": true, "name": true, "username": true,
	"public": true, "default": true, "all": true, "x": true, "foo": true, "agent": true, "runner": true, "claude": true, "owner": true, "$user": true}

var wordRe = regexp.MustCompile(`[A-Za-z0-9_]+`)

func init() {
	registerCheck(&Check{
		ID:        "local_path",
		Short:     "no local user folder or owner user name in a changed text file",
		Rule:      "#9",
		Always:    true,
		AlwaysWhy: "judges the content of every changed file, whatever its name",
		Budget:    5 * time.Second,
		Run:       checkLocalPath,
	})
}

func nameDigest(w string) string {
	h := sha256.Sum256([]byte(strings.ToLower(w)))
	return hex.EncodeToString(h[:])
}

// localPathHits returns, per offending line, a description that never repeats the user name.
func localPathHits(body []byte, denyText string) (lines []int, kinds []string) {
	if bytes.IndexByte(body[:min(len(body), 8000)], 0) >= 0 {
		return nil, nil // binary
	}
	deny := parseAllow(denyText)
	for i, l := range strings.Split(string(body), "\n") {
		hit := ""
		for _, m := range localPathRe.FindAllStringSubmatch(l, -1) {
			if !placeholderUsers[strings.ToLower(m[1])] {
				hit = "a local user folder"
			}
		}
		if hit == "" && len(deny) > 0 {
			for _, w := range wordRe.FindAllString(l, -1) {
				if deny[nameDigest(w)] {
					hit = "the owner's user name"
					break
				}
			}
		}
		if hit != "" {
			lines, kinds = append(lines, i+1), append(kinds, hit)
		}
	}
	return
}

func checkLocalPath(ctx context.Context, e *Env) ([]Finding, error) {
	var paths []string
	if e.Mode == ModeGate { // the merge verdict sweeps the whole committed tree, not only the diff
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
	bodies, err := e.ReadMany(ctx, paths)
	if err != nil {
		return nil, err
	}
	var out []Finding
	for i, body := range bodies {
		lines, kinds := localPathHits(body, userNameDeny)
		if len(lines) > 0 {
			out = append(out, Finding{
				File: paths[i], Line: lines[0], Rule: "local_path",
				Msg: fmt.Sprintf("%d line(s) hold a local user path or the owner's user name; first: %s", len(lines), kinds[0]),
				Fix: "replace it with a placeholder such as C:/Users/USER/... (the repo is public), then rerun h7 check local_path",
			})
		}
	}
	return out, nil
}
