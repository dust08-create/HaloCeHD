package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// xbx install (#793, D-proc-241): put a build in as the console's default.xbe, and put the old one back.
//
// Console names (all relative to D:\):
//
//	default.xbe                   the target. Only a rename onto it is allowed by the dev build's guard (xw.c xw_prot, mode 2).
//	h720dev/boot/default.new      the staging copy of the new build (put writes default.new.tmp first, checks the crc, renames)
//	h720dev/boot/default.bak      the ONE backup of the file that was default.xbe (a console-side copy, crc checked)
//	h720dev/boot/default.rst      the staging copy of a restore (a copy of default.bak or of default.xbe_orig)
//
// default.xbe_orig, default_hdd_patched.xbe, defaultv1.xbe, the saves and halo_hd.ini are never written: the only reads are
// hashes, and default.xbe_orig as the source of a copy for --stock.
const (
	instTarget  = "default.xbe"
	instOld     = "default.xbe.old" // what the console's rename-over leaves when it is cut in the middle (xw.c xw_rename_over)
	instNew     = devRoot + "/boot/default.new"
	instBak     = devRoot + "/boot/default.bak"
	instBak2    = devRoot + "/boot/default.bak2" // the backup before the last one: default.bak moves here when the next install replaces it
	instRst     = devRoot + "/boot/default.rst"
	instStock   = "default.xbe_orig"
	kernelProbe = 0x80010000 // the first bytes of the kernel image: 4d5a7800 is ours (it refuses disk writes for now), 4d5a9000 the others
)

// instKept says whether a file under h720dev/boot is one install keeps across the sweep's rotation and its floor drops.
func instKept(path string) bool {
	switch strings.ToLower(normRemote(path)) {
	case instNew, instBak, instBak2, instRst:
		return true
	}
	return false
}

// instImage is a build to install: builds/TAG.xbe with its builds/TAG.json.
type instImage struct {
	Tag     string
	Path    string
	Size    int64
	CRC     uint32
	Flavour string
	Dev     bool // the build has the xl link (xbx can reach it after the restart)
}

// instError is a failure with the exit class the command maps it to.
type instError struct {
	Code string // refusal code, or "" for a failure
	Msg  string
	Down bool // the console stopped answering
	Err  error
}

func (e *instError) Error() string { return e.Msg }
func (e *instError) Unwrap() error { return e.Err }

func refuseInst(code, f string, a ...any) *instError {
	return &instError{Code: code, Msg: fmt.Sprintf(f, a...)}
}
func failInst(f string, a ...any) *instError { return &instError{Msg: fmt.Sprintf(f, a...)} }

// instBuildDirs are the folders a TAG is looked for in, in order: XBX_BUILDS, else the builds folder above the working directory
// (a worktree's own, when the command runs inside it), then the project checkout's builds folder.
func instBuildDirs() []string {
	var out []string
	if d, err := buildsDir(); err == nil {
		out = append(out, d)
	}
	if r, err := projectRoot(); err == nil {
		d := filepath.Join(r, "HaloCeHD", "builds")
		if len(out) == 0 || filepath.Clean(out[0]) != filepath.Clean(d) {
			out = append(out, d)
		}
	}
	return out
}

// resolveInstall finds the image: TAG in the build folders, or a path to an .xbe (its .json beside it).
func resolveInstall(arg string, allowDirty, release bool) (*instImage, error) {
	var xbe string
	if strings.ContainsAny(arg, `/\`) || strings.HasSuffix(strings.ToLower(arg), ".xbe") {
		xbe = arg
		if _, err := os.Stat(xbe); err != nil {
			return nil, refuseInst("bad-image", "no file %s", arg)
		}
	} else {
		if !allDigitsOrWord(arg) {
			return nil, refuseInst("bad-image", "tag %q: letters, digits, - and _ only", arg)
		}
		for _, d := range instBuildDirs() {
			if p := filepath.Join(d, arg+".xbe"); exists(p) {
				xbe = p
				break
			}
		}
		if xbe == "" {
			return nil, refuseInst("bad-image", "no builds/%s.xbe (looked in: %s); build it first, or give the path of the .xbe", arg, strings.Join(instBuildDirs(), ", "))
		}
	}
	jp := strings.TrimSuffix(xbe, filepath.Ext(xbe)) + ".json"
	b, err := os.ReadFile(jp)
	if err != nil {
		return nil, refuseInst("no-record", "no %s beside the image: only a build of the build tool is installed", filepath.Base(jp))
	}
	var meta struct {
		Tag    string `json:"tag"`
		Dirty  bool   `json:"dirty"`
		SHA256 string `json:"xbe_sha256"`
		Flags  struct {
			Dev     bool   `json:"dev"`
			Flavour string `json:"flavour"`
		} `json:"flags"`
	}
	if err := json.Unmarshal(b, &meta); err != nil {
		return nil, refuseInst("no-record", "%s: %v", filepath.Base(jp), err)
	}
	img := &instImage{Tag: meta.Tag, Path: xbe, Flavour: meta.Flags.Flavour, Dev: meta.Flags.Dev || meta.Flags.Flavour == "dev"}
	if img.Tag == "" {
		img.Tag = strings.TrimSuffix(filepath.Base(xbe), filepath.Ext(xbe))
	}
	switch meta.Flags.Flavour {
	case "dev", "playtest":
	case "release":
		if !release {
			return nil, refuseInst("release", "%s is a release build: after it xbx cannot reach the console any more (no xl link) and the way back is FTP. --release installs it anyway", img.Tag)
		}
	default:
		return nil, refuseInst("bad-flavour", "%s.json says flavour %q: only dev, playtest (and release with --release) builds are installed", img.Tag, meta.Flags.Flavour)
	}
	if meta.Dirty && !allowDirty {
		return nil, refuseInst("dirty", "%s.json says the tree was dirty: a scratch build is not installed (--allow-dirty overrides)", img.Tag)
	}
	raw, err := os.ReadFile(xbe)
	if err != nil {
		return nil, refuseInst("bad-image", "%v", err)
	}
	if len(raw) < 1<<20 || string(raw[:4]) != "XBEH" {
		return nil, refuseInst("bad-image", "%s is not an xbe image (%d bytes)", xbe, len(raw))
	}
	if meta.SHA256 != "" {
		h := sha256.Sum256(raw)
		if !strings.EqualFold(hex.EncodeToString(h[:]), meta.SHA256) {
			return nil, refuseInst("record-mismatch", "%s does not match its record %s (sha256 differs): the file changed after the build", filepath.Base(xbe), filepath.Base(jp))
		}
	}
	img.Size, img.CRC, err = crcFile(xbe)
	if err != nil {
		return nil, refuseInst("bad-image", "%v", err)
	}
	return img, nil
}

// ourKernel says whether the console runs our own kernel (it refuses disk writes for now): the first bytes of the image at kernelProbe.
func (s *Session) ourKernel() bool {
	r, err := s.X.Peek([]PeekReq{{Addr: kernelProbe, Len: 4}}, s.Soon())
	if err != nil || len(r) != 1 || r[0].Status != 0 || len(r[0].Data) < 4 {
		return false // unreadable: the other kernels answer too, so go on; the console refuses the write itself if it must
	}
	d := r[0].Data
	return d[0] == 0x4d && d[1] == 0x5a && d[2] == 0x78 && d[3] == 0x00
}

type fileInfo struct {
	OK   bool
	CRC  uint32
	Size uint32
}

func (f fileInfo) is(crc uint32, size int64) bool {
	return f.OK && f.CRC == crc && int64(f.Size) == size
}
func (f fileInfo) same(o fileInfo) bool { return f.OK && o.OK && f.CRC == o.CRC && f.Size == o.Size }

func (s *Session) info(path string) (fileInfo, error) {
	crc, size, ok, err := s.HashIf(path, s.Soon())
	return fileInfo{ok, crc, size}, err
}

// InstallStep is one line of the report.
type InstallStep struct {
	Step string `json:"step"`
	Note string `json:"note,omitempty"`
}

// InstallResult is what install or restore did.
type InstallResult struct {
	State  string        `json:"state"` // installed, already, restored
	CRC    string        `json:"crc32"`
	Size   int64         `json:"size"`
	Steps  []InstallStep `json:"steps"`
	Backup string        `json:"backup,omitempty"` // what the backup holds after the command: "this-run", "kept", "none"
}

func (r *InstallResult) say(step, f string, a ...any) {
	r.Steps = append(r.Steps, InstallStep{step, fmt.Sprintf(f, a...)})
}

// instMapErr turns a console failure into the one line that says where things stand.
func instMapErr(err error, where string) *instError {
	if err == nil {
		return nil
	}
	if errorsIsDown(err) {
		return &instError{Down: true, Err: err, Msg: fmt.Sprintf("the console stopped answering at %s; run the same command again: it looks at what is on the disk and finishes or repairs", where)}
	}
	var je *JobError
	if errors.As(err, &je) {
		switch je.Status {
		case stProt:
			if where == "the rename onto default.xbe" {
				return &instError{Err: err, Msg: "the running dev build predates the install guard and refuses the rename onto default.xbe (protected name). Nothing changed. Put the new build to h720dev/xbx/NAME.xbe (xbx put), start it with xbx relaunch h720dev/xbx/NAME.xbe, then run xbx install from it"}
			}
		case 0xC0F0004C:
			return &instError{Err: err, Msg: "the rename was cut in the middle: default.xbe is MISSING for now (the old file is default.xbe.old, the new one is staged intact). Run the same command again: it finishes the rename"}
		case 0xC0000035, 0xC0000043, 0xC0000022:
			return &instError{Err: err, Msg: fmt.Sprintf("default.xbe could not be replaced (%s): the file may be held open by the running game. Everything is as it was. Start the new build from h720dev/xbx (xbx put, xbx relaunch) and run install from that one", stText(je.Status))}
		}
		return &instError{Err: err, Msg: fmt.Sprintf("%s failed: %v", where, err)}
	}
	return &instError{Err: err, Msg: fmt.Sprintf("%s failed: %v", where, err)}
}

// stockCRC gives the checksum of the stock default.xbe: the console's own default.xbe_orig, else the PC mirror's copy.
func (s *Session) stockInfo() fileInfo {
	if fi, err := s.info(instStock); err == nil && fi.OK {
		return fi
	}
	if r, err := projectRoot(); err == nil {
		if size, crc, err := crcFile(filepath.Join(r, "Halo 720p", instStock)); err == nil {
			return fileInfo{true, crc, uint32(size)}
		}
	}
	return fileInfo{}
}

// swapIn renames the staged file over default.xbe and checks the result by hash.
func (s *Session) swapIn(staged string, want fileInfo, res *InstallResult) *instError {
	if err := s.Rename(staged, instTarget, s.Soon()); err != nil {
		return instMapErr(err, "the rename onto default.xbe")
	}
	fi, err := s.info(instTarget)
	if err != nil {
		return instMapErr(err, "the check of default.xbe")
	}
	if !fi.same(want) {
		return failInst("default.xbe does not match after the rename (crc %08x, %d bytes; wanted %08x, %d): run xbx install --restore, or install again", fi.CRC, fi.Size, want.CRC, want.Size)
	}
	res.say("rename", "%s -> default.xbe, checked: crc %08x, %d bytes", staged, fi.CRC, fi.Size)
	return nil
}

// Install runs the install. Every step is safe to run again after any stop: it starts by looking at what the disk holds.
func (s *Session) Install(img *instImage, unproven bool, onStep func(string)) (*InstallResult, *instError) {
	res := &InstallResult{CRC: crcKey(img.CRC), Size: img.Size}
	note := func(f string, a ...any) {
		if onStep != nil {
			onStep(fmt.Sprintf(f, a...))
		}
	}
	if s.ourKernel() {
		return nil, refuseInst("own-kernel", "the console runs our own kernel, which refuses disk writes for now: nothing can be installed (use the Cerbios boot)")
	}
	if !unproven {
		if e := s.provenRunning(img); e != nil {
			return nil, e
		}
		res.say("proof", "the console runs build %q and draws frames", s.Hello.Tag)
	} else {
		res.say("proof", "--unproven: the console runs %q, not %q: the build has never been started here", s.Hello.Tag, img.Tag)
	}
	// a put an interrupted run left on the console is finished first (one job at a time)
	if r, err := s.ResumeHeld(); err != nil {
		return nil, instMapErr(err, "the held put")
	} else if r != nil {
		res.say("resume", "finished the interrupted put the console still held (%d bytes)", r.Total)
	}
	cur, err := s.info(instTarget)
	if err != nil {
		return nil, instMapErr(err, "the hash of default.xbe")
	}
	if cur.is(img.CRC, img.Size) {
		res.State = "already"
		res.say("check", "default.xbe is already %s (crc %08x): nothing to do", img.Tag, img.CRC)
		return res, nil
	}
	if !cur.OK {
		note("default.xbe is missing on the console: repairing")
		res.say("repair", "default.xbe is missing: installing the new build over the gap (the old one is in h720dev/boot/default.bak or default.xbe.old)")
	}
	bak, err := s.info(instBak)
	if err != nil {
		return nil, instMapErr(err, "the hash of the backup")
	}
	// 1. upload beside the target, under the fixed staging name
	stg, err := s.info(instNew)
	if err != nil {
		return nil, instMapErr(err, "the hash of the staging file")
	}
	if !stg.is(img.CRC, img.Size) {
		note("uploading %s (%d bytes) as %s", img.Tag, img.Size, instNew)
		if _, err := s.PutFiles([]PutFile{{Local: img.Path, Remote: instNew, Size: img.Size, CRC: img.CRC}}, true); err != nil {
			return nil, instMapErr(err, "the upload")
		}
		if stg, err = s.info(instNew); err != nil {
			return nil, instMapErr(err, "the check of the staging file")
		}
		if !stg.is(img.CRC, img.Size) {
			return nil, failInst("the staging file %s does not match after the upload (crc %08x, %d bytes); default.xbe was not touched", instNew, stg.CRC, stg.Size)
		}
		res.say("upload", "%s: crc %08x, %d bytes, checked on the console", instNew, stg.CRC, stg.Size)
	} else {
		res.say("upload", "%s is already this build: not sent again", instNew)
	}
	// 2. the one backup of what is default.xbe now
	res.Backup = "none"
	if cur.OK {
		switch {
		case bak.same(cur):
			res.Backup = "kept"
			res.say("backup", "default.bak already is the current default.xbe (crc %08x)", cur.CRC)
		case bak.OK && cur.same(s.stockInfo()):
			res.Backup = "kept"
			res.say("backup", "default.xbe is the stock game and default.bak holds another build (crc %08x): the backup is KEPT, not overwritten by the stock file (default.xbe_orig is the stock copy)", bak.CRC)
		default:
			if bak.OK { // two slots: the backup before this one keeps the build before it (two bad installs in a row still leave the last good one)
				if err := s.Rename(instBak, instBak2, s.Soon()); err != nil {
					return nil, instMapErr(err, "moving default.bak to default.bak2")
				}
				res.say("backup", "the old backup (crc %08x) moved to default.bak2", bak.CRC)
			}
			crc, size, err := s.Copy(instTarget, instBak, s.Soon())
			if err != nil {
				return nil, instMapErr(err, "the backup copy")
			}
			if crc != cur.CRC || size != cur.Size {
				return nil, failInst("the backup copy does not match default.xbe (crc %08x, %d bytes; wanted %08x, %d): default.xbe was not touched", crc, size, cur.CRC, cur.Size)
			}
			res.Backup = "this-run"
			res.say("backup", "default.xbe copied to default.bak, checked: crc %08x, %d bytes", crc, size)
		}
	} else if bak.OK {
		res.Backup = "kept"
	}
	// 3. the swap: one rename of the checked staging file over default.xbe
	note("renaming %s over default.xbe", instNew)
	if e := s.swapIn(instNew, stg, res); e != nil {
		return nil, e
	}
	res.State = "installed"
	return res, nil
}

// Restore puts the backup (or, with stock, the console's default.xbe_orig) back as default.xbe through the staging name default.rst.
func (s *Session) Restore(stock, prev bool, onStep func(string)) (*InstallResult, *instError) {
	res := &InstallResult{}
	note := func(f string, a ...any) {
		if onStep != nil {
			onStep(fmt.Sprintf(f, a...))
		}
	}
	if s.ourKernel() {
		return nil, refuseInst("own-kernel", "the console runs our own kernel, which refuses disk writes for now: nothing can be restored (use the Cerbios boot)")
	}
	if r, err := s.ResumeHeld(); err != nil {
		return nil, instMapErr(err, "the held put")
	} else if r != nil {
		res.say("resume", "finished the interrupted put the console still held (%d bytes)", r.Total)
	}
	src, label := instBak, "default.bak"
	if stock {
		src, label = instStock, instStock
	} else if prev {
		src, label = instBak2, "default.bak2"
	}
	want, err := s.info(src)
	if err != nil {
		return nil, instMapErr(err, "the hash of "+label)
	}
	if !want.OK {
		if stock {
			return nil, refuseInst("no-stock", "the console has no %s to restore from", instStock)
		}
		return nil, refuseInst("no-backup", "there is no %s (%s): nothing to restore. xbx install --restore --stock puts default.xbe_orig back", label, src)
	}
	cur, err := s.info(instTarget)
	if err != nil {
		return nil, instMapErr(err, "the hash of default.xbe")
	}
	res.CRC, res.Size = fmt.Sprintf("%08x", want.CRC), int64(want.Size)
	if cur.same(want) {
		res.State = "already"
		res.say("check", "default.xbe already is %s (crc %08x): nothing to do", label, want.CRC)
		return res, nil
	}
	if !cur.OK {
		res.say("repair", "default.xbe is missing: restoring it from %s", label)
	}
	note("copying %s to %s", label, instRst)
	crc, size, err := s.Copy(src, instRst, s.Soon())
	if err != nil {
		return nil, instMapErr(err, "the copy to the staging file")
	}
	if crc != want.CRC || size != want.Size {
		return nil, failInst("the staged copy does not match %s (crc %08x, %d bytes; wanted %08x, %d): default.xbe was not touched", label, crc, size, want.CRC, want.Size)
	}
	res.say("stage", "%s copied to %s, checked: crc %08x, %d bytes", label, instRst, crc, size)
	note("renaming %s over default.xbe", instRst)
	if e := s.swapIn(instRst, want, res); e != nil {
		return nil, e
	}
	res.State = "restored"
	return res, nil
}

// knownBuilds names the local builds with this size and crc (the build tool's images), plus "stock" when it is the stock file.
func (s *Session) knownBuilds(fi fileInfo) string {
	if !fi.OK {
		return "missing"
	}
	if fi.same(s.stockInfo()) {
		return "the stock game (default.xbe_orig)"
	}
	var tags []string
	for _, d := range instBuildDirs() {
		es, _ := os.ReadDir(d)
		for _, e := range es {
			n := e.Name()
			if !strings.HasSuffix(n, ".xbe") {
				continue
			}
			p := filepath.Join(d, n)
			st, err := os.Stat(p)
			if err != nil || st.Size() != int64(fi.Size) {
				continue
			}
			if _, crc, err := crcFile(p); err == nil && crc == fi.CRC {
				tags = append(tags, strings.TrimSuffix(n, ".xbe"))
			}
		}
		if len(tags) > 0 {
			break
		}
	}
	if len(tags) == 0 {
		return "no local build matches"
	}
	return "build " + strings.Join(tags, " or ")
}

// provenRunning is the rule of #793 review item 3: xbx install TAG installs only the build the console is running right now, so a
// build that never started cannot become default.xbe. The check: the hello's build tag is the record's tag (tags are never reused, so
// the tag names one build) AND the Present counter advances over 0.3 s (it draws frames, not a hung boot). It does NOT compare the
// image bytes: the hello carries no image crc. The two commands that fix a refusal are in the message.
func (s *Session) provenRunning(img *instImage) *instError {
	fix := fmt.Sprintf("start it first: xbx put %s h720dev/xbx/%s.xbe, then xbx relaunch h720dev/xbx/%s.xbe --tag %s, then run xbx install %s again (--unproven overrides: a build that never started can leave the console unbootable)", filepath.ToSlash(img.Path), img.Tag, img.Tag, img.Tag, img.Tag)
	if s.Hello.Tag != img.Tag {
		return refuseInst("not-running", "the console runs build %q, not %q: install only puts in the build that is running now; %s", s.Hello.Tag, img.Tag, fix)
	}
	a, _, err := s.X.Status(s.Soon())
	if err != nil {
		return instMapErr(err, "the status read")
	}
	time.Sleep(installProofGap) // var: tests shorten it
	b, _, err := s.X.Status(s.Soon())
	if err != nil {
		return instMapErr(err, "the status read")
	}
	if b.Presents == a.Presents {
		return refuseInst("not-running", "the console reports build %q but its Present counter is not advancing (%d): it is not drawing frames; %s", img.Tag, a.Presents, fix)
	}
	return nil
}

func allDigitsOrWord(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if !(r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r >= '0' && r <= '9' || r == '-' || r == '_' || r == '.') {
			return false
		}
	}
	return true
}

// installProofGap is the time between the two status reads that prove the running build draws frames.
var installProofGap = 300 * time.Millisecond
