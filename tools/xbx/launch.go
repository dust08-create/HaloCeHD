package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"time"
)

// Relaunch, boot wait, health hold and the record of builds that ran healthy.

// BootResult is a console that came back with a new boot.
type BootResult struct {
	Hello HelloInfo
	Took  time.Duration // from the reboot request to the hello
}

// Launch asks for the cold boot (xl reboot, mode 0: the game thread's SMC reset; the modchip
// then boots dev.xbe) and waits for the hello of the new boot. wantTag != "" also demands that
// build tag: a console that comes up as another build (the boot guard fell back) is an error.
// It reports done only after the relaunched console has said hello.
func (s *Session) Launch(wantTag string) (*BootResult, error) {
	old := s.Hello.Boot
	t0 := time.Now()
	if err := s.X.Reboot(s.Soon()); err != nil {
		return nil, err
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
			return &BootResult{Hello: h, Took: time.Since(t0)}, nil
		}
		if err != nil && !errors.Is(err, errTimeout) {
			return nil, err
		}
		time.Sleep(pause)
	}
	return nil, fmt.Errorf("the console did not say hello within %v after the reboot request: %w", limit, errTimeout)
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

// ---- builds that ran healthy

type provenEntry struct {
	Tag string `json:"tag"`
	At  string `json:"at"`
}

func provenPath() (string, error) {
	a, err := agentDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(a, "xbx_proven.json"), nil
}

// loadProven reads the record of images (by crc32 of the .xbe) that ran through a deploy's
// health hold. Local only: it is what lets a later deploy keep the old dev.xbe as good.xbe.
func loadProven() map[string]provenEntry {
	m := map[string]provenEntry{}
	p, err := provenPath()
	if err != nil {
		return m
	}
	if b, err := os.ReadFile(p); err == nil {
		json.Unmarshal(b, &m)
	}
	return m
}

func saveProven(m map[string]provenEntry) error {
	p, err := provenPath()
	if err != nil {
		return err
	}
	b, _ := json.MarshalIndent(m, "", "  ")
	return os.WriteFile(p, b, 0o644)
}

func crcKey(crc uint32) string { return fmt.Sprintf("%08x", crc) }
