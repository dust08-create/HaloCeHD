package main

import (
	"encoding/binary"
	"errors"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"strings"
	"time"
)

// Relaunch, boot wait, health hold and the record of builds that ran healthy.

// BootResult is a console that came back with a new boot.
type BootResult struct {
	Hello  HelloInfo
	Took   time.Duration // from the request to the hello of the new boot id
	Frames time.Duration // from the request to the first proof of frames (Present counter advancing); 0 = not measured (launch)
}

// Launch asks for the cold boot (file "": xl reboot, mode 0: the game thread's SMC reset; the modchip
// then boots dev.xbe) or, with a file name, for the console's launch op of that file (test.xbe: a trial boot), and waits for the hello of the new boot. wantTag != "" also demands that
// build tag: a console that comes up as another build is an error.
// It reports done only after the relaunched console has said hello.
func (s *Session) Launch(wantTag, file string) (*BootResult, error) {
	if err := s.requireSlotFree(); err != nil {
		return nil, err
	}
	if st, _, err := s.X.Status(s.Soon()); err == nil {
		rememberLevel(st.Map)
	}
	old := s.Hello.Boot
	t0 := time.Now()
	var rerr error
	if file == "" {
		rerr = s.X.Reboot(s.Soon())
	} else {
		rerr = s.X.LaunchFile(file, s.Soon())
	}
	if rerr != nil {
		return nil, rerr
	}
	return s.waitBoot(old, wantTag, t0, nil)
}

// waitBoot polls the hello until a boot id other than old answers (up to deploy_boot_s). stuck, when
// given, runs about every 2 s while the old boot is still answering after the request: a non-nil error ends the
// wait (the console refused the request and will not go down).
func (s *Session) waitBoot(old uint32, wantTag string, t0 time.Time, stuck func() error) (*BootResult, error) {
	limit, err := s.Timings.Seconds("deploy_boot_s")
	if err != nil {
		return nil, err
	}
	pause, err := s.Timings.Millis("deploy_hello_ms")
	if err != nil {
		return nil, err
	}
	end := time.Now().Add(limit)
	nextCheck := t0.Add(stuckEvery)
	for time.Now().Before(end) {
		try := time.Now().Add(2 * time.Second)
		if try.After(end) {
			try = end
		}
		h, _, err := s.X.Hello(try)
		if err == nil && h.Boot != old {
			if wantTag != "" && h.Tag != wantTag {
				return nil, fmt.Errorf("the console came back (boot id %08x) as build %q, not %q: it did not boot the image that was asked for", h.Boot, h.Tag, wantTag)
			}
			s.Hello = h
			writeBootLast(h.Boot)
			return &BootResult{Hello: h, Took: time.Since(t0)}, nil
		}
		if err == nil && stuck != nil && time.Now().After(nextCheck) {
			nextCheck = time.Now().Add(stuckEvery) // asked again about every 2 s until the new boot or the limit
			if serr := stuck(); serr != nil {
				return nil, serr
			}
		}
		if err != nil && !errors.Is(err, errTimeout) {
			return nil, err
		}
		time.Sleep(pause)
	}
	return nil, fmt.Errorf("the console did not say hello within %v after the request: %s: %w", limit, noHelloHint, errTimeout)
}

// Relaunch asks the console for a quick relaunch (H0, #764): it pokes the request cells of src/dev/rl.c
// (rl_name, rl_mask, rl_drill, then rl_req = 1 last), waits for a hello with a new boot id and then for the Present counter to advance.
// xbe "" relaunches the console's own image. The console builds the LaunchDataPage and calls the
// stock HalReturnToFirmware(2) from its game thread, so it needs a build that has rl.c (dev) and a
// game thread that reaches a Present. mask / drill must be 0: the LaunchData carry does not reach the next boot yet (#764, #763 P7).
func (s *Session) Relaunch(xbe, wantTag string, mask, drill uint32) (*BootResult, error) {
	xbe = strings.ReplaceAll(xbe, "/", "\\") // the console's folders use backslashes
	if len(xbe) >= relaunchNameMax {
		return nil, fmt.Errorf("xbe name %q is %d bytes: the console's rl_name holds %d", xbe, len(xbe), relaunchNameMax-1)
	}
	if err := s.requireSlotFree(); err != nil {
		return nil, err
	}
	if err := s.checkRelaunchTarget(xbe); err != nil {
		return nil, err
	}
	t, err := s.Symbols()
	if err != nil {
		return nil, err
	}
	sym := tableLookup(t)
	var addr [5]uint32
	for i, n := range []string{"rl_name", "rl_mask", "rl_drill", "rl_req", "rl_st"} {
		if addr[i], err = sym(n); err != nil {
			return nil, fmt.Errorf("%w (relaunch needs the dev build with src/dev/rl.c)", err)
		}
	}
	name := make([]byte, relaunchNameMax)
	copy(name, xbe)
	reqs := []PokeReq{
		{Addr: addr[0], Data: name},
		{Addr: addr[1], Data: binary.LittleEndian.AppendUint32(nil, mask)},
		{Addr: addr[2], Data: binary.LittleEndian.AppendUint32(nil, drill)},
		{Addr: addr[3], Data: binary.LittleEndian.AppendUint32(nil, 1)},
	}
	old := s.Hello.Boot
	t0 := time.Now()
	sts, err := s.X.Poke(reqs, s.Soon())
	if err != nil {
		return nil, err
	}
	for i, st := range sts {
		if st != 0 {
			return nil, fmt.Errorf("the console refused the poke of %s: %s", []string{"rl_name", "rl_mask", "rl_drill", "rl_req"}[i], pokeStatusText(st))
		}
	}
	stuck := func() error {
		res, err := s.X.Peek([]PeekReq{{Addr: addr[4], Len: 4}, {Addr: addr[4] + 4, Len: 4}}, s.Soon())
		if err != nil || len(res) != 2 || len(res[0].Data) < 4 || len(res[1].Data) < 4 {
			return nil
		}
		st, e := binary.LittleEndian.Uint32(res[0].Data), binary.LittleEndian.Uint32(res[1].Data)
		if st == 2 {
			return fmt.Errorf("the console refused the relaunch (rl_st=2, rl_err=%d: %s)", e, relaunchErrText(e))
		}
		return nil
	}
	res, err := s.waitBoot(old, wantTag, t0, stuck)
	if err != nil {
		return nil, err
	}
	if err := s.waitFrames(res, t0); err != nil {
		return nil, err
	}
	return res, nil
}

// waitFrames: the new boot only counts as back when its Present counter advances (two status reads,
// presents increasing): a hello alone says the network is up, not that the game draws (the owner saw
// video re-sync after the hello). res.Frames is the time from the request to that proof.
func (s *Session) waitFrames(res *BootResult, t0 time.Time) error {
	limit, err := s.Timings.Seconds("deploy_boot_s")
	if err != nil {
		return err
	}
	if framesLimit > 0 {
		limit = framesLimit
	}
	end := time.Now().Add(limit)
	var p0 uint32
	have := false
	for time.Now().Before(end) {
		try := time.Now().Add(2 * time.Second)
		if try.After(end) {
			try = end
		}
		st, _, err := s.X.Status(try)
		if err == nil {
			if st.Boot != res.Hello.Boot {
				return fmt.Errorf("the console rebooted again (boot id %08x -> %08x) before its frames were confirmed", res.Hello.Boot, st.Boot)
			}
			if !have {
				p0, have = st.Presents, true
			} else if int32(st.Presents-p0) > 0 {
				res.Frames = time.Since(t0)
				return nil
			}
		} else if !errors.Is(err, errTimeout) {
			return err
		}
		time.Sleep(framesPoll)
	}
	return fmt.Errorf("boot id %08x said hello %.1f s after the request but its Present counter did not advance within %v: the game is not drawing (hung while loading?): %w", res.Hello.Boot, res.Took.Seconds(), limit, errTimeout)
}

const relaunchNameMax = 48

// framesLimit, when set (tests), replaces deploy_boot_s as the wait for the Present counter to advance.
var framesLimit time.Duration

// framesPoll is the pause between the status reads that prove the Present counter advances; tests shorten it.
var framesPoll = 250 * time.Millisecond

func relaunchErrText(e uint32) string {
	switch e {
	case 1:
		return "bad request value"
	case 2:
		return "HalReturnToFirmware's stock bytes were not saved"
	case 3:
		return "the profiler's IDT hook is in: poke prof_req=u32:2 first"
	case 4:
		return "the slow-disk hook is in: turn ds_req off first"
	case 5:
		return "no image name"
	case 6:
		return "no LaunchDataPage memory (dev region cap?)"
	case 7:
		return "no STICKY carrier"
	case 8:
		return "the D: link cannot be read (no game root)"
	case 9:
		return "no name and the running image is not under the game root"
	case 10:
		return "empty or bad name"
	case 11:
		return "path too long for the launch page"
	}
	return "unknown"
}

// Hold watches the new build for d: status must keep answering, the boot id stay the same and
// the Present counter advance; a build that reboots or stalls here is not promoted.
func (s *Session) Hold(d time.Duration) error {
	poll, err := s.Timings.Millis("deploy_hold_poll_ms")
	if err != nil {
		return err
	}
	boot := s.Hello.Boot
	first := true
	var p0, p1 uint32
	end := time.Now().Add(d)
	for time.Now().Before(end) {
		st, _, err := s.X.Status(time.Now().Add(3 * time.Second))
		if err != nil {
			return fmt.Errorf("health hold: the console stopped answering: %w", err)
		}
		if st.Boot != boot {
			return fmt.Errorf("health hold: the console rebooted (boot id %08x -> %08x): a boot loop", boot, st.Boot)
		}
		if first {
			p0, first = st.Presents, false
		}
		p1 = st.Presents
		time.Sleep(poll)
	}
	if p1 == p0 {
		return fmt.Errorf("health hold: the Present counter stayed at %d for %v: the game thread is not running frames", p0, d)
	}
	return nil
}

// requireSlotFree refuses a reboot or launch while an xw job holds the console's job slot (a put or
// get in flight would be cut off, a half-written .tmp left). It asks with a harmless df job: busy
// after a short wait is a refusal; a console without the job op is not checked.
// stuckEvery is how often a waiting relaunch asks the console whether it refused; tests shorten it.
var stuckEvery = 2 * time.Second

// slotProbeWait is how long the df probe waits for a busy slot; tests shorten it.
var slotProbeWait = 2 * time.Second

func (s *Session) requireSlotFree() error {
	op, err := s.X.op("job")
	if err != nil || op == 0 {
		return nil
	}
	cfg := s.Bulk
	if _, err := s.X.RunJob(jobDf, 0, 0, nil, cfg, time.Now().Add(slotProbeWait)); err != nil {
		if errors.Is(err, errBusySlot) {
			return fmt.Errorf("an xw job (put, get, ...) holds the console's job slot; a reboot or launch would cut it off: wait for it (it ends after 60 s without progress) or finish it with the same command and --resume")
		}
	}
	return nil
}

const noHelloHint = "the console may be locked (the owner resets it) or sitting at the dashboard (the xbe did not load: the owner launches it)"

// relaunchLocalDirs are the folders searched for a local build of the same file name (builds/ of the repo).
var relaunchLocalDirs = []string{"builds"}

// checkRelaunchTarget refuses a relaunch before anything is poked when the xbe is not on the console (a missing file lands the console
// on the dashboard), or when its size or crc32 differs from a local build of the same name (a stale upload). A name starting with a
// backslash is an absolute device path: not checkable here. A name is relative to the game root, the console's D: (#767).
func (s *Session) checkRelaunchTarget(xbe string) error {
	if xbe == "" || strings.HasPrefix(xbe, "\\") {
		return nil
	}
	remote := normRemote(xbe)
	crc, size, ok, err := s.HashIf(remote, s.Soon())
	if err != nil {
		return err
	}
	if !ok {
		return fmt.Errorf("%s is not on the console (relative to the game root, D:\\): xbx put it first; nothing was sent", remote)
	}
	for _, dir := range relaunchLocalDirs {
		local := filepath.Join(dir, path.Base(remote))
		if _, serr := os.Stat(local); serr != nil {
			continue
		}
		lsize, lcrc, cerr := crcFile(local)
		if cerr != nil {
			return cerr
		}
		if int64(size) != lsize || crc != lcrc {
			return fmt.Errorf("%s on the console (size %d, crc32 %08x) differs from the local build %s (size %d, crc32 %08x): xbx put it again; nothing was sent", remote, size, crc, local, lsize, lcrc)
		}
		break
	}
	return nil
}
