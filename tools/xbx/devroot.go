package main

import (
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

// The console's game root and the dev root (#700, D-proc-216 / D-proc-218).
//
// Everything a dev build or xbx writes on the console lives under D:\h720dev\<folder>, each folder
// with a cap and an oldest-first rotation. The game root keeps the stock install, the boot chain by
// its fixed names and the folders other modules already own. xbx refuses to write anywhere else
// (checkPutName) and its gc lists whatever else it finds there (classifyRoot).
//
// The caps below are the console's too: src/dev/devdir.c has the same numbers and
// TestDevCapsMatchConsole fails when the two files disagree.

// devRoot is the one dev folder in the game root.
const devRoot = "h720dev"

// devFloor is the free space the console keeps (xw.c XW_FLOOR, shotfs.c SS_FLOOR). The sweep drops
// the oldest dev files when the volume is under it.
const devFloor = 64 << 20

// DevFolder is one owning folder under devRoot.
type DevFolder struct {
	Name    string
	Entries int    // most entries (files, or folders for burst) kept after a sweep
	Bytes   int64  // most bytes kept (0: no byte cap)
	PutOK   bool   // `xbx put` may write here
	Writer  string // who writes it
}

var devFolders = []DevFolder{
	{"scenes", 32, 0, true, "console tl_scene_do (xbx scene save / load), xbx bundle replay"},
	{"telem", 20, 0, false, "console telem_file_tick (telemNNNN.bin, a capture the PC did not hear)"},
	{"rec", 20, 0, true, "console input recorder (recNNNN.inp); a played file may be put here"},
	{"burst", 6, 0, false, "console burst.c (NNNN\\ folders of the AA frame burst)"},
	{"boot", 4, 0, false, "xbx install (default.new, default.bak, default.rst: never rotated, #793), halo_hd.ini.old"},
	{"xbx", 64, 256 << 20, true, "xbx put (agent scratch, wiped at seat release)"},
}

func devFolder(name string) (DevFolder, bool) {
	for _, f := range devFolders {
		if f.Name == name {
			return f, true
		}
	}
	return DevFolder{}, false
}

// What the game root may hold (lower case). Anything else is a stray.
var (
	// the boot chain and its settings: fixed names the modchip, the boot guard and the ini loader open
	rootBootNames = []string{"dev.xbe", "good.xbe", "test.xbe", "rescue.xbe", "h720boot.flg", "halo_hd.ini"}
	// fixed names a build opens by itself before or without any folder logic, each bounded (why: see docs/modules/filesystem.md)
	rootFixedNames = []string{"h720ini.bad", "debug.log", "crash.log", "replay.dwb"}
	// the owner kept these two old mod images (D-proc-218)
	rootOwnerKept = []string{"defaultv1.xbe", "defaultnewcavev2.xbe"}
	// the stock install when the mirror (Halo 720p/) cannot be read
	rootStock = []string{"default.xbe", "default.xbe_orig", "default_hdd_patched.xbe", "default.tbn", "fanart.jpg", "icon.png", "maps", "bink", "xdemos", "_resources"}
	// folders owned by other modules, each with its own cap (shotfs.c, dw_boot.c, core save)
	rootOwned = []string{devRoot, "screenshots", "bugs", "crashes", "core", savesRoot}
)

// savesRoot is the player's saves folder in the game root (#778, D-arch-252): the game's whole U: and T: drives (src/sv.c).
// It holds profiles and campaign saves nobody can rebuild, so xbx never deletes in it by itself: every delete goes through
// Session.Rm, which refuses it unless the command gave the extra flag (rm --delete-saves).
const savesRoot = "saves"

// isSavesPath says whether the remote path n is, or is inside, a folder named saves anywhere under the game root (any part, any case): saves/UDATA, h720dev/xbx/saves/a,
// and h720dev/../saves (the parts are looked at before any dot-dot is resolved, so it cannot hide).
func isSavesPath(n string) bool {
	for _, p := range strings.Split(normRemote(n), "/") {
		if strings.EqualFold(p, savesRoot) {
			return true
		}
	}
	return false
}

// errSavesProtected is the refusal of a delete in the saves folder.
func errSavesProtected(n string) error {
	return fmt.Errorf("%q is in the saves folder (%s/). It holds the player's saves and xbx does not delete in it; rm --delete-saves PATH does, on purpose", n, savesRoot)
}

func inList(l []string, s string) bool {
	for _, x := range l {
		if x == s {
			return true
		}
	}
	return false
}

// mirrorNames is the top level of the PC mirror of the stock install (Halo 720p/), lower case.
func mirrorNames() map[string]bool {
	m := map[string]bool{}
	for _, n := range rootStock {
		m[n] = true
	}
	if r, err := projectRoot(); err == nil {
		if es, err := os.ReadDir(filepath.Join(r, "Halo 720p")); err == nil {
			for _, e := range es {
				m[strings.ToLower(e.Name())] = true
			}
		}
	}
	return m
}

var (
	reLegacyScene = regexp.MustCompile(`^scene_([A-Za-z0-9_-]{1,32})\.bin$`)
	reLegacyTelem = regexp.MustCompile(`^telem[0-9]{4}\.bin$`)
	reLegacyRec   = regexp.MustCompile(`^rec[0-9]{4}\.inp$`)
)

// Root classes.
const (
	clsStock  = "stock"  // in the mirror
	clsBoot   = "boot"   // the boot chain and fixed-name files
	clsOwned  = "owned"  // a folder with an owner and a cap
	clsLegacy = "legacy" // an old dev writer's file: the sweep moves it into h720dev
	clsStray  = "stray"  // anything else
)

// classifyRoot says what a game-root entry is. For a legacy file it also gives the new home.
func classifyRoot(name string, dir bool, mirror map[string]bool) (class, moveTo string) {
	l := strings.ToLower(name)
	switch {
	case mirror[l]:
		return clsStock, ""
	case inList(rootBootNames, l), inList(rootFixedNames, l), inList(rootOwnerKept, l):
		return clsBoot, ""
	case dir && inList(rootOwned, l):
		return clsOwned, ""
	case !dir && reLegacyScene.MatchString(name):
		return clsLegacy, devRoot + "/scenes/" + reLegacyScene.FindStringSubmatch(name)[1] + ".bin"
	case !dir && reLegacyTelem.MatchString(name):
		return clsLegacy, devRoot + "/telem/" + name
	case !dir && reLegacyRec.MatchString(name):
		return clsLegacy, devRoot + "/rec/" + name
	case dir && l == "burst":
		return clsLegacy, devRoot + "/burst"
	case !dir && l == "halo_hd.ini.old":
		return clsLegacy, devRoot + "/boot/halo_hd.ini.old"
	}
	return clsStray, ""
}

// checkPutName is the write guard of `xbx put`: a file goes to the game root only under a boot-chain
// name (and replay.dwb, which dw_input.c opens by that name), everything else under
// h720dev/<folder>/ where the folder takes puts.
func checkPutName(remote string) error {
	n := normRemote(remote)
	l := strings.ToLower(n)
	if !strings.Contains(l, "/") {
		if inList(rootBootNames, l) || l == "replay.dwb" {
			return nil
		}
		return fmt.Errorf("%q would be a new file in the game root. The root keeps the stock install and the boot chain (%s); put your file under %s/xbx/ (agent scratch, wiped at seat release) or another owning folder", n, strings.Join(rootBootNames, ", "), devRoot)
	}
	parts := strings.Split(l, "/")
	if parts[0] != devRoot {
		return fmt.Errorf("%q is outside %s/: xbx writes only under %s/<folder>/ (%s)", n, devRoot, devRoot, putFolders())
	}
	if len(parts) < 3 {
		return fmt.Errorf("%q: name a file inside one of %s/<folder>/ (%s)", n, devRoot, putFolders())
	}
	f, ok := devFolder(parts[1])
	if !ok || !f.PutOK {
		return fmt.Errorf("%q: %s/%s takes no puts (%s)", n, devRoot, parts[1], putFolders())
	}
	return nil
}

func putFolders() string {
	var l []string
	for _, f := range devFolders {
		if f.PutOK {
			l = append(l, f.Name)
		}
	}
	return "folders that take a put: " + strings.Join(l, ", ")
}

// byAge sorts entries oldest first: by write time (an empty time first), then by name (the console's
// numbered names sort in the order they were written).
func byAge(es []LsEntry) {
	sort.SliceStable(es, func(i, j int) bool {
		if es[i].MTime != es[j].MTime {
			return es[i].MTime < es[j].MTime
		}
		return es[i].Path < es[j].Path
	})
}

// savesGuard refuses a delete or a rename that touches the saves folder (a rename moves over an existing target, so it can destroy a save too),
// unless the command was given the extra flag.
func (s *Session) savesGuard(paths ...string) error {
	if s.AllowSaves {
		return nil
	}
	for _, p := range paths {
		if isSavesPath(p) {
			return errSavesProtected(p)
		}
	}
	return nil
}
