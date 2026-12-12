package main

import (
	"encoding/binary"
	"errors"
	"fmt"
	"strings"
	"time"
)

// Relaunch, boot wait, health hold and the record of builds that ran healthy.

// BootResult is a console that came back with a new boot.
type BootResult struct {
	Hello HelloInfo
	Took  time.Duration // from the reboot request to the hello
}

// Launch asks for the cold boot (file "": xl reboot, mode 0: the game thread's SMC reset; the modchip
// then boots dev.xbe) or, with a file name, for the console's launch op of that file (test.xbe: a trial boot), and waits for the hello of the new boot. wantTag != "" also demands that
// build tag: a console that comes up as another build (the boot guard fell back) is an error.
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
// given, runs once if the old boot is still answering 2 s after the request: a non-nil error ends the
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
	checked := stuck == nil
	for time.Now().Before(end) {
		try := time.Now().Add(2 * time.Second)
		if try.After(end) {
			try = end
		}
		h, _, err := s.X.Hello(try)
		if err == nil && h.Boot != old {
			if wantTag != "" && h.Tag != wantTag {
				return nil, fmt.Errorf("the console came back (boot id %08x) as build %q, not %q: the boot guard probably fell back to good.xbe; read the console's crash.log", h.Boot, h.Tag, wantTag)
			}
			s.Hello = h
			writeBootLast(h.Boot)
			return &BootResult{Hello: h, Took: time.Since(t0)}, nil
		}
		if err == nil && !checked && time.Since(t0) > 2*time.Second {
			checked = true
			if serr := stuck(); serr != nil {
				return nil, serr
			}
		}
		if err != nil && !errors.Is(err, errTimeout) {
			return nil, err
		}
		time.Sleep(pause)
	}
	return nil, fmt.Errorf("the console did not say hello within %v after the request: it is locked (a build that dies early is not recovered by itself) and needs a power cycle or the owner's relaunch: %w", limit, errTimeout)
}

// Relaunch asks the console for a quick relaunch (H0, #764): it pokes the request cells of src/dev/rl.c
// (rl_name, rl_mask, rl_drill, then rl_req = 1 last) and waits for a hello with a new boot id.
// xbe "" relaunches the console's own image. The console builds the LaunchDataPage and calls the
// stock HalReturnToFirmware(2) from its game thread, so it needs a build that has rl.c (dev) and a
// game thread that reaches a Present. mask / drill ride in the LaunchData area to the next boot.
func (s *Session) Relaunch(xbe, wantTag string, mask, drill uint32) (*BootResult, error) {
	xbe = strings.ReplaceAll(xbe, "/", "\\") // the console's folders use backslashes
	if len(xbe) >= relaunchNameMax {
		return nil, fmt.Errorf("xbe name %q is %d bytes: the console's rl_name holds %d", xbe, len(xbe), relaunchNameMax-1)
	}
	if err := s.requireSlotFree(); err != nil {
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
	return s.waitBoot(old, wantTag, t0, stuck)
}

const relaunchNameMax = 48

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
func (s *Session) requireSlotFree() error {
	op, err := s.X.op("job")
	if err != nil || op == 0 {
		return nil
	}
	cfg := s.Bulk
	if _, err := s.X.RunJob(jobDf, 0, 0, nil, cfg, time.Now().Add(2*time.Second)); err != nil {
		if errors.Is(err, errBusySlot) {
			return fmt.Errorf("an xw job (put, get, ...) holds the console's job slot; a reboot or launch would cut it off: wait for it (it ends after 60 s without progress) or finish it with the same command and --resume")
		}
	}
	return nil
}
