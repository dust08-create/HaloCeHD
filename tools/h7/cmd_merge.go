package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

func init() {
	register(&Cmd{
		Name:  "merge",
		Short: "merge a reviewed, gated ticket branch into main (replaces pm_merge.sh)",
		Usage: "h7 merge TICKET [BRANCH]",
		Help: `
The PM's merge (#875, spec #866 S3), run from anywhere under the project folder. It stops at the first failure, so a
failed merge never deletes the branch. In order:
 1. refuses without a review row for the ticket: a line of .claude/pm/models.tsv (written by pm_guard.py --outcome)
    with outcome, this ticket, role review, ok;
 2. fetches, and wt/TICKET must be at origin/BRANCH (BRANCH defaults to the branch checked out there);
 3. runs the gate on the MERGE result (the h7 gate --merge flow, with H7_TICKET set, so grants and the budget stage
    apply); the tools/ code-line rule is the budget stage's tools/code rows, not a second check here;
 4. accepts builds/gate/<head>.json only on PASS, base origin/main, merge=true, this head, origin/main as it is now and
    its merge base; opens the PR (title from the ticket, body "Closes #N") unless one is open; refuses if main moved
    after the gate; merges with --match-head-commit and fast-forwards the checkout;
 5. installs the new h7.exe and xbx.exe from main by build-then-rename in toolchain/bin (a running h7.exe may be
    locked: the old file is renamed aside to <name>.old.exe), and writes pm/code to H7_STATE/values.tsv;
 6. removes the worktree and branch, closes the ticket with a comment holding the merge line, and closes the parent
    with its last child (or says what is left).
Exit 0 merged, 2 refused (no review row, wrong head, stamp rejected), 1 gate FAIL, 4 tool.
Example: h7 merge 875          h7 merge 875 task/875-merge`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			return func(c *Ctx, pos []string) int {
				if len(pos) < 1 || len(pos) > 2 {
					fmt.Fprintln(c.Out, "h7 merge: REFUSED  usage: h7 merge TICKET [BRANCH]")
					return ExitRefused
				}
				wd, _ := os.Getwd()
				root := wd
				for ; !dirExists(filepath.Join(root, "HaloCeHD")) && filepath.Dir(root) != root; root = filepath.Dir(root) {
				}
				m := &merger{c: c, root: root, ticket: strings.TrimPrefix(pos[0], "#"), run: mergeRun, gate: realGate}
				if len(pos) == 2 {
					m.branch = pos[1]
				}
				return m.do(context.Background())
			}
		},
	})
}

const mergeRepo = "dust08-create/HaloCeHD"

// merger is one merge. run and gate are the seams the test replaces; everything else is the real flow.
type merger struct {
	c              *Ctx
	root           string // the project folder: HaloCeHD, wt/, toolchain/, .claude/
	ticket, branch string
	run            func(ctx context.Context, dir, name string, args ...string) (string, error) // trimmed stdout
	gate           func(ctx context.Context, c *Ctx, wt, ticket string) (int, error)
}

func mergeRun(ctx context.Context, dir, name string, args ...string) (string, error) {
	o, e, err := runCmd(ctx, dir, nil, name, args...)
	if err != nil {
		err = fmt.Errorf("%s %s: %v: %s", name, strings.Join(args, " "), err, strings.TrimSpace(string(e)))
	}
	return strings.TrimSpace(string(o)), err
}

// realGate is `h7 gate --merge` in wt for the ticket: the same flow, in this process (the seat is held by main).
func realGate(ctx context.Context, c *Ctx, wt, ticket string) (int, error) {
	os.Setenv("H7_TICKET", ticket)
	return runVerdict(c, ModeGate, opts{dir: wt, base: defaultBase, merge: true}, nil), nil
}

// reviewed is true when the latest review outcome row of the ticket in models.tsv is ok and is stamped at or after
// `since` (the head's commit time, "2006-01-02T15:04"): a later fail cancels an earlier ok, and a review of an older head does not count.
func reviewed(models, ticket, since string) bool {
	ok := false
	for _, l := range strings.Split(models, "\n") {
		if f := strings.Split(l, "\t"); len(f) >= 6 && f[1] == "outcome" && f[2] == ticket && f[3] == "review" {
			ok = f[5] == "ok" && f[0] >= since
		}
	}
	return ok
}

// stampWhy is "" when the stamp allows a merge of head g onto main (whose merge base with g is mb), else the reason.
func stampWhy(r *Report, g, main, mb string) string {
	if r.Verdict == VPass && r.Base == defaultBase && r.Merge && r.Head == g && r.BaseSHA == main && r.MergeBase == mb {
		return ""
	}
	return fmt.Sprintf("verdict %s base %s merge %t head %s base_sha %s merge_base %s", r.Verdict, r.Base, r.Merge, r.Head, r.BaseSHA, r.MergeBase)
}

// install builds ./name from tools/ of the checkout into toolchain/bin, by build then rename (the running file may be locked).
func (m *merger) install(ctx context.Context, name string) error {
	bin, exe := filepath.Join(m.root, "toolchain", "bin"), name+".exe"
	tools := filepath.Join(m.root, "HaloCeHD", "tools")
	prog, env := goTool(tools)
	if out, err := runGo(ctx, tools, prog, env, "build", "-o", filepath.Join(bin, name+".new.exe"), "./"+name); err != nil {
		return fmt.Errorf("go build %s: %v\n%s", name, err, out)
	}
	old := filepath.Join(bin, name+".old.exe")
	os.Remove(old)
	if err := os.Rename(filepath.Join(bin, exe), old); err != nil && !os.IsNotExist(err) {
		return err
	}
	err := os.Rename(filepath.Join(bin, name+".new.exe"), filepath.Join(bin, exe))
	if err != nil {
		os.Rename(old, filepath.Join(bin, exe)) // never leave the tool missing
	}
	return err
}

// writeValues records what lives outside the repository (the PM's hooks) in H7_STATE/values.tsv, the base the budget stage uses.
func writeValues(root string) {
	n, ok := pmCode(root)
	if !ok || stateDir() == "" {
		return
	}
	v := readValues()
	v["pm/code"] = n
	var ks []string
	for k := range v {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	var b strings.Builder
	for _, k := range ks {
		fmt.Fprintf(&b, "%s\t%d\n", k, v[k])
	}
	os.MkdirAll(stateDir(), 0o755)
	os.WriteFile(filepath.Join(stateDir(), "values.tsv"), []byte(b.String()), 0o644)
}

var parentRe = regexp.MustCompile(`Parent: #(\d+)`)

func (m *merger) do(ctx context.Context) int {
	T, repo := m.ticket, filepath.Join(m.root, "HaloCeHD")
	W := filepath.Join(m.root, "wt", T)
	say := func(f string, a ...any) { fmt.Fprintf(m.c.Out, "h7 merge: "+f+"\n", a...) }
	refuse := func(f string, a ...any) int { say("REFUSED  "+f, a...); return ExitRefused }
	gh := func(args ...string) (string, error) {
		return m.run(ctx, m.root, "gh", append(args, "-R", mergeRepo)...)
	}
	git := func(dir string, args ...string) (string, error) { return m.run(ctx, dir, "git", args...) }
	fail := func(err error) int { say("TOOL  %v", err); return ExitTool }
	if !dirExists(W) {
		return refuse("%s is missing; the gate needs the worktree", W)
	}
	if m.branch == "" {
		b, err := git(W, "rev-parse", "--abbrev-ref", "HEAD")
		if err != nil {
			return fail(err)
		}
		m.branch = b
	}
	B := m.branch
	if _, err := git(repo, "fetch", "-q", "origin"); err != nil {
		return fail(err)
	}
	G, err := git(repo, "rev-parse", "origin/"+B)
	if h, err2 := git(W, "rev-parse", "HEAD"); err != nil || err2 != nil || h != G {
		return refuse("%s is not at origin/%s (%s); push or pull first", W, B, G)
	}
	since, _ := git(repo, "log", "-1", "--format=%cd", "--date=format-local:%Y-%m-%dT%H:%M", G)
	if b, _ := os.ReadFile(filepath.Join(m.root, ".claude", "pm", "models.tsv")); !reviewed(string(b), T, since) {
		return refuse("no ok review row for #%s at or after the head's commit time (%s) as the latest review row in .claude/pm/models.tsv; a reviewer's `pm_guard.py --outcome %s review <model> ok \"...\"` comes first", T, since, T)
	}
	if code, err := m.gate(ctx, m.c, W, T); err != nil || code != ExitPass {
		say("the gate did not PASS (exit %d %v); not merged, branch kept (conflicts: h7 merge-check --apply in %s)", code, err, W)
		return max(code, 1)
	}
	var rep Report
	sb, err := os.ReadFile(stampPath(W, G))
	if err == nil {
		err = json.Unmarshal(sb, &rep)
	}
	if err != nil {
		return refuse("no readable stamp for %s: %v; gate again", short(G), err)
	}
	main, _ := git(repo, "rev-parse", "origin/main")
	mb, _ := git(repo, "merge-base", "origin/main", G)
	if why := stampWhy(&rep, G, main, mb); why != "" {
		return refuse("stamp rejected (%s); gate again", why)
	}
	if st, _ := gh("pr", "view", B, "--json", "state", "-q", ".state"); st != "OPEN" {
		title, _ := gh("issue", "view", T, "--json", "title", "-q", ".title")
		url, err := gh("pr", "create", "--head", B, "--base", "main", "--title", title, "--body", fmt.Sprintf("Closes #%s\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)", T))
		if err != nil {
			return fail(err)
		}
		say("%s", url)
	}
	if ls, _ := git(repo, "ls-remote", "origin", "refs/heads/main"); !strings.HasPrefix(ls, main) {
		return refuse("main moved after the gate; gate again")
	}
	if _, err := gh("pr", "merge", B, "--merge", "--match-head-commit", G); err != nil {
		return fail(err)
	}
	if _, err := git(repo, "pull", "--ff-only", "-q"); err != nil {
		return fail(err)
	}
	for _, n := range []string{"h7", "xbx"} {
		if err := m.install(ctx, n); err != nil {
			say("INSTALL FAILED (%v); rebuild %s by hand", err, n)
		}
	}
	writeValues(m.root)
	if wtRemove(ctx, m.c.Out, W, true) != ExitPass {
		git(repo, "worktree", "remove", "--force", W)
	}
	git(repo, "worktree", "prune")
	git(repo, "branch", "-D", B)
	git(repo, "push", "-q", "origin", "--delete", B)
	head, _ := git(repo, "rev-parse", "--short", "HEAD")
	if st, _ := gh("issue", "view", T, "--json", "state", "-q", ".state"); st == "OPEN" {
		line := ""
		if rep.Ratchet != nil {
			line = " " + rep.Ratchet.Line()
		}
		gh("issue", "close", T, "-c", fmt.Sprintf("Merged by h7 merge (main %s).%s", head, line))
	}
	say("#%s merged; main %s", T, head)
	body, _ := gh("issue", "view", T, "--json", "body", "-q", ".body")
	if p := parentRe.FindStringSubmatch(body); p != nil {
		if st, _ := gh("issue", "view", p[1], "--json", "state", "-q", ".state"); st != "OPEN" {
			return ExitPass
		}
		left, _ := gh("issue", "list", "--state", "open", "--search", fmt.Sprintf("\"Parent: #%s\" in:body", p[1]), "--limit", "100", "--json", "number", "-q", `[.[].number|tostring]|join(" ")`)
		pb, _ := gh("issue", "view", p[1], "--json", "body", "-q", ".body")
		todo := strings.Count(pb, "- [ ]")
		if left == "" && todo == 0 {
			gh("issue", "close", p[1], "-c", fmt.Sprintf("Closed by h7 merge: its last child #%s merged (D-proc-247).", T))
			say("parent #%s CLOSED (no open child left)", p[1])
		} else {
			say("parent #%s stays open; open children: %s; unchecked slices in its body: %d", p[1], left, todo)
		}
	}
	return ExitPass
}
