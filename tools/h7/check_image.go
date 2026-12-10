package main

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"strings"
	"time"
)

// The checks of the build stage that read what the build made (#749, S4 of #734): cave, release, dev-cap, folders.
// dpath and isa have their own files. All declare Needs: "build".

func init() {
	registerCheck(&Check{
		ID:     "cave",
		Short:  "every flavour fits its cave (C module + asm); the room left is shown",
		Rule:   "D-arch-13 (the cave grows as needed; flavours.tsv)",
		Inputs: buildInputs,
		Needs:  "build",
		Budget: 5 * time.Second,
		Run:    checkCave,
	})
	registerCheck(&Check{
		ID:     "release",
		Short:  "the release image is identical to main's (sha), or the delta in bytes against a cached main build",
		Rule:   "release bytes are reported on the ticket (D-arch-13); #734 S4",
		Inputs: buildInputs,
		Needs:  "build",
		Budget: 5 * time.Second,
		Run:    checkRelease,
	})
	registerCheck(&Check{
		ID:     "dev-cap",
		Short:  "the dev region cap (DV_CAP) is in the playtest and dev images and holds their static dev image",
		Rule:   "D-arch-237, D-proc-232 Q4 (src/recipe/memory.tsv dev_region_bytes). The static dev image is a recipe constraint (dv_img = cave - cave_release, set by 10_core_hooks.asm) plus the cave bytes measured on the built images; peak use is hardware evidence (xbx telem)",
		Inputs: buildInputs,
		Needs:  "build",
		Budget: 15 * time.Second,
		Run:    checkDevCap,
	})
	registerCheck(&Check{
		ID:     "folders",
		Short:  "the release build opens neither src/dev nor src/playtest (read from the -MD dependency files)",
		Rule:   "D-arch-238 (release, playtest, dev); replaces the build-folders cargo test",
		Inputs: buildInputs,
		Needs:  "build",
		Budget: 5 * time.Second,
		Run:    checkFolders,
	})
}

func checkCave(ctx context.Context, e *Env) ([]Finding, error) {
	st, err := needStage(e)
	if err != nil {
		return nil, err
	}
	var out []Finding
	for _, fb := range st.Head {
		var co *caveOverflow
		switch {
		case errors.As(fb.Err, &co):
			what := "the cave needs"
			if co.what != "" {
				what = "the C module (occ.bin) needs"
			}
			out = append(out, Finding{File: "src/recipe/flavours.tsv", Rule: "cave",
				Msg: fmt.Sprintf("%s: cave overflow by %d bytes (0x%x): %s 0x%x, its room is 0x%x", fb.Name, co.over, co.over, what, co.used, co.room),
				Fix: fmt.Sprintf("(D-arch-13) grow cave_o2 (cave_o3 for O3) of %s in src/recipe/flavours.tsv by at least that, page aligned", fb.Name)})
		case fb.Err == nil:
			e.Note("cave", "%s", fitLine(fb.Name, fb.A.CaveRS, fb.A.CaveUsed))
		}
	}
	return out, nil
}

func checkRelease(ctx context.Context, e *Env) ([]Finding, error) {
	st, err := needStage(e)
	if err != nil {
		return nil, err
	}
	rel := st.head("release")
	if rel == nil || rel.A == nil {
		return nil, nil // the release did not build: the build and cave checks say so
	}
	hsha := sha256hex(rel.A.Xbe)
	if st.SameTree {
		e.Note("release", "release: identical to main (sha256 %s; src/ is the same tree)", short(hsha))
		return nil, nil
	}
	if st.Base == nil || st.Base.Err != nil || st.Base.A == nil {
		why := "no build of main"
		if st.Base != nil && st.Base.Err != nil {
			why = firstLines(st.Base.Err.Error(), 6)
		}
		return nil, fmt.Errorf("main's release build is not available: %s", why)
	}
	bsha := sha256hex(st.Base.A.Xbe)
	if bsha == hsha {
		e.Note("release", "release: identical to main (sha256 %s; main %s)", short(hsha), st.Base.how())
		return nil, nil
	}
	// the cave is laid out as asm part, padding, C module: the whole-cave size hides small changes, so the two parts
	// are reported on their own, and a differing sha never reads as +0 B alone
	da := rel.A.AsmUsed - st.Base.A.AsmUsed
	dc := rel.A.OccSize - st.Base.A.OccSize
	lead := fmt.Sprintf("%+d B vs main", da+dc)
	if da+dc == 0 {
		lead = "differs from main, same size"
	}
	e.Note("release", "release: %s (asm %+d B, C module %+d B; cave used 0x%x -> 0x%x; sha256 %s -> %s; main %s)",
		lead, da, dc, st.Base.A.CaveUsed, rel.A.CaveUsed, short(bsha), short(hsha), st.Base.how())
	return nil, nil
}

func checkDevCap(ctx context.Context, e *Env) ([]Finding, error) {
	st, err := needStage(e)
	if err != nil {
		return nil, err
	}
	capB := st.Recipe.DevRegionBytes
	var out []Finding
	bad := func(msg, fix string) {
		out = append(out, Finding{File: "src/recipe/memory.tsv", Rule: "dev-cap", Msg: msg, Fix: fix})
	}
	rel := st.head("release")
	for _, fb := range st.Head {
		if !fb.sp.on["playtest"] || fb.A == nil {
			continue
		}
		a, sp := fb.A, fb.sp
		want := fmt.Sprintf("DV_CAP=%d", capB)
		if !contains(sp.defines, want) {
			bad(fmt.Sprintf("%s is built without -D%s", fb.Name, want), "the -D list of a dev flavour carries DV_CAP from memory.tsv dev_region_bytes (tools/h7/info.go cDefines)")
		}
		for _, s := range []string{"dv_img", "dv_mem", "dv_refused"} {
			if !bytes.Contains(a.Syms, []byte("OCC_"+s+" equ ")) {
				bad(fmt.Sprintf("%s: %s is not in the image", fb.Name, s), "src/dev/dv_mem.c owns the cap counters; they must be in every playtest and dev image")
			}
		}
		// the static dev image: the cave bytes the dev image adds over the release one (dv_img, stored by 10_core_hooks.asm)
		img := sp.cave
		if rel != nil && rel.sp != nil {
			img = sp.cave - rel.sp.cave
		}
		if img > capB {
			bad(fmt.Sprintf("%s: the static dev image is %d B, over the cap of %d B", fb.Name, img, capB), "shrink the dev cave, or raise dev_region_bytes with an owner line (D-arch-237)")
		}
		// measured on the built images too: the bytes this flavour's cave really uses over the release's
		used := int64(0)
		if rel != nil && rel.A != nil {
			used = a.CaveUsed - rel.A.CaveUsed
			if used > capB {
				bad(fmt.Sprintf("%s: the dev flavour uses %d B more cave than the release, over the cap of %d B", fb.Name, used, capB), "shrink the dev code, or raise dev_region_bytes with an owner line (D-arch-237)")
			}
		}
		// the cap constant is in the image: the compare of dv_take is compiled into the dv_* code
		found, err := capInImage(ctx, fb, capB)
		if err != nil {
			return nil, fmt.Errorf("%s: %v", fb.Name, err)
		}
		if !found {
			bad(fmt.Sprintf("%s: the cap %d (0x%x) is not in the dv_* code of the image", fb.Name, capB, capB), "the image does not enforce the cap the recipe says: check -DDV_CAP and dv_take in src/dev/dv_mem.c")
		}
		e.Note("dev-cap", "dev-cap %s: DV_CAP %d in the image, static dev image %d B by the recipe (cave - cave_release, what dv_img is set to), %d B measured on the images (%.1f%% of the cap)", fb.Name, capB, img, used, 100*float64(img)/float64(capB))
	}
	return out, nil
}

// capInImage looks for the 32-bit constant cap inside the functions dv_* of the linked C module, read from the image.
func capInImage(ctx context.Context, fb *flavBuild, capB int64) (bool, error) {
	a, sp := fb.A, fb.sp
	if len(a.Elf) == 0 {
		return false, errors.New("the build left no linked C module (cache entry without elf)")
	}
	dir, err := os.MkdirTemp("", "h7-cap-")
	if err != nil {
		return false, err
	}
	defer os.RemoveAll(dir)
	elf := filepath.ToSlash(filepath.Join(dir, "occ.elf"))
	if err := os.WriteFile(elf, a.Elf, 0o644); err != nil {
		return false, err
	}
	symtab, err := runTool(ctx, "", sp.tc.prog("objdump"), "-t", elf)
	if err != nil {
		return false, err
	}
	off := sp.r.occOff(sp.defines)
	occVA := sp.r.Image.Org + off
	var needle [4]byte
	binary.LittleEndian.PutUint32(needle[:], uint32(capB))
	n := 0
	for _, f := range isaFunctions(symtab) {
		if !strings.HasPrefix(f.name, "dv_") {
			continue
		}
		n++
		lo := a.Raw + off + (f.va - occVA)
		if lo < 0 || lo+f.size > int64(len(a.Xbe)) {
			return false, fmt.Errorf("function %s lies outside the image", f.name)
		}
		if bytes.Contains(a.Xbe[lo:lo+f.size], needle[:]) {
			return true, nil
		}
	}
	if n == 0 {
		return false, errors.New("no dv_* function in the linked module")
	}
	return false, nil
}

// depOpenedDirs are the source folders a release build must not open.
var depOpenedDirs = []string{"src/dev/", "src/playtest/"}

func checkFolders(ctx context.Context, e *Env) ([]Finding, error) {
	st, err := needStage(e)
	if err != nil {
		return nil, err
	}
	fb := st.head("release")
	if fb == nil || fb.A == nil {
		return nil, nil
	}
	if len(fb.A.Deps) == 0 {
		return nil, errors.New("the release build recorded no dependency files; refusing an empty scan")
	}
	var out []Finding
	n, inSrc := 0, 0
	for _, l := range strings.Split(strings.TrimSpace(string(fb.A.Deps)), "\n") {
		n++
		p := path.Clean(l)
		if strings.HasPrefix(p, "src/") {
			inSrc++
		} else if (strings.HasPrefix(p, "/") || (len(p) > 2 && p[1] == ':')) && strings.Contains(strings.ToLower(p), "/src/") {
			// an absolute path that still has /src/ in it: it was not made relative to this checkout, so the
			// prefix test above cannot judge it
			return nil, fmt.Errorf("dependency %s is an absolute path that contains /src/ (not relative to %s); the folders check cannot judge it", p, st.Root)
		}
		for _, d := range depOpenedDirs {
			if strings.HasPrefix(p, d) {
				out = append(out, Finding{File: p, Rule: "folders",
					Msg: "the release build opens " + p,
					Fix: "the release must not include or compile anything under " + strings.TrimSuffix(d, "/") + ": put the #include or %include under #ifdef PLAYTEST / TELEM (%ifdef in asm), or move the file out of the release build"})
			}
		}
	}
	if inSrc == 0 {
		return nil, fmt.Errorf("none of the %d dependencies of the release build is under src/; the dependency list is not what the build opened", n)
	}
	e.Note("folders", "folders release: %d files opened (%d under src/), %d under src/dev or src/playtest", n, inSrc, len(out))
	return out, nil
}
