package main

import (
	"bufio"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
)

// The trash (#788, D-proc-239/240): archive/trash/DATE/ holds what h7 tidy moved, with .manifest.tsv saying where
// each item came from (name, project-relative origin, bytes, moved unix time, rule). A move is a rename, so
// a restore gives back the same bytes. Only expireTrash deletes for good, and only DATE folders past the table's age.

const trashDateFmt = "2006-01-02"

const manifestName = ".manifest.tsv"

type trashItem struct {
	Name, Orig, Rule string
	Size, At         int64
}

func trashDir(project string) string { return filepath.Join(project, "archive", "trash") }

// trashMove renames src into today's trash folder and records it. A name taken already gets .2, .3 ...
func trashMove(project string, now time.Time, src, rule string, size int64) (string, error) {
	rel, err := filepath.Rel(project, src)
	if err != nil || strings.HasPrefix(rel, "..") {
		return "", fmt.Errorf("%s is outside the project", src)
	}
	day := filepath.Join(trashDir(project), now.Format(trashDateFmt))
	if err := os.MkdirAll(day, 0o755); err != nil {
		return "", err
	}
	name := filepath.Base(src)
	dst := filepath.Join(day, name)
	for i := 2; ; i++ {
		if _, err := os.Lstat(dst); os.IsNotExist(err) {
			break
		}
		name = fmt.Sprintf("%s.%d", filepath.Base(src), i)
		dst = filepath.Join(day, name)
	}
	// the manifest line first: a crash between the two steps leaves a line with no item, never an item with no line
	f, err := os.OpenFile(filepath.Join(day, manifestName), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		return "", err
	}
	_, werr := fmt.Fprintf(f, "%s\t%s\t%d\t%d\t%s\n", name, filepath.ToSlash(rel), size, now.Unix(), rule)
	f.Close()
	if werr != nil {
		return "", werr
	}
	if err := os.Rename(src, dst); err != nil {
		dropManifestLine(filepath.Join(day, manifestName), name)
		return "", err
	}
	return filepath.ToSlash(filepath.Join(now.Format(trashDateFmt), name)), nil
}

func readManifest(path string) []trashItem {
	f, err := os.Open(path)
	if err != nil {
		return nil
	}
	defer f.Close()
	var out []trashItem
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		p := strings.Split(sc.Text(), "\t")
		if len(p) < 5 {
			continue
		}
		sz, _ := strconv.ParseInt(p[2], 10, 64)
		at, _ := strconv.ParseInt(p[3], 10, 64)
		out = append(out, trashItem{Name: p[0], Orig: p[1], Size: sz, At: at, Rule: p[4]})
	}
	return out
}

func dropManifestLine(path, name string) {
	items := readManifest(path)
	var b strings.Builder
	for _, it := range items {
		if it.Name != name {
			fmt.Fprintf(&b, "%s\t%s\t%d\t%d\t%s\n", it.Name, it.Orig, it.Size, it.At, it.Rule)
		}
	}
	if b.Len() == 0 {
		os.Remove(path)
		return
	}
	os.WriteFile(path, []byte(b.String()), 0o644)
}

// restoreTrash puts ITEM (DATE/NAME, or NAME for the newest day that has it) back where it came from.
func restoreTrash(project, item string) (string, error) {
	item = filepath.ToSlash(item)
	var day, name string
	if i := strings.Index(item, "/"); i > 0 {
		day, name = item[:i], item[i+1:]
	} else {
		name = item
		days, _ := os.ReadDir(trashDir(project))
		var ds []string
		for _, d := range days {
			if d.IsDir() {
				ds = append(ds, d.Name())
			}
		}
		sort.Sort(sort.Reverse(sort.StringSlice(ds)))
		for _, d := range ds {
			for _, it := range readManifest(filepath.Join(trashDir(project), d, manifestName)) {
				if it.Name == name {
					day = d
					break
				}
			}
			if day != "" {
				break
			}
		}
	}
	if _, derr := time.Parse(trashDateFmt, day); derr != nil || name == "" || strings.ContainsAny(name, `\/`) {
		return "", fmt.Errorf("no trash item %q (h7 tidy --list shows them)", item)
	}
	mf := filepath.Join(trashDir(project), day, manifestName)
	var found *trashItem
	for _, it := range readManifest(mf) {
		if it.Name == name {
			it := it
			found = &it
		}
	}
	if found == nil {
		return "", fmt.Errorf("no trash item %q (h7 tidy --list shows them)", item)
	}
	dest := filepath.Join(project, filepath.FromSlash(found.Orig))
	if rel, err := filepath.Rel(project, dest); err != nil || strings.HasPrefix(rel, "..") {
		return "", fmt.Errorf("the manifest names %q outside the project: not restored", found.Orig)
	}
	src := filepath.Join(trashDir(project), day, name)
	if _, err := os.Lstat(src); err != nil {
		return "", fmt.Errorf("%s is not in the trash any more", item)
	}
	if _, err := os.Lstat(dest); err == nil {
		return "", fmt.Errorf("%s exists already: not overwritten (move it away, then restore again)", found.Orig)
	}
	if err := os.MkdirAll(filepath.Dir(dest), 0o755); err != nil {
		return "", err
	}
	if err := os.Rename(src, dest); err != nil {
		return "", err
	}
	dropManifestLine(mf, name)
	return found.Orig, nil
}

// listTrash is every trashed item, newest day first.
func listTrash(project string) []struct {
	Day string
	trashItem
} {
	var out []struct {
		Day string
		trashItem
	}
	days, _ := os.ReadDir(trashDir(project))
	for i := len(days) - 1; i >= 0; i-- {
		if !days[i].IsDir() {
			continue
		}
		for _, it := range readManifest(filepath.Join(trashDir(project), days[i].Name(), manifestName)) {
			out = append(out, struct {
				Day string
				trashItem
			}{days[i].Name(), it})
		}
	}
	return out
}

// rmTree deletes a tree without ever following a link: a junction or symlink is unlinked, its target is not touched.
func rmTree(p string) error {
	fi, err := os.Lstat(p)
	if err != nil {
		return err
	}
	if fi.IsDir() && fi.Mode()&(os.ModeSymlink|os.ModeIrregular) == 0 {
		ents, err := os.ReadDir(p)
		if err != nil {
			return err
		}
		for _, e := range ents {
			if err := rmTree(filepath.Join(p, e.Name())); err != nil {
				return err
			}
		}
	}
	return os.Remove(p)
}

func isLink(m fs.FileMode) bool { return m&(os.ModeSymlink|os.ModeIrregular) != 0 }
