package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
)

// Relaunch detection. The console relaunches itself after a crash within about 5 s, which looks
// like "the game backed out to the main menu". Every action that waits records the boot id the
// session opened with; a different boot id afterwards is a CRASH + relaunch, never a back-out.
// Across commands agent/boot_last.json holds the last boot id xbx saw: a change nobody asked for
// (launch, reboot and deploy update it) is named on the next command.

// CrashedErr is a console that restarted while xbx was waiting on it.
type CrashedErr struct {
	Was, Now uint32
	During   string
}

// crashedMarker starts every CrashedErr message; Ctx.Fail turns a message with it into exit 4.
const crashedMarker = "CRASHED + relaunched"

func (e *CrashedErr) Error() string {
	return fmt.Sprintf("CRASHED + relaunched: the console's boot id changed from %08x to %08x during %s. This is not a back-out to the menu: the game died and was relaunched. The owner relaunches; xbx status shows the build; there is no crash record (D-proc-224..227)", e.Was, e.Now, e.During)
}

// checkBoot compares a reply's boot id with the session's.
func (s *Session) checkBoot(now uint32, during string) error {
	if s.Hello.Boot != 0 && now != 0 && now != s.Hello.Boot {
		return &CrashedErr{s.Hello.Boot, now, during}
	}
	return nil
}

func bootLastPath() string {
	a, err := agentDir()
	if err != nil {
		return ""
	}
	return filepath.Join(a, "boot_last.json")
}

func readBootLast() uint32 {
	b, err := os.ReadFile(bootLastPath())
	if err != nil {
		return 0
	}
	var v struct{ Boot uint32 }
	json.Unmarshal(b, &v)
	return v.Boot
}

func writeBootLast(boot uint32) {
	if p := bootLastPath(); p != "" {
		b, _ := json.Marshal(map[string]uint32{"boot": boot})
		os.WriteFile(p, b, 0o644)
	}
}

// noteBoot is called when a command opens its session: a boot id that is not the one xbx last saw
// means the console restarted since then.
func (c *Ctx) noteBoot(s *Session) {
	last := readBootLast()
	writeBootLast(s.Hello.Boot)
	if last != 0 && last != s.Hello.Boot {
		c.BootNote = fmt.Sprintf("the console restarted since xbx last looked (boot id %08x -> %08x). If you did not launch or deploy, it CRASHED and was relaunched. The owner relaunches; xbx status shows the build; there is no crash record (D-proc-224..227)", last, s.Hello.Boot)
		if !c.JSON {
			c.Errorf("xbx: note: %s\n", c.BootNote)
		}
	}
}

// crashOr turns a failed wait into CRASHED when the console's boot id changed meanwhile.
func (s *Session) crashOr(err error, during string) error {
	if err == nil {
		return nil
	}
	if st, _, serr := s.X.Status(s.Soon()); serr == nil {
		if cerr := s.checkBoot(st.Boot, during); cerr != nil {
			return cerr
		}
	}
	return err
}

// rememberLevel records a campaign level the console is in: the level carousel opens on the level
// last PLAYED (by any means, a scene load too), which is where the next menu walk starts.
func rememberLevel(m string) {
	if lv, err := loadLevels(); err == nil && slices.Index(lv, m) >= 0 {
		writeMenuLast(m)
	}
}
