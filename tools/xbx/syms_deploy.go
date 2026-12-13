package main

import (
	"bufio"
	"os"
	"path"
	"path/filepath"
	"strings"
)

// #823: the symbols of every build xbx puts or relaunches are copied to agent/syms/<tag>/ (kept while that
// build is on the console: gc keeps the tags in xbx_console_tags.json, and caps the rest by size and age), and a
// relaunch refuses a target without the xbx link (a release build has none: the console goes silent).

// linkSymbol is the build's xbx link entry (src/dev/xl): present in dev and playtest builds, absent in release.
const linkSymbol = "xl_tick"

// xbeTag is the build name of an xbe path: the file name without ".xbe" ("h720dev/xbx/t823.xbe" -> "t823").
func xbeTag(p string) string {
	b := path.Base(strings.ReplaceAll(p, "\\", "/"))
	if !strings.HasSuffix(strings.ToLower(b), ".xbe") {
		return ""
	}
	return b[:len(b)-4]
}

// keepDeploySyms copies the .nm and .map of the build fileTag to agent/syms/<fileTag>/ (and <extra>/), looking
// next to the local file first, then in builds/. It reports whether a copy was made; a build without symbol files
// is not an error here (put of an xbe that is not one of ours).
func keepDeploySyms(localDir, fileTag string, extra ...string) bool {
	if fileTag == "" || !validTag.MatchString(fileTag) {
		return false
	}
	var dirs []string
	if localDir != "" {
		dirs = append(dirs, localDir)
	}
	if bd, err := buildsDir(); err == nil {
		dirs = append(dirs, bd)
	}
	for _, d := range dirs {
		if !exists(filepath.Join(d, fileTag+".nm")) && !exists(filepath.Join(d, fileTag+".map")) {
			continue
		}
		var tags []string
		for _, t := range extra {
			if t != "" && t != fileTag && validTag.MatchString(t) {
				tags = append(tags, t)
			}
		}
		return keepSymbols(d, fileTag, tags...) == nil
	}
	return false
}

// buildHasLink looks for the link symbol in the build's symbol files (durable copy, builds/, the FTP build).
// known is false when the build has no symbol file to look in.
func buildHasLink(fileTag string) (has, known bool) {
	if fileTag == "" || !validTag.MatchString(fileTag) {
		return false, false
	}
	bd, err := buildsDir()
	if err != nil {
		bd = filepath.Join(os.TempDir(), "xbx-no-builds")
	}
	for _, ext := range []string{".nm", ".map"} {
		p := symFile(bd, fileTag, ext)
		var syms []Sym
		err := scanFile(p, func(sc *bufio.Scanner) error {
			if ext == ".nm" {
				syms = parseNM(sc)
			} else {
				syms = parseMap(sc)
			}
			return sc.Err()
		})
		if err != nil {
			continue
		}
		known = true
		for _, s := range syms {
			if s.Name == linkSymbol {
				return true, true
			}
		}
	}
	return false, known
}

// ftagOr is the build file name when there is one, else the reported tag.
func ftagOr(fileTag, tag string) string {
	if fileTag != "" {
		return fileTag
	}
	return tag
}
