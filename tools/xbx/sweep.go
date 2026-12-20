package main

import (
	"errors"
	"path"
	"slices"
	"strings"
	"time"
)

// The console sweep (#700): `xbx gc` and `xbx seat release` call it with the seat held.
//   1. list the game root and class every entry (devroot.go): strays are reported and make the run fail;
//   2. move the old dev writers' files (scene_*.bin, telemNNNN.bin, recNNNN.inp, burst/, halo_hd.ini.old)
//      into h720dev/ (a rename, no byte is copied);
//   3. in every h720dev folder: delete orphan *.tmp, then the oldest entries over the folder's caps
//      (scenes named in a scene table are never rotated away), then the oldest of the rotating folders
//      while the volume is under the free-space floor;
//   4. with Wipe (seat release) empty h720dev/xbx, the agent scratch folder.

// RootItem is one game-root entry and its class.
type RootItem struct {
	Name  string `json:"name"`
	Size  uint32 `json:"size"`
	Dir   bool   `json:"dir"`
	Class string `json:"class"`
	To    string `json:"to,omitempty"`
}

// SweepOpts: Dry lists and changes nothing; Wipe empties the agent scratch folder; Protect names the
// scenes (without .bin) that rotation must keep.
type SweepOpts struct {
	Dry     bool
	Wipe    bool
	Protect map[string]bool
}

// SweepResult is what the sweep saw and did.
type SweepResult struct {
	Root    []RootItem `json:"root"`
	Strays  []RootItem `json:"strays"`
	Moved   []string   `json:"moved"`
	Removed []string   `json:"removed"`
	Wiped   int        `json:"wiped"`
	Notes   []string   `json:"notes"`
	Free    uint64     `json:"free"`
}

// missingFolder: the console says the folder is not there (an optional folder is fine without it).
func missingFolder(err error) bool {
	var je *JobError
	if errors.As(err, &je) {
		switch je.Status {
		case 0xC0000034, 0xC000003A, 0xC0000033:
			return true
		}
	}
	return false
}

// RenameDir moves a folder on the console (the target's parents are made).
func (s *Session) RenameDir(from, to string, deadline time.Time) error {
	return s.rename(from, to, 1, deadline)
}

// RmTree deletes a file, or a folder with everything below it.
func (s *Session) RmTree(e LsEntry) error {
	if !e.Dir {
		return s.Rm(e.Path, false, s.Soon())
	}
	es, err := s.Walk(e.Path, s.Soon())
	if err != nil {
		return err
	}
	for _, x := range es { // nothing of a tree that holds a saves folder is deleted, not even the files around it: the caller reports it as left
		if err := s.savesGuard(x.Path); err != nil {
			return xef("left alone, not deleted: %w", err)
		}
	}
	slices.SortFunc(es, func(a, b LsEntry) int { return len(b.Path) - len(a.Path) }) // deepest first
	for _, x := range es {
		if err := s.Rm(x.Path, x.Dir, s.Soon()); err != nil {
			return err
		}
	}
	return s.Rm(e.Path, true, s.Soon())
}

func (s *Session) runningScratch(e LsEntry) bool {
	if e.Dir || s.Hello.Tag == "" {
		return false
	}
	return strings.EqualFold(path.Base(normRemote(e.Path)), s.Hello.Tag+".xbe")
}

func sceneProtected(prot map[string]bool, f DevFolder, e LsEntry) bool {
	if f.Name == "boot" && !e.Dir && instKept(e.Path) { // #793: install's backup and staging files are never rotated out
		return true
	}
	if f.Name != "scenes" || e.Dir {
		return false
	}
	n := e.Path[strings.LastIndexByte(e.Path, '/')+1:]
	return prot[strings.TrimSuffix(n, ".bin")]
}

func (s *Session) rmNote(e LsEntry, dry bool, res *SweepResult) bool {
	if dry {
		return true
	}
	if err := s.RmTree(e); err != nil {
		res.Notes = append(res.Notes, xsp("%s: could not delete (%v)", e.Path, err))
		return false
	}
	return true
}

// rotateDev deletes the oldest entries of folder f (already listed in es) until at most maxEntries
// entries and maxBytes bytes (0: no byte cap) are left. It returns what it deleted and the entries
// that remain.
func (s *Session) rotateDev(f DevFolder, es []LsEntry, maxEntries int, maxBytes int64, o SweepOpts, res *SweepResult) []LsEntry {
	byAge(es)
	sz := map[string]int64{} // a folder counts with everything below it (xbx/ may hold folders)
	var total int64
	for _, e := range es {
		sz[e.Path] = int64(e.Size)
		if e.Dir && maxBytes > 0 {
			if w, err := s.Walk(e.Path, s.Soon()); err == nil {
				sz[e.Path] = 0
				for _, x := range w {
					if !x.Dir {
						sz[e.Path] += int64(x.Size)
					}
				}
			}
		}
		total += sz[e.Path]
	}
	for len(es) > 0 && (len(es) > maxEntries || (maxBytes > 0 && total > maxBytes)) {
		i := slices.IndexFunc(es, func(e LsEntry) bool {
			return !sceneProtected(o.Protect, f, e) && !(f.Name == "xbx" && s.runningScratch(e))
		})
		if i < 0 {
			res.Notes = append(res.Notes, xsp("%s/%s is over its cap (%d entries) and every entry is a listed scene: nothing rotated; remove a scene you no longer need", devRoot, f.Name, f.Entries))
			break
		}
		e := es[i]
		if !s.rmNote(e, o.Dry, res) {
			break
		}
		res.Removed = append(res.Removed, e.Path)
		total -= sz[e.Path]
		es = append(es[:i], es[i+1:]...)
	}
	return es
}

// MakeRoom rotates folder name so that `count` more entries of `bytes` bytes fit under its caps (a put).
func (s *Session) MakeRoom(name string, count int, bytes int64, prot map[string]bool) (*SweepResult, error) {
	f, ok := devFolder(name)
	if !ok {
		return nil, xef("no dev folder %q", name)
	}
	res := &SweepResult{}
	if f.Bytes > 0 && bytes > f.Bytes {
		return res, xef("%d bytes do not fit %s/%s (cap %d bytes)", bytes, devRoot, name, f.Bytes)
	}
	es, err := s.Ls(devRoot+"/"+name, s.Soon())
	if err != nil {
		if missingFolder(err) {
			return res, nil
		}
		return res, err
	}
	var mb int64
	if f.Bytes > 0 {
		mb = max(f.Bytes-bytes, 1)
	}
	me := max(f.Entries-count, 0)
	s.rotateDev(f, es, me, mb, SweepOpts{Protect: prot}, res)
	return res, nil
}

// Sweep runs the four steps above.
func (s *Session) Sweep(o SweepOpts) (*SweepResult, error) {
	res := &SweepResult{}
	root, err := s.Ls("", s.Soon())
	if err != nil {
		return nil, err
	}
	mirror := mirrorNames()
	legacyKept := 0
	for _, e := range root {
		cls, to := classifyRoot(e.Path, e.Dir, mirror)
		it := RootItem{Name: e.Path, Size: e.Size, Dir: e.Dir, Class: cls, To: to}
		res.Root = append(res.Root, it)
		switch cls {
		case clsStray:
			res.Strays = append(res.Strays, it)
		case clsLegacy:
			if !s.NewLayout() { // the running build still writes and reads these names: moving them would strand them (rollout, #700 review)
				legacyKept++
				continue
			}
			if !s.moveLegacy(e, to, o, res) {
				it.Class = clsStray
				res.Strays = append(res.Strays, it)
			}
		}
	}
	if legacyKept > 0 {
		res.Notes = append(res.Notes, xsp("%d old-layout file(s) stay in the root: the running build predates the h720dev folders (its symbols have no dd_room); the move runs once a build with #700 is deployed", legacyKept))
	}
	// orphans a cut copy leaves in the owned folders, then the caps
	if es, err := s.Ls("core", s.Soon()); err == nil {
		for _, e := range es {
			if !e.Dir && strings.EqualFold(e.Path, "core/core.tmp") {
				s.removeOrphan(e, o, res)
			}
		}
	} else if !missingFolder(err) {
		return res, err
	}
	for _, f := range devFolders {
		es, err := s.Ls(devRoot+"/"+f.Name, s.Soon())
		if err != nil {
			if missingFolder(err) {
				continue
			}
			return res, err
		}
		var keep []LsEntry
		for _, e := range es {
			if !e.Dir && strings.HasSuffix(strings.ToLower(e.Path), ".tmp") {
				s.removeOrphan(e, o, res)
				continue
			}
			keep = append(keep, e)
		}
		if f.Name == "xbx" && o.Wipe {
			for _, e := range keep {
				if s.runningScratch(e) {
					res.Notes = append(res.Notes, xsp("kept running scratch image %s (build %s)", e.Path, s.Hello.Tag))
					continue
				}
				if s.rmNote(e, o.Dry, res) {
					res.Wiped++
				}
			}
			continue
		}
		s.rotateDev(f, keep, f.Entries, f.Bytes, o, res)
	}
	if free, _, err := s.Df(s.Soon()); err == nil {
		res.Free = free
		if free < devFloor {
			s.underFloor(o, res)
		}
	}
	return res, nil
}

func (s *Session) removeOrphan(e LsEntry, o SweepOpts, res *SweepResult) {
	if s.rmNote(e, o.Dry, res) {
		res.Removed = append(res.Removed, e.Path)
	}
}

// moveLegacy renames a legacy root entry into h720dev. A burst folder moves folder by folder (the new
// burst folder may exist already). True when the entry is out of the root (or would be, with Dry).
func (s *Session) moveLegacy(e LsEntry, to string, o SweepOpts, res *SweepResult) bool {
	if e.Dir {
		kids, err := s.Ls(e.Path, s.Soon())
		if err != nil {
			res.Notes = append(res.Notes, xsp("%s: cannot list (%v)", e.Path, err))
			return false
		}
		ok := true
		for _, k := range kids {
			name := k.Path[strings.LastIndexByte(k.Path, '/')+1:]
			if !o.Dry {
				if err := s.RenameDir(k.Path, to+"/"+name, s.Soon()); err != nil {
					res.Notes = append(res.Notes, xsp("%s -> %s/%s failed (%v)", k.Path, to, name, err))
					ok = false
					continue
				}
			}
			res.Moved = append(res.Moved, k.Path+" -> "+to+"/"+name)
		}
		if ok && !o.Dry {
			if err := s.Rm(e.Path, true, s.Soon()); err != nil {
				res.Notes = append(res.Notes, xsp("%s: moved the contents, the empty folder stays (%v)", e.Path, err))
				return false
			}
		}
		return ok
	}
	if !o.Dry {
		if err := s.Rename(e.Path, to, s.Soon()); err != nil {
			res.Notes = append(res.Notes, xsp("%s -> %s failed (%v)", e.Path, to, err))
			return false
		}
	}
	res.Moved = append(res.Moved, e.Path+" -> "+to)
	return true
}

// underFloor drops the oldest entry of the rotating folders (xbx first) until the volume has its floor
// again or nothing is left to drop. A scene is never dropped for space.
func (s *Session) underFloor(o SweepOpts, res *SweepResult) {
	if o.Dry {
		res.Notes = append(res.Notes, xsp("the volume has %d MiB free, under the %d MiB floor: a real run drops the oldest dev files", res.Free>>20, devFloor>>20))
		return
	}
	for _, name := range []string{"xbx", "burst", "telem", "rec", "boot"} {
		for i := 0; i < 64; i++ {
			es, err := s.Ls(devRoot+"/"+name, s.Soon())
			if err != nil || len(es) == 0 {
				break
			}
			if name == "boot" { // #793: default.bak / default.new / default.rst are not dropped for space
				if es = slices.DeleteFunc(es, func(e LsEntry) bool { return instKept(e.Path) }); len(es) == 0 {
					break
				}
			}
			if name == "xbx" {
				if es = slices.DeleteFunc(es, s.runningScratch); len(es) == 0 {
					break
				}
			}
			byAge(es)
			if err := s.RmTree(es[0]); err != nil {
				res.Notes = append(res.Notes, xsp("%s: could not delete (%v)", es[0].Path, err))
				break
			}
			res.Removed = append(res.Removed, es[0].Path)
			free, _, err := s.Df(s.Soon())
			if err != nil {
				return
			}
			res.Free = free
			if free >= devFloor {
				return
			}
		}
	}
	res.Notes = append(res.Notes, xsp("the volume has %d MiB free, under the %d MiB floor, and no dev file is left to drop", res.Free>>20, devFloor>>20))
}

// Text is the report: every stray, what moved, what rotated.
func (r *SweepResult) Text() string {
	var b strings.Builder
	for _, m := range r.Moved {
		xfp(&b, "  moved   %s\n", m)
	}
	for _, m := range r.Removed {
		xfp(&b, "  removed %s (over its cap, or an orphan temp file)\n", m)
	}
	if r.Wiped > 0 {
		xfp(&b, "  wiped   %d entries of %s/xbx\n", r.Wiped, devRoot)
	}
	for _, n := range r.Notes {
		xfp(&b, "  note    %s\n", n)
	}
	if len(r.Strays) == 0 {
		xfp(&b, "console game root: clean (%d entries, all stock, boot chain or owned folders)\n", len(r.Root))
	} else {
		xfp(&b, "console game root: %d STRAY entries (neither in the mirror nor in the allowlist), owner or ticket decides; nothing was deleted:\n", len(r.Strays))
		for _, s := range r.Strays {
			d := ""
			if s.Dir {
				d = "/"
			}
			xfp(&b, "  stray   %s%s  %d bytes\n", s.Name, d, s.Size)
		}
	}
	return b.String()
}
