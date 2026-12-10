package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// A deploy image: builds/<tag>.xbe with its sidecar json.
type deployImage struct {
	Tag     string // the file's tag
	Console string // the tag the image reports in its hello (the sidecar's tag)
	Path    string
	Size    int64
	CRC     uint32
}

func resolveImage(tag string, allowDirty bool) (*deployImage, error) {
	if !allDigitsOrWord(tag) {
		return nil, fmt.Errorf("tag %q: letters, digits, - and _ only", tag)
	}
	bd, err := buildsDir()
	if err != nil {
		return nil, err
	}
	img := &deployImage{Tag: tag, Console: tag, Path: filepath.Join(bd, tag+".xbe")}
	if _, err := os.Stat(img.Path); err != nil {
		return nil, fmt.Errorf("no image %s (build it with the build tool first)", img.Path)
	}
	var meta struct {
		Tag   string `json:"tag"`
		Dirty bool   `json:"dirty"`
		Flags struct {
			Dev    bool   `json:"dev"`
			Telem  bool   `json:"telem"` // manifests of builds made before D-arch-238 (telem / ptagent): they carry the xl link too
			Agent  bool   `json:"agent"`
			Flavor string `json:"flavour"`
		} `json:"flags"`
	}
	b, err := os.ReadFile(filepath.Join(bd, tag+".json"))
	if err != nil {
		return nil, fmt.Errorf("no %s.json beside the image: not a build of the build tool", tag)
	}
	if err := json.Unmarshal(b, &meta); err != nil {
		return nil, fmt.Errorf("%s.json: %v", tag, err)
	}
	if !meta.Flags.Dev && !meta.Flags.Telem && !meta.Flags.Agent {
		return nil, fmt.Errorf("%s is a %q build: no xl link in it (needs a dev build); deploying it would leave the console unreachable", tag, meta.Flags.Flavor)
	}
	if meta.Dirty && !allowDirty {
		return nil, fmt.Errorf("%s.json says the tree was dirty: a scratch build is never deployed (--allow-dirty overrides)", tag)
	}
	if meta.Tag != "" {
		img.Console = meta.Tag
	}
	if img.Size, img.CRC, err = crcFile(img.Path); err != nil {
		return nil, err
	}
	if img.Size < 1<<20 {
		return nil, fmt.Errorf("%s is only %d bytes: not a build", img.Path, img.Size)
	}
	return img, nil
}

// deployKeepSymbols keeps the image's symbols for crash decoding. Without builds/<tag>.nm or .map
// a deploy is refused, unless noSymbols: then it returns a warning and the deploy goes on.
// resolveImage does not call it, so good set (a rollback) works on a symbol-less build.
func deployKeepSymbols(tag, console string, noSymbols bool) (string, error) {
	bd, err := buildsDir()
	if err != nil {
		return "", err
	}
	if !symbolsPresent(bd, tag) {
		if !noSymbols {
			return "", keepSymbols(bd, tag, console) // refuses with the no-symbols message
		}
		return fmt.Sprintf("WARNING: no builds/%s.nm or .map: crashes of this build cannot be decoded", tag), nil
	}
	return "", keepSymbols(bd, tag, console)
}

func symbolsPresent(bd, tag string) bool {
	for _, ext := range []string{".nm", ".map"} {
		if _, err := os.Stat(filepath.Join(bd, tag+ext)); err == nil {
			return true
		}
	}
	return false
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

func init() {
	register(&Cmd{
		Name:    "deploy",
		Short:   "trial-boot a build, hold it healthy, promote it to dev.xbe",
		Summary: "trial-deploy a build: put it as test.xbe (+ini), launch it, tagged hello, health hold, then rename to dev.xbe; resumable",
		Usage:   "xbx --ticket N deploy [--ini FILE] [--hold D] [--force] [--allow-dirty] TAG",
		Help: `
Deploys builds/TAG.xbe (with its builds/TAG.json) as a TRIAL: the new image runs from test.xbe
and becomes dev.xbe only after it has held. dev.xbe stays until then, good.xbe always, so
a build that dies early (before the boot guard's record is written) cannot leave the modchip
booting a broken dev.xbe.
  0. a put that an interrupted run left on the console (it waits 60 s) is finished first, whatever
     files it holds: the console runs one job at a time, so nothing else can be sent before.
  1. checks: the boot record D:\h720boot.flg (hang.c) must not list TAG as struck out (known bad:
     refused, exit 2: deploy it under a NEW tag, or --force to override the strike); the console's dev.xbe, good.xbe, test.xbe and the
     ini are hashed, nothing identical is sent. dev.xbe already this image and running: "unchanged"
     (nothing sent, no reboot).
  2. fallback: deploy NEVER writes good.xbe, in any mode (a probe build once became the fallback
     and looped too, #663). good.xbe changes only through an explicit 'xbx good set'. good.xbe must
     already exist and differ from the new image, or the deploy is refused (--force: go on without).
  3. put: the image as test.xbe and the --ini as halo_hd.ini, those that differ, go up as ONE bundle
     (resumable). The old ini is first copied to h720dev/boot/halo_hd.ini.old. The console checks each file's crc
     before it renames it into place: a corrupt upload is refused and nothing changes.
  4. launch test.xbe (the console's launch op: needs a dev build that has it, named "launch" in
     'xbx link hello').
     60 s RULE: no hello within deploy_boot_s (60 s) after the launch means the console is locked and
     needs a power cycle (a test image that dies early is not recovered by itself; the drills of
     12-08 are the evidence); dev.xbe, untouched, boots again after it.
  5. wait for the hello of the new boot that carries TAG, then hold (deploy_hold_s): status keeps
     answering, the boot id stays (an unplanned reboot fails the hold), Presents advance, and the
     boot record names test.xbe|TAG as the running attempt (so a fallback boot that happens to carry
     the same tag cannot pass; the hello alone has no image crc).
  6. promote, only after a good hold: rename test.xbe to dev.xbe, verified by hash (good.xbe is
     not touched). A failed hold promotes nothing and says where things
     stand; the console is left on the trial or on whatever the boot guard fell back to.
The deploy reports done only after the relaunched console has said hello and held. Resumable: run
the same command again after any stop. Timing report: hash, put, boot, hold. Tunables: timings.tsv.

Arguments:
  --ini FILE      also put this file as halo_hd.ini
  --hold D        health hold (default: data/timings.tsv deploy_hold_s)
  --force         deploy although there is no different, known good.xbe to fall back to, and
                  although the boot record lists TAG as struck out (the strike is overridden: the
                  image is launched as a fresh trial, by file, and a warning says so)
  --allow-dirty   accept a build whose sidecar says the tree was dirty
  --fault F       self-test: crc (the console must refuse the upload and keep the old dev.xbe) or abort=N (stop
                  the put after N blocks as if this process died; run the same deploy again to resume)

Example:
  xbx --ticket 630 deploy t630pta1
  xbx --ticket 630 deploy --ini halo_hd.ini t630pta1

Exit codes: 0 deployed (or unchanged) and the new build held; 1 a step failed (a refused upload, the wrong tag, a boot loop; the message says where things stand); 2 refused (no such image, no fallback, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			ini := fs.String("ini", "", "put this file as halo_hd.ini")
			hold := fs.Duration("hold", 0, "health hold")
			force := fs.Bool("force", false, "deploy without a known fallback")
			dirty := fs.Bool("allow-dirty", false, "accept a dirty-tree build")
			bind := fs.String("bind", "", "PC adapter address")
			fault := fs.String("fault", "", "self-test: crc or abort=N (see help)")
			noSyms := fs.Bool("no-symbols", false, "deploy a build without its symbols (its crashes cannot be decoded)")
			return func(c *Ctx, pos []string) int {
				if err := parseFault(*fault); err != nil {
					return c.Refuse("bad-fault", err.Error(), nil)
				}
				defer parseFault("")
				if len(pos) != 1 {
					return c.Refuse("usage", "want TAG (see: xbx deploy --help)", nil)
				}
				img, err := resolveImage(pos[0], *dirty)
				if err != nil {
					return c.Refuse("bad-image", err.Error(), nil)
				}
				warn, err := deployKeepSymbols(img.Tag, img.Console, *noSyms)
				if err != nil {
					return c.Refuse("no-symbols", err.Error(), nil)
				}
				if warn != "" {
					fmt.Fprintln(c.Err, warn)
				}
				var iniF *PutFile
				if *ini != "" {
					sz, crc, err := crcFile(*ini)
					if err != nil {
						return c.Refuse("bad-file", err.Error(), nil)
					}
					iniF = &PutFile{Local: *ini, Remote: "halo_hd.ini", Size: sz, CRC: crc}
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				return c.runDeploy(s, img, iniF, *hold, *force)
			}
		},
	})
}

type deployStep struct {
	Name string  `json:"step"`
	Sec  float64 `json:"seconds"`
}

func (c *Ctx) runDeploy(s *Session, img *deployImage, iniF *PutFile, hold time.Duration, force bool) int {
	start := time.Now()
	var steps []deployStep
	var log strings.Builder
	mark := func(name string, t time.Time) { steps = append(steps, deployStep{name, time.Since(t).Seconds()}) }
	say := func(f string, a ...any) { fmt.Fprintf(&log, f+"\n", a...) }
	result := func(ok bool, state string, extra map[string]any) {
		m := map[string]any{"ok": ok, "state": state, "tag": img.Tag, "build_tag": img.Console, "crc32": crcKey(img.CRC), "total_seconds": time.Since(start).Seconds(), "steps": steps}
		for k, v := range extra {
			m[k] = v
		}
		fmt.Fprintf(&log, "total %.1f s", time.Since(start).Seconds())
		for _, st := range steps {
			fmt.Fprintf(&log, ", %s %.1f s", st.Name, st.Sec)
		}
		log.WriteString("\n")
		if ok || !c.JSON {
			c.Emit(m, log.String())
		} else {
			m["log"] = log.String()
			c.Emit(m, "")
		}
		c.Detail = fmt.Sprintf("%s %s %.1fs", img.Tag, state, time.Since(start).Seconds())
	}
	failed := func(err error, where string) int {
		if errorsIsDown(err) {
			say("stopped at %s: the console stopped answering. If this was the launch, 60 s of silence means it is locked: it needs a power cycle, and dev.xbe boots again after it. Otherwise run the same deploy again to resume.", where)
			result(false, "down at "+where, nil)
			return ExitDown
		}
		say("FAILED at %s: %v", where, err)
		result(false, "failed at "+where, map[string]any{"error": err.Error()})
		return ExitFailed
	}
	if hold == 0 {
		var err error
		if hold, err = s.Timings.Seconds("deploy_hold_s"); err != nil {
			return c.Fail(err.Error())
		}
	}
	dl := func() time.Time { return time.Now().Add(s.Timeout) }

	// 0. an interrupted deploy: finish the put the console still holds, before any other job
	t := time.Now()
	if res, err := s.ResumeHeld(); err != nil {
		return failed(err, "the resumed put")
	} else if res != nil {
		mark("resume-put", t)
		say("finished the interrupted put the console still held (%d bytes)", res.Total)
	}

	// 1. checks
	t = time.Now()
	rec, err := s.BootRec()
	if err != nil {
		return failed(err, "reading the boot record")
	}
	struck := rec.BadFor(img.Console)
	if struck && !force {
		return c.Refuse("known-bad", fmt.Sprintf("the boot guard's record on the console lists %s as struck out (%q): it would boot the fallback at once; build and deploy it under a NEW tag, or use --force to override the strike for this tag", img.Console, rec.Bad), nil)
	}
	if struck {
		say("WARNING: the boot record lists %s as struck out (%q); --force overrides the strike: this deploy is a fresh trial of the tag (a launch of the file, not the guard's cold boot)", img.Console, rec.Bad)
	}
	devCRC, devSize, devOK, err := s.HashIf("dev.xbe", dl())
	if err != nil {
		return failed(err, "hashing dev.xbe")
	}
	goodCRC, _, goodOK, err := s.HashIf("good.xbe", dl())
	if err != nil {
		return failed(err, "hashing good.xbe")
	}
	testCRC, testSize, testOK, err := s.HashIf("test.xbe", dl())
	if err != nil {
		return failed(err, "hashing test.xbe")
	}
	var iniSame, iniThere bool
	if iniF != nil {
		c2, sz, ok, err := s.HashIf(iniF.Remote, dl())
		if err != nil {
			return failed(err, "hashing the ini")
		}
		iniThere = ok
		iniSame = ok && c2 == iniF.CRC && int64(sz) == iniF.Size
	}
	mark("hash", t)
	devIsImg := devOK && devCRC == img.CRC && int64(devSize) == img.Size
	running := s.Hello.Tag == img.Console
	say("console runs build %q (boot id %08x); dev.xbe %s, good.xbe %s", s.Hello.Tag, s.Hello.Boot,
		map[bool]string{true: "is this image", false: "differs"}[devIsImg], map[bool]string{true: crcKey(goodCRC), false: "missing"}[goodOK])
	if devIsImg && running && (iniF == nil || iniSame) {
		say("unchanged: dev.xbe already is %s and the console runs it; nothing sent, no reboot", img.Tag)
		result(true, "unchanged", nil)
		return ExitOK
	}

	// 2. the fallback: deploy never writes good.xbe (only xbx good set does, #663), so it must
	// already be a different build than the new image, or the deploy is refused.
	if !devIsImg && !hasFallback(goodOK, goodCRC, img.CRC) {
		if !force {
			return c.Refuse("no-fallback", "the boot guard needs a different, known good.xbe to fall back to and there is none (good.xbe is missing or this very image): xbx good set ..., or --force", nil)
		}
		say("WARNING: no different good.xbe to fall back to (--force)")
	}

	// 3. put: the trial image and the ini, one bundle
	var files []PutFile
	if !devIsImg && !(testOK && testCRC == img.CRC && int64(testSize) == img.Size) {
		files = append(files, PutFile{Local: img.Path, Remote: "test.xbe", Size: img.Size, CRC: img.CRC})
	}
	if iniF != nil && !iniSame {
		files = append(files, *iniF)
		if iniThere {
			if _, _, err := s.Copy(iniF.Remote, devRoot+"/boot/halo_hd.ini.old", dl()); err != nil {
				return failed(err, "keeping the old ini as h720dev/boot/halo_hd.ini.old")
			}
			say("the old ini is kept as h720dev/boot/halo_hd.ini.old")
		}
	}
	if len(files) > 0 {
		t = time.Now()
		res, err := s.PutFiles(files, true)
		mark("put", t)
		if err != nil {
			var je *JobError
			if errors.As(err, &je) {
				say("the console refused the upload (%s); nothing on the console changed", stText(je.Status))
			}
			return failed(err, "the put")
		}
		say("put %d files, %d bytes: %.2f MB/s", res.Files, res.Stats.Bytes, res.Stats.MBps())
	}
	if !devIsImg {
		crc, size, err := s.Hash("test.xbe", dl())
		if err != nil {
			return failed(err, "checking test.xbe after the put")
		}
		if crc != img.CRC || int64(size) != img.Size {
			return failed(fmt.Errorf("test.xbe on the console is crc %08x size %d after the put, the image is %08x / %d", crc, size, img.CRC, img.Size), "checking test.xbe after the put")
		}
	}

	// 4. launch and 5. the tagged hello, the hold
	file, leaf := "test.xbe", "test.xbe"
	if devIsImg {
		file, leaf = "", "dev.xbe" // a plain relaunch of the image that already is dev.xbe
	}
	launchFile := file
	if struck && devIsImg {
		launchFile = "dev.xbe" // the cold boot would meet the strike and fall back: launch the file itself
	}
	t = time.Now()
	boot, err := s.Launch(img.Console, launchFile)
	mark("boot", t)
	if err != nil {
		return failed(err, "the launch")
	}
	noteConsoleTag(map[bool]string{true: "dev", false: "test"}[devIsImg], img.Console, img.Tag)
	say("the new boot said hello: build %q, boot id %08x, %.1f s after the request", boot.Hello.Tag, boot.Hello.Boot, boot.Took.Seconds())
	t = time.Now()
	if err := s.Hold(hold); err != nil {
		say("dev.xbe and good.xbe were not touched; test.xbe stays on the console")
		return failed(err, "the health hold (not promoted)")
	}
	rec2, err := s.BootRec()
	if err != nil {
		return failed(err, "reading the boot record after the hold")
	}
	if !rec2.Running(leaf, img.Console) {
		say("dev.xbe and good.xbe were not touched")
		return failed(fmt.Errorf("the hello says %q, but the boot record names the running attempt %q (state %d, stage %d, bad %q): not the image that was launched", img.Console, rec2.Cur, rec2.State, rec2.Stage, rec2.Bad), "the boot record check (not promoted)")
	}
	mark("hold", t)

	// 6. promote
	if file != "" {
		t = time.Now()
		if err := s.Rename("test.xbe", "dev.xbe", dl()); err != nil {
			return failed(err, "renaming test.xbe to dev.xbe")
		}
		crc, size, err := s.Hash("dev.xbe", dl())
		if err != nil || crc != img.CRC || int64(size) != img.Size {
			if err == nil {
				err = fmt.Errorf("dev.xbe is crc %08x size %d after the rename, the image is %08x / %d", crc, size, img.CRC, img.Size)
			}
			return failed(err, "checking dev.xbe after the promote")
		}
		mark("promote", t)
		noteConsoleTag("dev", img.Console, img.Tag)
		im := loadImages()
		im[crcKey(img.CRC)] = imageEntry{Tag: img.Console, At: nowStamp()}
		if err := saveImages(im); err != nil {
			say("warning: the image record could not be written: %v", err)
		}
	}
	say("promoted: %s held for %v and is dev.xbe", img.Tag, hold)
	if struck {
		say("WARNING: the boot guard still lists %s as struck out (--force did not clear it): the next cold boot falls back to good.xbe; deploy a NEW tag to make dev.xbe stick", img.Console)
	}
	result(true, "deployed", map[string]any{"boot_id": fmt.Sprintf("%08x", boot.Hello.Boot)})
	return ExitOK
}

// hasFallback is the deploy's only rule about good.xbe: it must exist and differ from the new
// image. Deploy never writes good.xbe; only an explicit xbx good set does (#663).
func hasFallback(goodOK bool, goodCRC, imgCRC uint32) bool {
	return goodOK && goodCRC != imgCRC
}
