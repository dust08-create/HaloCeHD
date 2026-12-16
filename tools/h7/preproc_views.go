package main

import (
	"cmp"
	"context"
	"fmt"
	"maps"
	"path"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
)

// The preprocessor views shared by the checks that judge what a flavour compiles (alloc-dev #746):
// `gcc -E` per flavour with the recipe defines, flattened with a file and line per text line, and the nasm source
// resolved the same way for the conditionals that matter. Moved from check_alloc_dev.go unchanged (#750, S7 of #734).

// ---- views: text plus where each line came from ----

type allocOrigin struct {
	File string
	Line int
}

func (a allocOrigin) compare(b allocOrigin) int {
	return cmp.Or(cmp.Compare(a.File, b.File), cmp.Compare(a.Line, b.Line))
}

type allocView struct {
	Name    string
	Text    []byte
	Origins []allocOrigin // one per line of Text
	Asm     bool
	Unknown []allocOrigin // asm: active %if lines this resolver cannot decide (outside src/dev and src/playtest they are findings)
}

// allocFlatten turns the output of `gcc -E` (line markers `# N "file" flags`) into one text of the lines that come
// from src/, each with its file and line. Markers are dropped.
func allocFlatten(name, cpp string) *allocView {
	v := &allocView{Name: name}
	var sb strings.Builder
	file, line := "", 0
	keep := false
	for _, l := range strings.Split(normNL(cpp), "\n") {
		if strings.HasPrefix(l, "# ") && len(l) > 2 && l[2] >= '0' && l[2] <= '9' {
			f := strings.Fields(l)
			if q := strings.Index(l, `"`); q > 0 && len(f) >= 3 {
				if e := strings.LastIndex(l, `"`); e > q {
					file = path.Clean(strings.ReplaceAll(l[q+1:e], `\`, "/"))
					line, _ = strconv.Atoi(f[1])
					keep = strings.HasPrefix(file, "src/")
				}
			}
			continue
		}
		if keep {
			sb.WriteString(l)
			sb.WriteByte('\n')
			v.Origins = append(v.Origins, allocOrigin{file, line})
		}
		line++
	}
	v.Text = []byte(sb.String())
	return v
}

// allocCutAsmComment cuts a nasm line at the first ';' outside quotes.
func allocCutAsmComment(s string) string { return asmCodeRe.FindString(s) }

// asmCodeRe is a line up to its first ';' outside quotes (a quote left open runs to the end of the line).
var asmCodeRe = regexp.MustCompile(`^(?:[^;"']|"[^"]*"|'[^']*'|["'].*)*`)

// allocAsmView resolves the nasm source from entry the way the preprocessor does for the conditionals that matter here
// (see the header comment). defs are the %define names of the flavour.
func allocAsmView(ctx context.Context, t *fileTree, entry string, defs map[string]bool, name string) (*allocView, error) {
	v := &allocView{Name: name, Asm: true}
	var sb strings.Builder
	d := map[string]bool{}
	maps.Copy(d, defs)
	type cond struct{ parent, taken, active, unknown bool }
	var walk func(file string, depth int) error
	walk = func(file string, depth int) error {
		if depth > 16 {
			return fmt.Errorf("%s: %%include nested more than 16 deep", file)
		}
		body, err := t.Text(ctx, file)
		if err != nil {
			return err
		}
		var st []cond
		active := func() bool { return len(st) == 0 || st[len(st)-1].active }
		inMacro := false
		for i, raw := range strings.Split(body, "\n") {
			line := i + 1
			s := strings.TrimSpace(raw)
			s = strings.TrimSpace(allocCutAsmComment(s))
			if strings.HasPrefix(s, "%") {
				f := strings.Fields(s)
				dir := strings.ToLower(f[0])
				arg := ""
				if len(f) > 1 {
					arg = f[1]
				}
				switch dir {
				case "%ifdef", "%ifndef":
					p := active()
					in := d[arg]
					if dir == "%ifndef" {
						in = !in
					}
					st = append(st, cond{parent: p, taken: in, active: p && in})
				case "%elifdef", "%elifndef":
					if len(st) > 0 {
						c := &st[len(st)-1]
						in := d[arg]
						if dir == "%elifndef" {
							in = !in
						}
						c.active = c.parent && !c.taken && in || c.unknown && c.parent
						c.taken = c.taken || in
					}
				case "%else":
					if len(st) > 0 {
						c := &st[len(st)-1]
						c.active = c.parent && (!c.taken || c.unknown)
						c.taken = true
					}
				case "%endif":
					if len(st) > 0 {
						st = st[:len(st)-1]
					}
				case "%macro":
					inMacro = true
				case "%endmacro":
					inMacro = false
				case "%include":
					if active() && len(f) > 1 {
						inc := strings.Trim(strings.Join(f[1:], " "), `"'`)
						target := path.Join("src", inc)
						if !t.set[target] {
							target = path.Join(path.Dir(file), inc)
						}
						switch {
						case t.set[target]:
							if err := walk(target, depth+1); err != nil {
								return err
							}
						case !strings.HasPrefix(inc, "gen/"): // gen/ is the build's generated include dir
							return fmt.Errorf("%s:%d: %%include %q does not resolve to a file of src/: the dev asm view would silently miss it", file, line, inc)
						}
					}
				case "%define", "%xdefine", "%assign":
					if active() && !inMacro && arg != "" {
						if p := strings.IndexByte(arg, '('); p > 0 {
							arg = arg[:p]
						}
						d[arg] = true
					}
				case "%undef":
					if active() {
						delete(d, arg)
					}
				default:
					if strings.HasPrefix(dir, "%if") { // %if, %ifidn, %ifnum ...: not decided here, both branches count
						p := active()
						if p && !inMacro && !strings.HasPrefix(file, "src/dev/") && !strings.HasPrefix(file, "src/playtest/") {
							v.Unknown = append(v.Unknown, allocOrigin{file, line})
						}
						st = append(st, cond{parent: p, taken: false, active: p, unknown: true})
					} else if strings.HasPrefix(dir, "%elif") && len(st) > 0 {
						c := &st[len(st)-1]
						c.active = c.parent
					}
				}
				// a define line is kept when active: `%define KIMP_EXALLOCATEPOOL 0x1D66A0` is a site
				if dir != "%define" && dir != "%xdefine" && dir != "%assign" {
					continue
				}
			}
			if active() {
				sb.WriteString(raw)
				sb.WriteByte('\n')
				v.Origins = append(v.Origins, allocOrigin{file, line})
			}
		}
		return nil
	}
	if err := walk(entry, 0); err != nil {
		return nil, err
	}
	v.Text = []byte(sb.String())
	return v, nil
}

type allocViewDef struct {
	Name    string
	Flavour string
	Defines []string
	ASM     map[string]bool
	Dev     bool
}

// allocViewDefs: every flavour of the recipe, plain and with the variants on (owner-test, dbg-stats, the rating
// build's first lever). A flavour is a dev flavour when it is not the first row of flavours.tsv (the release).
func allocViewDefs(r *Recipe) ([]allocViewDef, error) {
	getenv := func(k string) string {
		for _, v := range r.Variants {
			if v.Env == k && len(v.Values) > 0 {
				return v.Values[0]
			}
		}
		return ""
	}
	var out []allocViewDef
	for i, f := range r.Flavours {
		for _, on := range []bool{false, true} {
			// the release takes --dbg-stats (PFDBG is in release builds, so it is not dev-only) but never --owner-test (an #error there)
			fl, set, err := r.switches(infoArgs{flavour: f.Name, ownerTest: on && i > 0, dbgStats: on})
			if err != nil {
				return nil, err
			}
			d := allocViewDef{Name: f.Name, Flavour: f.Name, Defines: r.cDefines(fl, set, getenv), ASM: map[string]bool{}, Dev: i > 0}
			if on {
				d.Name += "+variants"
			}
			for _, l := range strings.Split(r.asmDefines(fl, set, getenv), "\n") {
				if g := strings.Fields(l); len(g) >= 2 && g[0] == "%define" {
					d.ASM[g[1]] = true
				}
			}
			out = append(out, d)
		}
	}
	return out, nil
}

// ppMemo holds the compiled views of this process: the gate runs the view readers in one process over one tree, and
// the second asker takes the first one's views (read only) instead of starting the compiler again. A failed or
// cancelled run is not kept.
var ppMemo sync.Map // key -> *ppEntry

type ppEntry struct {
	once sync.Once
	v    *allocView
	err  error
}

// allocCompile runs `cc -E` over one source with the view's defines (once per process and view).
func allocCompile(ctx context.Context, root, cc string, flags []string, def allocViewDef, src string) (*allocView, error) {
	key := strings.Join(append([]string{root, cc, def.Name, src}, append(flags, def.Defines...)...), "\x00")
	e, _ := ppMemo.LoadOrStore(key, &ppEntry{})
	ent := e.(*ppEntry)
	ent.once.Do(func() { ent.v, ent.err = allocCompileRun(ctx, root, cc, flags, def, src) })
	if ent.err != nil {
		ppMemo.CompareAndDelete(key, e)
	}
	return ent.v, ent.err
}

func allocCompileRun(ctx context.Context, root, cc string, flags []string, def allocViewDef, src string) (*allocView, error) {
	args := []string{"-E"}
	args = append(args, flags...)
	for _, d := range def.Defines {
		args = append(args, "-D"+d)
	}
	args = append(args, "-I", "src", src)
	so, se, err := runCmd(ctx, root, nil, cc, args...)
	if err != nil {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		return nil, fmt.Errorf("%s -E %s (%s): %v: %s", cc, src, def.Name, err, strings.TrimSpace(firstLines(string(se), 6)))
	}
	return allocFlatten(def.Name+" "+src, string(so)), nil
}

// ownCFiles is, per translation unit, the file that defines each name (the first definition of the views of every
// flavour and variant set): all names, and only the functions.
func ownCFiles(ctx context.Context, t *fileTree, root, cc string) (all, fns map[string]map[string]string, err error) {
	_, jobs, views, err := cViewDefs(ctx, t, root, cc)
	all, fns = map[string]map[string]string{}, map[string]map[string]string{}
	for i, defs := range views {
		tu := jobs[i].src
		merge := func(dst map[string]map[string]string, n, file string) {
			if dst[tu] == nil {
				dst[tu] = map[string]string{}
			}
			if old, ok := dst[tu][n]; !ok || file < old {
				dst[tu][n] = file
			}
		}
		for n, d := range defs {
			merge(all, n, d.File)
			if d.fn {
				merge(fns, n, d.File)
			}
		}
	}
	return
}

// cViewDefs is the file-scope definitions of every view of every C source (the jobs): name to the line of src/ that
// defines it. The checks that read the views share the compiled views (ppMemo).
func cViewDefs(ctx context.Context, t *fileTree, root, cc string) (views []allocViewDef, jobs []allocJob, out []map[string]cDef, err error) {
	r, err := LoadRecipe(filepath.Join(root, "src", "recipe"))
	if err != nil {
		return nil, nil, nil, fmt.Errorf("src/recipe does not load: %w", err)
	}
	if views, err = allocViewDefs(r); err != nil {
		return
	}
	flags := r.cflags(cc, "-O2", nil, "")
	jobs = allocJobs(t, r, views, false)
	out, err = allocPar(jobs, func(j allocJob) (map[string]cDef, error) {
		v, err := allocCompile(ctx, root, cc, flags, j.def, j.src)
		if err != nil {
			return nil, err
		}
		defs := cDefs(string(v.Text))
		for n, d := range defs {
			d.allocOrigin = v.Origins[d.Line]
			defs[n] = d
		}
		return defs, nil
	})
	return
}

func firstLines(s string, n int) string {
	l := strings.Split(s, "\n")
	if len(l) > n {
		l = l[:n]
	}
	return strings.Join(l, " | ")
}
