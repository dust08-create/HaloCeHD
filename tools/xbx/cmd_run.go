package main

func runCmd(c *Ctx, pos xss, lookEvery int, keep bool, size string, replay bool, tag string, noLink, resume, allowKSwap bool) int {
	if len(pos) != 1 {
		return c.use("want: run SCRIPT or run LOCAL.xbe")
	}
	if !replay && xsuf(xlow(pos[0]), ".xbe") {
		return runXbe(c, pos[0], tag, noLink, resume, allowKSwap)
	}
	b, err := xrf(pos[0])
	mustROK("no-script", err)
	lines, err := parseScript(string(b))
	if err != nil {
		return c.Refuse("bad-script", pos[0]+": "+err.Error())
	}
	if len(lines) == 0 {
		return c.Refuse("bad-script", pos[0]+" has no commands")
	}
	_, err = sizeCode(size)
	mustROK("bad-size", err)
	if replay && lookEvery == 0 {
		lookEvery = 1
	}
	o := runOpts{LookEvery: lookEvery, KeepGoing: keep, Size: size}
	if !c.JSON {
		o.Progress = func(s StepLog) {
			mark := "ok"
			if s.Code != 0 {
				mark = xsp("FAIL %d", s.Code)
			}
			c.Errorf("step %d %s %.0f ms: %s\n", s.Step, mark, s.MS, s.Text)
		}
	}
	sum := c.runScript(pos[0], lines, o)
	c.Detail = xsp("%d steps %.1fs looks=%d", len(sum.Steps), sum.WallS, len(sum.Looks))
	c.Emit(sum, sum.text())
	if sum.OK {
		return ExitOK
	}
	if last := sum.Steps[len(sum.Steps)-1].Code; last == ExitDown || last == ExitCrashed {
		return last
	}
	return ExitFailed
}

// runTarget maps a local xbe to h720dev/xbx/<basename>.xbe, enforcing relaunch's 47-char limit.
func runTarget(local string) (string, error) {
	base := xfb(local)
	if len(base) <= len(".xbe") || !xsuf(xlow(base), ".xbe") {
		return "", xef("%s: run takes a local .xbe file", local)
	}
	remote := "h720dev/xbx/" + base
	if len(remote) > 47 {
		return "", xef("%s: staged as %s (%d chars, relaunch max 47): rename shorter", local, remote, len(remote))
	}
	return remote, nil
}

func localKernelIDW(local string) (uint32, bool) {
	dir := xpdir(local)
	for range 4 {
		if b, err := xrf(pjoin(dir, "src", "recipe", "kernel.tsv")); err == nil {
			var relH, devH string
			for _, ln := range xsplit(string(b), "\n") {
				if xpre(ln, "dev_sha256\t") {
					devH = xtrim(xtpre(ln, "dev_sha256\t"))
				} else if xpre(ln, "sha256\t") {
					relH = xtrim(xtpre(ln, "sha256\t"))
				}
			}
			if h := xor(devH, relH); len(h) >= 8 {
				v, err := xpu(h[:8], 16, 32)
				return uint32(v), err == nil
			}
		}
		if parent := xpdir(dir); parent == dir {
			break
		} else {
			dir = parent
		}
	}
	return 0, false
}

func runXbe(c *Ctx, local, tag string, noLink, resume, allowKSwap bool) int {
	remote, err := runTarget(local)
	mustROK("bad-target", err)
	mustROK("bad-name", checkRemoteName(remote))
	files, err := localFiles(local, remote, false)
	mustROK("bad-file", err)
	ftag := xbeTag(remote)
	stag, rc := c.checkTargetLink(ftag, tag, xpdir(local), "runs", noLink)
	if rc != ExitOK {
		return rc
	}
	if ftag == "" && tag == "" && !noLink {
		c.Errorf("xbx: no build tag in %s and no --tag: cannot check the xbx link before running it\n", xfb(local))
	}
	return c.withSession(func(s *Session) int {
		if !allowKSwap {
			if wantIDW, ok := localKernelIDW(local); ok {
				if t, err := s.Symbols(); err == nil {
					if va, err := tableLookup(t)("ks_idw"); err == nil {
						if liveIDW, ok, err := s.peekU32(va); err == nil && ok && liveIDW != 0 && liveIDW != wantIDW {
							return c.Refuse("kernel-mismatch", xsp("refusing to run %s: local kernel.tsv pin 0x%08x != running console ks_idw 0x%08x (rebase onto main or pass --allow-kernel-swap)", xfb(local), wantIDW, liveIDW))
						}
					}
				}
			}
		}
		res, rotated, rc := c.putWithRoom(s, files, resume)
		if rc != ExitOK {
			return rc
		}
		if ftag != "" && keepDeploySyms(xpdir(local), ftag) {
			noteConsoleTag("put:"+xlow(remote), ftag, ftag)
		}
		was := s.Hello.Tag
		r, err := s.Relaunch(remote, tag, 0, 0)
		if err != nil {
			c.Errorf("xbx: %s is staged on the console; retry with: xbx relaunch %s\n", remote, remote)
			return c.Fatal(s, err)
		}
		var b xsb
		writeRotated(&b, rotated)
		if res.Files == 0 {
			xfp(&b, "%s already on the console, nothing sent\n", remote)
		} else {
			xfp(&b, "put %s (%d bytes: %s)\n", remote, res.Stats.Bytes, res.Stats.String())
		}
		return c.emitRelaunch(r, was, ftag, stag, "remote="+remote+" ", b.String(), M{
			"local": local, "remote": remote, "put_files": res.Files, "put_bytes": res.Stats.Bytes, "resumed": res.Resumed,
		})
	})
}

const scriptHelp = `
Script directives: look [SIZE], wait N, sleep DUR, expect map LEVEL|screen ID.`

func runSetup(replay bool) func(xfs) xrun {
	return func(fs xfs) xrun {
		every := fs.Int("look-every", 0, "a picture after every Nth step")
		keep := fs.Bool("keep-going", false, "do not stop at a failed step")
		size := fs.String("size", "tiny", "size of the pictures")
		var tag string
		var noLink, resume, allowKSwap bool
		if !replay {
			fs.StringVar(&tag, "tag", "", "xbe: demand this build tag")
			fs.BoolVar(&noLink, "no-link", false, "xbe: run without xbx link anyway")
			fs.BoolVar(&resume, "resume", false, "xbe: skip upload if already on console")
			fs.BoolVar(&allowKSwap, "allow-kernel-swap", false, "xbe: allow running a build whose kernel.tsv pin differs from live ks_idw")
		}
		return func(c *Ctx, pos xss) int {
			return runCmd(c, pos, *every, *keep, *size, replay, tag, noLink, resume, allowKSwap)
		}
	}
}

func init() {
	regS("run", "run an xbx script or stage+relaunch a local .xbe", "xbx --ticket N run SCRIPT|LOCAL.xbe [--tag TAG] [--no-link] [--resume] [--look-every N] [--size S] [--keep-going]", `
Stages+relaunches a local .xbe under h720dev/xbx/, or runs an xbx script.`+scriptHelp+`
Example: xbx --ticket 764 run builds/tdev.xbe
Exit codes: 0 ok; 1 failed; 2 refused; 3 console down; 4 CRASHED.`, runSetup(false))
	regS("replay", "run a script and look after every step", "xbx --ticket N replay SCRIPT [--look-every N] [--size S] [--keep-going]", `
Runs an xbx script with --look-every 1 by default.`+scriptHelp+`
Example: xbx --ticket 632 replay tools/xbx/scripts/camo.xbx
Exit codes: as run.`, runSetup(true))
}
