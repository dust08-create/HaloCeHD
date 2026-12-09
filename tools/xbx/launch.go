package main

import (
	"errors"
	"fmt"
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
	limit, err := s.Timings.Seconds("deploy_boot_s")
	if err != nil {
		return nil, err
	}
	pause, err := s.Timings.Millis("deploy_hello_ms")
	if err != nil {
		return nil, err
	}
	end := time.Now().Add(limit)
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
		if err != nil && !errors.Is(err, errTimeout) {
			return nil, err
		}
		time.Sleep(pause)
	}
	return nil, fmt.Errorf("the console did not say hello within %v after the reboot request: it is locked (a build that dies early is not recovered by itself) and needs a power cycle; dev.xbe boots again after it: %w", limit, errTimeout)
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
