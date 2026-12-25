package main

import (
	"cmp"
	"context"
	"errors"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"halo720/tools/ratchet"
)

// The budget stage of the gate (#874, spec #866 sections 6-10): measures the rows of tools/h7/data/targets.tsv on the merge
// base and on head, judges them with tools/ratchet and adds one row `budget` to the report; the report goes into the stamp
// (ratchet) and one line per row into H7_STATE/ratchet.tsv. Everything is an adapter: sizes come from git, the images and the
// code map's symbol sizes from the build stage. Things outside the repository take their base
// from H7_STATE/values.tsv (`key<TAB>value`); a key it lacks is unmeasured. Grants: H7_STATE/granted.tsv, approvals: H7_STATE/owner.tsv
// (kept for unit tests and offline use), plus owner grants and valves (`Grant #N: ...`, `valve KEY TOKEN`) read from the
// ticket's GitHub issue comments when authored by the repo owner (owner_texts.go). The ticket is H7_TICKET when set, else the one
// `Closes #N` of the branch's commits (as digits); none or several distinct ones: no ticket, so no grants. Image rows are
// measured when the build stage ran (a src/ change or a change to the build code); without one the release is unchanged and
// the xbe rows are passed to the ratchet as Unchanged (not judged). A deleted targets.tsv is judged as empty. The ticket H7_TICKET wins over the commits.
// The CPU seconds of the run are in the report (cpu_s); the bench row stays unmeasured until a fixed benchmark exists (S5).

const (
	targetsFile = "tools/h7/data/targets.tsv"
	termsFile   = "tools/h7/data/terms.txt"
)

var (
	rx       = regexp.MustCompile
	closesRe = rx(`(?i)\b(?:closes|fixes|resolves)\s+#(\d+)\b`)
	parentRe = rx(`(?im)^(?:parent|part of):\s*#(\d+)`)
	bugRe    = rx(`(?im)^kind:\s*bug\b`)
	winMSRe  = rx(`hw-(?:(?:frame|cpu|gpu)\(-(\d+\.\d+)ms|ram\(-(\d+\.\d+)MB)\)`)
)

func compileTerms(terms []string) ([]*regexp.Regexp, error) {
	res := make([]*regexp.Regexp, 0, len(terms))
	for _, p := range terms {
		re, err := regexp.Compile("(?i)" + p)
		if err != nil {
			return nil, err
		}
		res = append(res, re)
	}
	return res, nil
}

// toolVals measures the files of tools/ and the tests/ data (path -> text): code tokens by tool, test tokens, term matches
// by tool, registered checks, data lines (budget_data.go).
func toolVals(files map[string]string, terms []string) map[string]int64 {
	res, _ := compileTerms(terms)
	return toolValsRe(files, res)
}

func toolValsRe(files map[string]string, res []*regexp.Regexp) map[string]int64 {
	v := dataVals(files)
	for p, s := range files {
		d := strings.Split(p, "/")
		switch {
		case isGoTest(p):
			v["tools/test"] += toolTokens(p, s)
		case isToolCode(p):
			n := toolTokens(p, s)
			var m int64
			for _, re := range res {
				m += int64(len(re.FindAllStringIndex(s, -1)))
			}
			v["tools/code"] += n
			if len(d) < 3 {
				continue // directly under tools/: no tool, so no tool row
			}
			v["tools/code/"+d[1]] += n
			v["tools/code/"+p[6:]] += n // the file: a FAIL on the tool names its three largest
			v["tools/terms/"+d[1]] += m
			if d[1] == "h7" {
				v["tools/h7/checks"] += int64(strings.Count(s, "\n\tregisterCheck(&Check{"))
			}
		}
	}
	return v
}

// addedVals is the base of every row that is touched (D-proc-293): one of its files differs between base and head. The
// ratchet's fee is then min(1 % of base, added) = 1 % of base; an untouched row has nothing added and is not judged.
func addedVals(hf, bf map[string]string, base map[string]int64, res []*regexp.Regexp) map[string]int64 {
	add := map[string]int64{}
	for _, m := range []map[string]string{hf, bf} {
		for p, s := range m {
			h, hok := hf[p]
			if b, bok := bf[p]; hok != bok || h != b {
				for k := range toolValsRe(map[string]string{p: s}, res) {
					add[k] = base[k]
				}
			}
		}
	}
	return add
}

// codeBytes are the bytes of an image that count (D-proc-295): the asm part and the C module, not the padding between them
// (the module sits at a fixed offset, so the cave's size hides a change of either).
func codeBytes(a *artifacts) int64 { return a.AsmUsed + a.OccSize }

// memEnd is the end address of the last section of an xbe: what the image takes in memory (cave, H7BOOT, H7KRNL), 0 when it
// has no readable section table.
func memEnd(x []byte) (end int64) {
	_, _, secs, _ := xbeSections(x)
	for _, s := range secs {
		end = max(end, int64(s.words[1])+int64(s.words[2]))
	}
	return
}

// imageVals are the xbe rows of the builds: the release's code bytes, the playtest and dev flavours' bytes over it (when
// given), and the release's text symbols by module and by function (the code map's rule: a symbol runs to the next text
// symbol) with the bytes no symbol covers.
func imageVals(ctx context.Context, e *Env, rev string, rf, play, dev *flavBuild) (map[string]int64, error) {
	files, err := mapSourceFromGit(ctx, e.Root, rev)
	if err != nil {
		return nil, err
	}
	rel := rf.A
	mods, _ := sxParseModules(files[mapModulesJSON])
	byName, sizeOf := mapSizes(append(mapParseNm(string(rel.Nm)), mapParseNasm(string(rel.Map))...))
	// total_bytes is memEnd, the loaded image's RAM footprint (what counts on a 64 MB Xbox), not len(Xbe), the file on disk.
	relEnd := memEnd(rel.Xbe)
	v, seen, sum := map[string]int64{"xbe/release/bytes": codeBytes(rel), "xbe/release/total_bytes": relEnd}, map[uint32]bool{}, int64(0)
	for _, s := range sxBuild(files).Syms {
		at := ^uint32(0)
		for _, c := range byName[s.Name] {
			if c.isText() {
				at = min(at, c.addr)
			}
		}
		if at != ^uint32(0) && !seen[at] {
			sz := int64(sizeOf(at))
			seen[at], sum = true, sum+sz
			mod := "xbe/release/bytes/module/" + strings.Trim(mapModOf(s.File, mods), "()")
			v[mod] += sz
			v[mod+"/"+s.Name] += sz
		}
	}
	v["xbe/release/bytes/unassigned"] = max(0, codeBytes(rel)-sum)
	for k, f := range map[string]*flavBuild{"xbe/playtest/extra": play, "xbe/dev/region": dev} {
		if f != nil && f.A != nil {
			v[k] = memEnd(f.A.Xbe) - relEnd
		}
	}
	return v, nil
}

// eachValue calls fn for each tab-separated line in H7_STATE/values.tsv.
func eachValue(fn func(k, s string)) {
	b, _ := os.ReadFile(filepath.Join(stateDir(), "values.tsv"))
	for l := range strings.SplitSeq(string(b), "\n") {
		if k, s, ok := strings.Cut(strings.TrimSpace(l), "\t"); ok {
			fn(k, s)
		}
	}
}

// readValues reads integer rows of values.tsv (`key<TAB>value`), skipping step/ float overrides.
func readValues() map[string]int64 {
	v := map[string]int64{}
	eachValue(func(k, s string) {
		if n, err := strconv.ParseInt(s, 10, 64); !strings.HasPrefix(k, ratchet.StepPrefix) && err == nil {
			v[k] = n
		}
	})
	return v
}

// readSteps reads per-row adaptive step overrides (`step/<key><TAB>float`) from values.tsv.
func readSteps() map[string]float64 {
	st := map[string]float64{}
	eachValue(func(k, s string) {
		if row, ok := strings.CutPrefix(k, ratchet.StepPrefix); ok {
			if f, err := strconv.ParseFloat(s, 64); err == nil {
				st[row] = f
			}
		}
	})
	return st
}

// budgetVals measures head and base: what git and the build stage know. A measurer that did not run leaves its
// keys out (unmeasured).
func budgetVals(ctx context.Context, e *Env, rep *Report, headT, baseT []byte) (head, base, added map[string]int64, err error) {
	tb, err := e.Read(ctx, termsFile)
	terms := strings.Fields(string(tb))
	res, merr := compileTerms(terms)
	counted := func(p string) bool { return isToolCode(p) || isGoTest(p) || isToolData(p) }
	hf, err1 := gitFiles(ctx, e.Root, "HEAD", counted, "tools", "tests")
	bf, err2 := gitFiles(ctx, e.Root, e.MergeBase, counted, "tools", "tests")
	if err = errors.Join(err, merr, err1, err2); err != nil {
		return
	}
	baseTool := toolValsRe(bf, res)
	head, base, added = toolValsRe(hf, res), readValues(), addedVals(hf, bf, baseTool, res)
	maps.Copy(base, baseTool)
	if rows, err := ratchet.ParseTargets(headT); err == nil {
		head["targets/rows"] = int64(len(rows))
	}
	if rows, err := ratchet.ParseTargets(baseT); err == nil {
		base["targets/rows"] = int64(len(rows))
	}
	for _, c := range rep.Checks {
		rep.CPUS += c.CPUS
	}
	rep.CPUS += ownCPU().Seconds()
	m := &vals{head, base, added}
	for _, f := range measurers {
		if err = errors.Join(err, f(ctx, e, m)); err != nil {
			return
		}
	}
	return
}

// vals are the values a measurer fills: head and base per key, and added, the keys a change touched (D-proc-293).
type vals struct{ head, base, added map[string]int64 }

// measurers fill the rows that come from outside the git tree of tools/. A later slice appends its own from an init in its
// own file; a measurer whose input did not run leaves its keys out (unmeasured).
var measurers = []func(context.Context, *Env, *vals) error{measureImages, measureKernel}

// errNoBase: the merge base's image is missing, so nothing can be judged against it (a TOOL error, never a pass).
var errNoBase = errors.New("main's release image is not available")

// measureImages reads the xbe rows from the build stage. The release is touched when its hash or the pinned kernel's differs;
// the playtest extra is the memory the playtest image takes over the release (its end address), a cap row.
func measureImages(ctx context.Context, e *Env, m *vals) error {
	st := e.stage.Load()
	if st == nil {
		return nil
	}
	rel, b := st.head("release"), st.Base
	if rel == nil || rel.A == nil {
		return nil
	}
	hv, err := imageVals(ctx, e, "HEAD", rel, st.head("playtest"), st.head("dev"))
	if err != nil {
		return err
	}
	maps.Copy(m.head, hv)
	if st.SameTree { // src/ and the build code are the same: the image rows are unchanged
		maps.Copy(m.base, hv)
		return nil
	}
	if b == nil || b.A == nil {
		return xef("%w: the build of the merge base is missing", errNoBase)
	}
	bv, err := imageVals(ctx, e, e.MergeBase, b, nil, nil)
	if err != nil {
		return err
	}
	maps.Copy(m.base, bv)
	pin := func(f *flavBuild) (s string) {
		if f.sp.kern != nil {
			s = f.sp.kern.SHA
		}
		return
	}
	pinDiff := pin(rel) != pin(b)
	kernelOnly := pinDiff && codeBytes(rel.A) == codeBytes(b.A) && rel.A.CaveUsed == b.A.CaveUsed
	for _, ch := range e.Changes {
		if kernelOnly && strings.HasPrefix(ch.Path, "src/") && ch.Path != kernelPinFile {
			kernelOnly = false
		}
	}
	if !kernelOnly && (!slices.Equal(rel.A.Xbe, b.A.Xbe) || pinDiff) {
		for _, k := range []string{"xbe/release/bytes", "xbe/release/bytes/unassigned", "xbe/release/total_bytes"} {
			m.added[k] = bv[k] // a touched row owes 1 % of its base (D-proc-298)
		}
	}
	return nil
}

// measureKernel fills oxos/kernel/bytes (#990) from src/recipe/kernel.tsv on head and base.
func measureKernel(ctx context.Context, e *Env, m *vals) error {
	if ht, err := e.Read(ctx, kernelPinFile); err == nil {
		if p, err := parseKernelPin(string(ht)); err == nil {
			m.head["oxos/kernel/bytes"] = p.Size
		}
	}
	if bt, _, err := mergeBaseText(ctx, e, kernelPinFile); err == nil {
		if p, err := parseKernelPin(bt); err == nil {
			m.base["oxos/kernel/bytes"] = p.Size
			if h, ok := m.head["oxos/kernel/bytes"]; ok && h != p.Size {
				m.added["oxos/kernel/bytes"] = p.Size
			}
		}
	}
	return nil
}

// addBudget adds the `budget` row to a gate report. A head without targets.tsv has no budget yet: nothing is added.
func addBudget(ctx context.Context, e *Env, rep *Report) {
	start := e.Clock.Now()
	row, msg := CheckResult{ID: "budget", Verdict: VPass}, ""
	ls, err := e.Git(ctx, "ls-tree", "--name-only", "HEAD", "--", targetsFile)
	txt, inBase, berr := mergeBaseText(ctx, e, targetsFile)
	hasHead := trimS(ls) != ""
	if err = errors.Join(err, berr); err == nil && !hasHead && !inBase {
		return // neither has a budget yet
	}
	headT, baseT := []byte("key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\n"), []byte(txt)
	if !inBase {
		baseT = nil
	}
	if hasHead && err == nil {
		headT, err = e.Read(ctx, targetsFile) // a deleted file is judged as an empty one: every row is a removal
	}
	ticket := runTicket(ctx, e)
	var hv, bv, added map[string]int64
	if err == nil {
		hv, bv, added, err = budgetVals(ctx, e, rep, headT, baseT)
	}
	in := ratchet.Input{Head: headT, Base: baseT, HeadVal: hv, BaseVal: bv, Added: added, Steps: readSteps(), Ticket: ticket, BugIssue: os.Getenv("H7_BUG") == "1"}
	hasIssue, missingLedger, mixErr, sliceErr, commitMsg := false, "", "", "", ""
	if out, gerr := e.Git(ctx, "log", "--format=%B", e.MergeBase+"..HEAD"); gerr == nil {
		m := string(out)
		commitMsg = m
		if (e.Merged || rep.Merge) && isMainBase(e.Base) { // #1222: intermediate slices live on the issue's integration branch, not on main
			sliceErr = parentSliceWhy(m)
		}
		in.BugIssue = in.BugIssue || bugRe.MatchString(m)
		closes, pms := closesRe.FindAllStringSubmatch(m, -1), parentRe.FindAllStringSubmatch(m, -1)
		hasIssue = len(closes) > 0 || len(pms) > 0
		if len(pms) > 0 {
			in.ParentIssue, in.IssueSlice = pms[0][1], true
			for _, pm := range pms[1:] {
				if pm[1] != in.ParentIssue {
					mixErr = "cannot mix multiple Parent issues (#" + in.ParentIssue + " and #" + pm[1] + ") in one PR"
				}
			}
			for _, cm := range closes {
				if cm[1] == in.ParentIssue {
					in.IssueSettle, in.IssueSlice = true, false
				} else if hasIssueLedger(bv, cm[1]) || hasPriorSlices(ctx, e, cm[1]) {
					mixErr = "cannot mix Parent: #" + in.ParentIssue + " with closing tracked issue #" + cm[1] + " in one PR"
				}
			}
		} else {
			for _, cm := range closes {
				if hasIssueLedger(bv, cm[1]) || hasPriorSlices(ctx, e, cm[1]) {
					if in.ParentIssue != "" && in.ParentIssue != cm[1] {
						mixErr = "cannot settle multiple tracked issues (#" + in.ParentIssue + " and #" + cm[1] + ") in one PR"
					} else {
						in.ParentIssue, in.IssueSettle = cm[1], true
					}
				}
			}
		}
		if in.IssueSettle && in.ParentIssue != "" && hasPriorSlices(ctx, e, in.ParentIssue) && !hasIssueLedger(bv, in.ParentIssue) {
			missingLedger = "missing " + ratchet.IssuePrefix + in.ParentIssue + "/* ledger in H7_STATE/values.tsv for prior Parent: #" + in.ParentIssue + " slices on main"
		}
	}
	if st := e.stage.Load(); st == nil { // no build ran: src/ is unchanged, its rows have nothing new to judge
		in.Unchanged = []string{"xbe/"}
	} else if !st.SameTree {
		if rel, b := st.head("release"), st.Base; rel != nil && rel.A != nil && b != nil && b.A != nil && !slices.Equal(rel.A.Xbe, b.A.Xbe) {
			rep.ReleaseChanged = true
			if dev := st.head("dev"); dev != nil && dev.A != nil && dev.A.CaveRS > 0 && len(dev.A.Nm) > 0 {
				cf := filterCaveFuncs(changedCFuncs(ctx, e.Root, e.MergeBase, e.Head), dev.A)
				rep.ChangedFuncs = &cf
			}
		}
	}
	if r, _, rerr := readHWReceipt(e.Head); rerr == nil {
		if why := hwParetoWin(&r, e.Head, bv); why != "" { // console hardware win pays only for console domain (xbe/release/bytes, oxos/kernel/bytes) (#1103)
			in.Paid = map[string]string{}
			for _, k := range []string{"xbe/release/bytes", "oxos/kernel/bytes"} {
				if added[k] > 0 {
					in.Paid[k] = why
				}
			}
			if wm := winMSRe.FindStringSubmatch(why); wm != nil {
				if v, _ := strconv.ParseFloat(cmp.Or(wm[1], wm[2]), 64); v >= 0.50 {
					in.PerfCredit = map[string]int64{"xbe/release/bytes": 1, "oxos/kernel/bytes": 1}
				}
			}
		}
	}
	var touchedTools []string
	for k, v := range added {
		if v > 0 && strings.HasPrefix(k, "tools/code/") && strings.Count(k, "/") == 2 {
			touchedTools = append(touchedTools, strings.TrimPrefix(k, "tools/code/"))
		}
	}
	slices.Sort(touchedTools)
	paidTools := 0
	lastWhy := ""
	for _, tool := range touchedTools {
		wl, ok := toolWorkloads[tool]
		if !ok {
			continue
		}
		if tr, _, terr := readToolReceipt(tool, e.Head); terr == nil {
			if why := toolParetoWin(&tr, tool, e.MergeBase, e.Head, wl[0], toolArgvHash(wl[0], wl[1:]...)); why != "" {
				if in.Paid == nil {
					in.Paid = map[string]string{}
				}
				tk := "tools/code/" + tool
				in.Paid[tk] = why
				if in.PerfCredit == nil {
					in.PerfCredit = map[string]int64{}
				}
				in.PerfCredit[tk] = max(in.PerfCredit[tk], 1)
				paidTools++
				lastWhy = why
			}
		}
	}
	// While aggregate tools/code remains active (until Slice 3 valve switches to per-tool tools/code/*),
	// credit it only when every touched tool executable proved its own Pareto win (never cross-tool).
	if len(touchedTools) > 0 && paidTools == len(touchedTools) && added["tools/code"] > 0 {
		if in.Paid == nil {
			in.Paid = map[string]string{}
		}
		in.Paid["tools/code"] = lastWhy
		if in.PerfCredit == nil {
			in.PerfCredit = map[string]int64{}
		}
		in.PerfCredit["tools/code"] = max(in.PerfCredit["tools/code"], 1)
	}
	in.Grants, in.Approvals = ownerTexts(ctx, e, ticket)
	var bankInfo []string // #1222 unified banks: hw/bank for the console release XBE, tools/bank/<tool> per PC executable
	if err == nil {
		ph, mb := cmp.Or(rep.Head, e.Head), cmp.Or(rep.MergeBase, e.MergeBase) // a merge worktree's own head is the merge commit; receipts name the PR head
		if rep.ReleaseChanged || kernelTSVChanged(ctx, e.Root, e.MergeBase, e.Head) {
			msg := commitMsg + "\n" + os.Getenv("H7_PR_BODY")
			if rs := hwBankReceipts(ctx, e, ph, msg); len(rs) > 0 {
				prs := hwMemPressReceipts(ctx, e, ph, msg)
				rep.HWBank = judgeHWBankWithPressure(rs, prs, bv[ratchet.HWBankKey], in.BugIssue, hwWaivedFrom(in.Grants, in.Approvals, ticket, "hw-waive"))
			} else if e.Merged || rep.Merge {
				bankInfo = append(bankInfo, "hw/bank pending: no A/B xbx bench --json receipt for "+short(ph)+" (required by h7 merge)")
			}
		}
		rep.ToolBanks = judgeToolBanks(touchedTools, hv, bv, in.Approvals, mb, ph, in.BugIssue)
		bankInfo = append(bankInfo, bankLines(rep)...)
	}
	var pendingAB, abTools []string
	for _, pkg := range touchedTools {
		if wt := workloadTool(pkg); wt != "" {
			abTools = append(abTools, wt)
		}
	}
	slices.Sort(abTools)
	for _, tool := range slices.Compact(abTools) {
		wl := toolWorkloads[tool]
		if toolWaived(in.Approvals, ticket, tool) {
			in.Unchanged = append(in.Unchanged, "tools/cpu/"+tool, "tools/mem/"+tool)
		} else if tr, _, terr := readToolReceipt(tool, e.Head); terr != nil || !toolReceiptOK(&tr, tool, e.MergeBase, e.Head, wl[0], toolArgvHash(wl[0], wl[1:]...)) {
			pendingAB = append(pendingAB, tool)
		}
	}
	if err == nil {
		var r ratchet.Report
		if r, err = ratchet.Judge(in); err == nil {
			rep.Ratchet = &r
			line := r.Line()
			row.Info = append(e.takeNotes("budget"), line)
			if len(pendingAB) > 0 && (e.Merged || rep.Merge) {
				row.Info = append(row.Info, "ab-tool pending for ["+strings.Join(pendingAB, ", ")+"] (required by h7 merge)")
			}
			if r.Verdict != "PASS" {
				row.Info, msg = nil, line
			}
			appendState("ratchet.tsv", strings.Join(append(r.LogLines(time.Now().UTC().Format(time.RFC3339), short(e.Head), ticket), ""), "\n"))
		}
	}
	row.Info = append(row.Info, bankInfo...)
	if err != nil {
		msg = "targets.tsv cannot be judged: " + err.Error()
	}
	if errors.Is(err, errNoBase) {
		row.Verdict, row.ToolError = VTool, msg
	} else {
		if msg != "" {
			row.Findings = append(row.Findings, Finding{File: targetsFile, Rule: "budget", Msg: msg, Fix: "bring the measured rows back inside targets.tsv (see the line above)"})
		}
		if missingLedger != "" {
			row.Findings = append(row.Findings, Finding{File: targetsFile, Rule: "budget/ledger", Msg: missingLedger, Fix: "backfill issue/<parent>/* in H7_STATE/values.tsv before settling"})
		}
		if mixErr != "" {
			row.Findings = append(row.Findings, Finding{Rule: "budget/issue", Msg: mixErr, Fix: "settle each tracked parent issue in its own closing PR"})
		}
		if sliceErr != "" {
			row.Findings = append(row.Findings, Finding{Rule: "budget/parent-slice", Msg: sliceErr, Fix: "retarget the PR at the issue's integration branch (task/<N>-*); the final PR with Closes #N is the one that merges into main"})
		}
		row.Findings = append(row.Findings, bankFindings(rep)...)
		if (e.Merged || rep.Merge) && !hasIssue {
			row.Findings = append(row.Findings, Finding{Rule: "budget/issue", Msg: "merge-mode PR commits lack an owning issue (Closes #N, Fixes #N, Resolves #N, Parent: #N, or Part of: #N)", Fix: "add Closes #N, Fixes #N, or Parent: #N to a commit message on this branch"})
		}
		if len(row.Findings) > 0 {
			row.Verdict = VFail
		}
	}
	row.WallS = e.Clock.Now().Sub(start).Seconds()
	rep.Checks = append(rep.Checks, row)
}

func hasIssueLedger(v map[string]int64, parent string) bool {
	pfx := ratchet.IssuePrefix + parent + "/"
	for k := range v {
		if strings.HasPrefix(k, pfx) {
			return true
		}
	}
	return false
}

func hasPriorSlices(ctx context.Context, e *Env, parent string) bool {
	rev := e.MergeBase
	if last, err := e.Git(ctx, "log", "-n", "1", "--format=%H", "-E", "-i", "--grep=(closes|fixes|resolves)[[:space:]]+#"+parent+"([^0-9]|$)", e.MergeBase); err == nil && trimS(last) != "" {
		rev = trimS(last) + ".." + e.MergeBase
	}
	out, err := e.Git(ctx, "log", "-n", "1", "--format=%H", "-E", "-i", "--grep=^(parent|part of):[[:space:]]*#"+parent+"([^0-9]|$)", rev, "--", "src/", "tools/", "oxos/")
	return err == nil && trimS(out) != ""
}

var placeRe = regexp.MustCompile(`(?:^|\s|task/)(\d+)(?:-|\s|$)`)

// runTicket is the ticket of the run: H7_TICKET, else the worktree folder or branch, else the one `Closes #N` of the branch's commits (digits).
func runTicket(ctx context.Context, e *Env) string {
	br, _ := e.Git(ctx, "rev-parse", "--abbrev-ref", "HEAD")
	ticket := cmp.Or(os.Getenv("H7_TICKET"), ticketHere(filepath.Base(e.Root), string(br)))
	if out, gerr := e.Git(ctx, "log", "--format=%B", e.MergeBase+"..HEAD"); ticket == "" && gerr == nil {
		ms := closesRe.FindAllStringSubmatch(string(out), -1)
		if ms = slices.CompactFunc(ms, func(a, b []string) bool { return a[1] == b[1] }); len(ms) == 1 {
			ticket = ms[0][1]
		}
	}
	return strings.TrimPrefix(ticket, "#")
}

// ticketHere is the ticket digits of the worktree folder (wt/N) or the branch (task/N-...), "" when neither names one.
func ticketHere(folder, branch string) string {
	return append(placeRe.FindStringSubmatch(folder+" "+branch), "", "")[1]
}
