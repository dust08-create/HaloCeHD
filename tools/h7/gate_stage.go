package main

import (
	"archive/tar"
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

// The build stage of the gate (#749, S4 of #734, design section 3): when a src/ or recipe change selects it, the gate
// builds the head in its three flavours (the cache of #744 answers a repeat), and the release of the merge base, from the
// cache too (keyed on the git tree id of src/ at the merge base). The checks that read images (cave, release, dev-cap,
// dpath, isa, folders) declare Needs: "build" and read the result from the Env.
//
// The builds use a fixed tag per flavour (gate, gatep, gatedev): the tag is inside the image and in the cache key, so the
// head and the base build with the same tag, and the cache of one run answers the next. Nothing is written to builds/.

const gateTag = "gate"

// flavBuild is one build of the stage.
type flavBuild struct {
	Name   string
	sp     *spec
	A      *artifacts
	Cached bool
	Err    error
	Wall   time.Duration
	cf     factsOnce
}

// buildStage is what the build check leaves for the checks that need images.
type buildStage struct {
	Recipe   *Recipe
	Root     string
	Head     []*flavBuild // recipe order: release, playtest, dev
	Base     *flavBuild   // the release of the merge base; nil when SameTree
	SameTree bool         // src/ and the build code are the same at the merge base and at head: the release is identical by construction
	Stock    []byte
	StockSHA string
}

// needStage is the stage a dependent check judges; its absence is a tool problem (the build check did not finish).
func needStage(e *Env) (*buildStage, error) {
	if st := e.stage.Load(); st != nil {
		return st, nil
	}
	return nil, errors.New("the build stage left no result")
}

func (st *buildStage) head(name string) *flavBuild {
	for _, fb := range st.Head {
		if fb.Name == name {
			return fb
		}
	}
	return nil
}

// obtain returns the artifacts of sp: from the cache, else compiled and stored. ready runs before a compile (the base
// release extracts its sources there).
func (sp *spec) obtain(ctx context.Context, stock []byte, stockSHA string, tv *toolVersions, cache *buildCache, g *gitState, dirty bool, ready func() error) (*artifacts, bool, error) {
	useCache := cache != nil && !dirty && !g.untrackedSrc && !sp.srcGiven && g.treeID != ""
	var key string
	if useCache {
		key = sp.cacheKey(g.treeID, stockSHA, tv)
		if a := cache.get(key); a != nil {
			return a, true, nil
		}
	}
	if ready != nil {
		if err := ready(); err != nil {
			return nil, false, err
		}
	}
	a, err := sp.compile(ctx, stock)
	if err != nil {
		return nil, false, err
	}
	if useCache && !a.NmFailed {
		cache.put(key, a)
	}
	return a, false, nil
}

// untar writes the regular files of a tar stream under dest.
func untar(r io.Reader, dest string) error {
	tr := tar.NewReader(r)
	for {
		h, err := tr.Next()
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return err
		}
		if h.Typeflag != tar.TypeReg {
			continue
		}
		name := filepath.Join(dest, filepath.FromSlash(h.Name))
		if rel, err := filepath.Rel(dest, name); err != nil || strings.HasPrefix(rel, "..") {
			return xef("tar entry outside the destination: %s", h.Name)
		}
		if err := os.MkdirAll(filepath.Dir(name), 0o755); err != nil {
			return err
		}
		f, err := os.Create(name)
		if err != nil {
			return err
		}
		if _, err := io.Copy(f, tr); err != nil {
			f.Close()
			return err
		}
		if err := f.Close(); err != nil {
			return err
		}
	}
}

// extractPaths writes the committed files of rev under paths into dest.
func (e *Env) extractPaths(ctx context.Context, rev, dest string, paths ...string) error {
	out, err := e.Git(ctx, append([]string{"archive", "--format=tar", rev, "--"}, paths...)...)
	if err != nil {
		return err
	}
	return untar(bytes.NewReader(out), dest)
}

func runStage(ctx context.Context, e *Env) (*buildStage, error) {
	root := absSlash(e.Root)
	r, err := LoadRecipe(filepath.Join(root, "src", "recipe"))
	if err != nil {
		return nil, xef("the recipe does not load: %v", err)
	}
	stock, err := os.ReadFile(stockXBEPath(root))
	if err != nil {
		return nil, xef("the stock xbe is missing (the stock xbe under base/ is local only; H7_BASE_XBE names another copy): %v", err)
	}
	st := &buildStage{Recipe: r, Root: root, Stock: stock, StockSHA: sha256hex(stock)}
	if st.StockSHA != r.Image.StockSHA {
		return nil, xef("base xbe is not stock NTSC 1.0 (sha256 %s)", st.StockSHA)
	}
	tc := newToolchain(r, os.LookupEnv)
	specs, err := resolveFlavours(r, &buildArgs{}, root, gateTag, tc)
	if err != nil {
		return nil, err
	}
	for _, sp := range specs {
		st.Head = append(st.Head, &flavBuild{Name: sp.fl.Name, sp: sp})
	}
	tv, err := st.Head[0].sp.toolVersions(ctx)
	if err != nil {
		return nil, err
	}
	g := st.Head[0].sp.snapshot(ctx)
	dirty := g.why != ""
	if dirty && e.Mode == ModeGate {
		return nil, xef("the tree is not clean: %s", firstLines(g.why, 3))
	}
	cache := openCache()

	var baseTmp string
	var baseG *gitState
	if mbTree, ok := srcKey(ctx, root, e.MergeBase); ok {
		if !dirty && mbTree == g.treeID {
			st.SameTree = true
		} else {
			baseTmp, err = os.MkdirTemp("", "h7-base-")
			if err != nil {
				return nil, err
			}
			defer os.RemoveAll(baseTmp)
			baseG = &gitState{commit: e.MergeBase, treeID: mbTree}
			st.Base = &flavBuild{Name: "release@main"}
			if err := e.extractPaths(ctx, e.MergeBase, baseTmp, "src/recipe"); err != nil {
				st.Base.Err = xef("the recipe of the merge base: %v", err)
			} else if br, err := LoadRecipe(filepath.Join(baseTmp, "src", "recipe")); err != nil {
				st.Base.Err = xef("the recipe of the merge base does not load: %v", err)
			} else if sp, err := resolve(&buildArgs{}, br, absSlash(baseTmp), "release", gateTag); err != nil {
				st.Base.Err = err
			} else {
				sp.tc = newToolchain(br, os.LookupEnv)
				st.Base.sp = sp
			}
		}
	} else {
		st.Base = &flavBuild{Name: "release@main", Err: xef("the merge base %s has no src/", short(e.MergeBase))}
	}

	var wg sync.WaitGroup
	do := func(fb *flavBuild, tv *toolVersions, g *gitState, dirty bool, ready func() error) {
		defer wg.Done()
		t0 := e.Clock.Now()
		fb.A, fb.Cached, fb.Err = fb.sp.obtain(ctx, stock, st.StockSHA, tv, cache, g, dirty, ready)
		fb.Wall = e.Clock.Now().Sub(t0)
	}
	own := !dirty && !g.untrackedSrc && g.treeID != "" && codeID(ctx, root, "HEAD") != codeID(ctx, root, e.MergeBase) // #913, #933: head's build code made these bytes
	for _, fb := range st.Head {
		wg.Add(1)
		if !own {
			go do(fb, tv, g, dirty, nil)
			continue
		}
		go func() {
			defer wg.Done()
			t0 := e.Clock.Now()
			fb.A, fb.Err = delegateBuild(ctx, e, fb, cache, fb.sp.cacheKey(g.treeID, st.StockSHA, tv))
			fb.Wall = e.Clock.Now().Sub(t0)
		}()
	}
	if st.Base != nil && st.Base.Err == nil {
		wg.Add(1)
		go func() {
			btv, err := st.Base.sp.toolVersions(ctx)
			if err != nil {
				st.Base.Err = err
				wg.Done()
				return
			}
			do(st.Base, btv, baseG, false, func() error {
				if err := e.extractPaths(ctx, e.MergeBase, baseTmp, "src"); err != nil {
					return err
				}
				// #1422: src/memory.h includes ../oxos/kernel/modules/mm_v2/oxos_mm_v2.h since #1380;
				// extract oxos/kernel/modules when present in MergeBase (best-effort for pre-#1380 commits).
				_ = e.extractPaths(ctx, e.MergeBase, baseTmp, "oxos/kernel/modules")
				return nil
			})
		}()
	}
	wg.Wait()
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	return st, nil
}

// errorLines is the lines of a tool's output that name an error (a compile prints pages of warnings first), the first n
// of them; the first lines when none does.
func errorLines(s string, n int) string {
	var keep []string
	for _, l := range strings.Split(s, "\n") {
		low := strings.ToLower(l)
		if strings.Contains(low, "error") || strings.Contains(low, "undefined reference") || strings.Contains(low, "fatal") || strings.Contains(low, " too big") {
			keep = append(keep, strings.TrimSpace(l))
		}
	}
	if len(keep) == 0 {
		return firstLines(s, n)
	}
	keep = keep[:min(len(keep), n)]
	return strings.Join(keep, " | ")
}

func (fb *flavBuild) how() string {
	if fb.Cached {
		return "cached"
	}
	return xsp("built in %.1fs", fb.Wall.Seconds())
}

// buildCode are the files that make the image bytes besides src/ (the recipe and the kernel pin are under src/recipe): a
// change to one selects the build stage, and their blob ids are in the cache key, so a build that moved bytes is rebuilt (#904).
var buildCode = []string{"tools/h7/build.go", "tools/h7/build_c.go", "tools/h7/build_xbe.go", "tools/h7/info.go", "tools/h7/kernel.go", "tools/h7/recipe.go", "tools/h7/toolpath.go"}

// buildInputs select the build stage and everything that reads its images.
var buildInputs = append([]string{"src/**"}, buildCode...)

// srcKey is the tree id of src/ at rev with the id of the build code: what the build cache and the same-tree test key on.
func srcKey(ctx context.Context, root, rev string) (string, bool) {
	t, ok := gitLine(ctx, root, "rev-parse", rev+":src")
	if ok {
		t += codeID(ctx, root, rev)
	}
	return t, ok
}

// codeID is "+" and a digest of the blob ids of the build code at rev ("" when git cannot say).
func codeID(ctx context.Context, root, rev string) string {
	out, ok := gitLine(ctx, root, append([]string{"ls-tree", rev, "--"}, buildCode...)...)
	if !ok {
		return ""
	}
	return "+" + sha256hex([]byte(out))[:12]
}

func init() {
	registerCheck(&Check{
		ID:     "build",
		Core:   true,
		Short:  "the head builds in all three flavours (h7 build, from the cache when src/ was built before)",
		Rule:   "#734 S4; D-arch-13 (the cave grows as needed), D-arch-238 (release, playtest, dev)",
		Inputs: buildInputs,
		Run:    checkBuild,
	})
}

func checkBuild(ctx context.Context, e *Env) ([]Finding, error) {
	st, err := runStage(ctx, e)
	if err != nil {
		return nil, err
	}
	e.stage.Store(st)
	var out []Finding
	for _, fb := range st.Head {
		var co *caveOverflow
		switch {
		case fb.Err == nil:
			e.Note("build", "build %s: sha256 %s, %s", fb.Name, short(sha256hex(fb.A.Xbe)), fb.how())
		case errors.As(fb.Err, &co):
			// the cave check names it
		default:
			out = append(out, Finding{File: "src", Rule: "build", Msg: fb.Name + " does not build: " + errorLines(fb.Err.Error(), 6),
				Fix: "fix the error above; reproduce with: h7 build gate" + st.Recipe.flavourSuffix(fb.Name) + " --flavour " + fb.Name + " --dirty"})
		}
	}
	return out, nil
}

func (r *Recipe) flavourSuffix(name string) string {
	for _, f := range r.Flavours {
		if f.Name == name && f.TagSuffix != "-" {
			return f.TagSuffix
		}
	}
	return ""
}
