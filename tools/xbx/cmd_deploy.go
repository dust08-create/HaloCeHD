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
			Telem  bool   `json:"telem"`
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
	if !meta.Flags.Telem && !meta.Flags.Agent {
		return nil, fmt.Errorf("%s is a %q build: no xl link in it (needs a telem or ptagent build); deploying it would leave the console unreachable", tag, meta.Flags.Flavor)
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
		Summary: "put a build on the console and run it: hash check, one bundle (image + ini), launch, tagged hello, health hold, promote; resumable",
		Usage:   "xbx --ticket N deploy [--ini FILE] [--hold D] [--force] [--allow-dirty] TAG",
		Help: `
Deploys builds/TAG.xbe (with its builds/TAG.json) as the console's dev.xbe and runs it:
  1. hash check: the console's dev.xbe, good.xbe and ini are hashed; nothing identical is sent.
     If dev.xbe already is this image and the console already runs TAG (and an --ini is the same)
     the deploy is "unchanged": nothing is sent and nothing reboots (about 1-2 s).
  2. fallback: the boot guard falls from dev.xbe to good.xbe, so good.xbe must be a different, known
     build. If the old dev.xbe is a build that ran healthy before (the record agent/xbx_proven.json,
     written by step 6) it is copied to good.xbe on the console first; otherwise good.xbe must
     exist and differ from the new image, or the deploy is refused (--force: go on without).
  3. put: the image (as dev.xbe) and the --ini file (as halo_hd.ini), those that differ, go up as
     ONE bundle with resume (a put cut off less than 60 s ago is continued from the console's
     cursor). The console checks the crc of each file before it renames it over the old one: a
     corrupt upload is refused and the old image stays.
  4. launch: cold boot (xl reboot), then
  5. wait for the hello of the new boot that carries TAG (the image's own build tag, from
     builds/TAG.json); a boot with another tag is a failure (the boot guard fell back).
  6. health hold (deploy_hold_s): status keeps answering, the boot id stays, Presents advance.
     Then promote: the image's crc is recorded as proven, so the next deploy keeps it as good.xbe.
The deploy reports done only after the relaunched console has said hello and held. It is
resumable: run the same command again after any stop. Timing report: hash, put, boot, hold.
Tunables (hold, boot wait): data/timings.tsv.

Arguments:
  --ini FILE      also put this file as halo_hd.ini
  --hold D        health hold (default: data/timings.tsv deploy_hold_s)
  --force         deploy although there is no different, known good.xbe to fall back to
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
			say("stopped at %s: the console stopped answering. Run the same deploy again to resume.", where)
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

	// 0. an interrupted deploy: the console may still hold its put job (one job at a time, so
	// that comes before any hash job). Finish it from the console's own cursor first.
	if st := loadPutState(); st != nil {
		cands := [][]PutFile{{{Local: img.Path, Remote: "dev.xbe", Size: img.Size, CRC: img.CRC}}}
		if iniF != nil {
			cands = append(cands, []PutFile{cands[0][0], *iniF})
		}
		for _, cand := range cands {
			if st.Full != streamKey(cand) || !s.putAlive(st.ID) {
				continue
			}
			t0 := time.Now()
			res, err := s.PutFiles(cand, true)
			mark("resume-put", t0)
			if err != nil {
				return failed(err, "the resumed put")
			}
			if res.Resumed {
				say("continued the interrupted put the console still held (%d bytes)", res.Total)
			}
			break
		}
	}

	// 1. hash check
	t := time.Now()
	devCRC, devSize, devOK, err := s.HashIf("dev.xbe", dl())
	if err != nil {
		return failed(err, "hashing dev.xbe")
	}
	goodCRC, _, goodOK, err := s.HashIf("good.xbe", dl())
	if err != nil {
		return failed(err, "hashing good.xbe")
	}
	var iniSame bool
	if iniF != nil {
		c2, sz, ok, err := s.HashIf(iniF.Remote, dl())
		if err != nil {
			return failed(err, "hashing the ini")
		}
		iniSame = ok && c2 == iniF.CRC && int64(sz) == iniF.Size
	}
	mark("hash", t)
	imgSame := devOK && devCRC == img.CRC && int64(devSize) == img.Size
	running := s.Hello.Tag == img.Console
	say("console runs build %q (boot id %08x); dev.xbe %s, good.xbe %s", s.Hello.Tag, s.Hello.Boot,
		map[bool]string{true: "is this image", false: "differs"}[imgSame], map[bool]string{true: crcKey(goodCRC), false: "missing"}[goodOK])
	if imgSame && running && (iniF == nil || iniSame) {
		say("unchanged: dev.xbe already is %s and the console runs it; nothing sent, no reboot", img.Tag)
		result(true, "unchanged", nil)
		return ExitOK
	}

	// 2. fallback
	needPut := !imgSame || (iniF != nil && !iniSame)
	if !imgSame {
		proven := loadProven()
		switch {
		case devOK && devCRC != img.CRC && devCRC != goodCRC && proven[crcKey(devCRC)].Tag != "":
			t = time.Now()
			crc, _, err := s.Copy("dev.xbe", "good.xbe", dl())
			if err != nil || crc != devCRC {
				if err == nil {
					err = fmt.Errorf("the copy's crc %08x is not dev.xbe's %08x", crc, devCRC)
				}
				return failed(err, "keeping the old dev.xbe as good.xbe")
			}
			mark("keep-good", t)
			say("kept the old dev.xbe (%s, ran healthy) as good.xbe", proven[crcKey(devCRC)].Tag)
		case goodOK && goodCRC != img.CRC:
			say("fallback: good.xbe %s stays (the old dev.xbe is not a recorded healthy build)", crcKey(goodCRC))
		case !force:
			return c.Refuse("no-fallback", "the boot guard needs a different, known good.xbe to fall back to and there is none (good.xbe is missing or this very image); put one with: xbx good set TAG, or --force", nil)
		default:
			say("WARNING: no different good.xbe to fall back to (--force)")
		}
	}

	// 3. put: one bundle, resumable
	if needPut {
		var files []PutFile
		if !imgSame {
			files = append(files, PutFile{Local: img.Path, Remote: "dev.xbe", Size: img.Size, CRC: img.CRC})
		}
		if iniF != nil && !iniSame {
			files = append(files, *iniF)
		}
		t = time.Now()
		res, err := s.PutFiles(files, true)
		mark("put", t)
		if err != nil {
			var je *JobError
			if errors.As(err, &je) {
				say("the console refused the upload (%s); dev.xbe on the console is unchanged", stText(je.Status))
			}
			return failed(err, "the put")
		}
		if res.Resumed {
			say("continued the interrupted put the console still held")
		}
		say("put %d files, %d bytes: %.2f MB/s", res.Files, res.Stats.Bytes, res.Stats.MBps())
		if !imgSame {
			crc, size, err := s.Hash("dev.xbe", dl())
			if err != nil {
				return failed(err, "checking dev.xbe after the put")
			}
			if crc != img.CRC || int64(size) != img.Size {
				return failed(fmt.Errorf("dev.xbe on the console is crc %08x size %d after the put, the image is %08x / %d", crc, size, img.CRC, img.Size), "checking dev.xbe after the put")
			}
		}
	}

	// 4. launch and 5. the tagged hello
	t = time.Now()
	boot, err := s.Launch(img.Console)
	mark("boot", t)
	if err != nil {
		return failed(err, "the launch")
	}
	say("the new boot said hello: build %q, boot id %08x, %.1f s after the request", boot.Hello.Tag, boot.Hello.Boot, boot.Took.Seconds())

	// 6. hold and promote
	t = time.Now()
	if err := s.Hold(hold); err != nil {
		return failed(err, "the health hold (not promoted)")
	}
	mark("hold", t)
	pv := loadProven()
	pv[crcKey(img.CRC)] = provenEntry{Tag: img.Tag, At: time.Now().UTC().Format(time.RFC3339)}
	if err := saveProven(pv); err != nil {
		say("warning: the healthy-build record could not be written: %v", err)
	}
	say("promoted: %s held for %v and is recorded as a build that ran healthy", img.Tag, hold)
	result(true, "deployed", map[string]any{"boot_id": fmt.Sprintf("%08x", boot.Hello.Boot)})
	return ExitOK
}
