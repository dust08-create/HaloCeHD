package main

import "strings"

// The console sweep as a command step (#700): `xbx gc` and `xbx seat release` run it, sweep.go does it.

// seatHeld says, without a word of output, whether this ticket holds a live seat.
func (c *Ctx) seatHeld() (*Lock, bool) {
	if c.Ticket == "" {
		return nil, false
	}
	env, err := realSeatEnv()
	if err != nil {
		return nil, false
	}
	cur, err := env.Read()
	if err != nil || cur == nil || env.StaleReason(cur) != "" || cur.Ticket != c.Ticket {
		return nil, false
	}
	return cur, true
}

// protectedScenes are the scenes (names without .bin) that rotation must keep: every row of
// data/scenes.tsv and agent/scenes.local.tsv.
func protectedScenes(extra ...string) map[string]bool {
	m := map[string]bool{}
	if rows, err := loadScenes(); err == nil {
		for _, r := range rows {
			m[r.Name] = true
		}
	}
	for _, e := range extra {
		m[e] = true
	}
	return m
}

// consoleSweep runs the sweep on an open session and reports it. Exit 1 when a stray sits in the
// game root or the sweep failed, 3 when the console stopped answering.
func (c *Ctx) consoleSweep(s *Session, o SweepOpts) int {
	o.Protect = protectedScenes()
	r, err := s.Sweep(o)
	if err != nil {
		return c.Fatal(s, err)
	}
	c.Detail = "console sweep"
	code := ExitOK
	if len(r.Strays) > 0 {
		code = ExitFailed
	}
	c.Emit(map[string]any{"ok": code == ExitOK, "dry_run": o.Dry, "console": r}, r.Text())
	return code
}

// makeRoomFor rotates the owning folders a put is about to fill (the oldest entries go first) so the
// files fit under the folder's caps. A put that cannot fit even in an empty folder is refused.
func (c *Ctx) makeRoomFor(s *Session, files []PutFile, removed *[]string) int {
	type need struct {
		n     int
		bytes int64
	}
	by := map[string]*need{}
	for _, f := range files {
		p := strings.Split(strings.ToLower(normRemote(f.Remote)), "/")
		if len(p) < 3 || p[0] != devRoot {
			continue
		}
		if by[p[1]] == nil {
			by[p[1]] = &need{}
		}
		by[p[1]].n++
		by[p[1]].bytes += f.Size
	}
	for _, f := range devFolders {
		nd := by[f.Name]
		if nd == nil {
			continue
		}
		r, err := s.MakeRoom(f.Name, nd.n, nd.bytes, protectedScenes())
		if r != nil {
			*removed = append(*removed, r.Removed...)
		}
		if err != nil {
			if errorsIsDown(err) {
				return c.Fatal(s, err)
			}
			return c.Refuse("over-cap", err.Error(), nil)
		}
	}
	return ExitOK
}

// releaseSweep is the console step of `seat release`: while this ticket still holds the seat, empty
// the agent scratch folder and check the game root. It never stops the release: a console that does
// not answer is said and skipped (exit 0); a stray in the game root is exit 1.
func (c *Ctx) releaseSweep(bind, holder string) int {
	l, ok := c.seatHeld()
	if !ok || l.Holder != holder {
		return ExitOK // nothing held, not ours, or another holder: the release itself says so, and nothing is swept first
	}
	s, rc := c.Open(bind)
	if s == nil {
		if rc == ExitDown {
			c.Errorf("xbx: the console did not answer: game-root check and scratch wipe skipped; run xbx gc --console --wipe-scratch when it is back\n")
			return ExitOK
		}
		return ExitOK // refused or failed to open: the release itself still goes ahead
	}
	defer s.Close()
	return c.consoleSweep(s, SweepOpts{Wipe: true})
}

// NewLayout says whether the running build writes and reads the h720dev folders (#700). The build
// that has devdir.c names dd_room in its symbol table; an older build (or one whose symbols are not
// here) keeps its scenes, captures and recordings in the game root, and xbx must not move them or
// look anywhere else: the rollout is the build's, not xbx's.
func (s *Session) NewLayout() bool {
	if s.layout == 0 {
		s.layout = 2
		if t, err := s.Symbols(); err == nil && len(t.Lookup("dd_room", true)) > 0 {
			s.layout = 1
		}
	}
	return s.layout == 1
}

// sceneFile is the console path of scene name on the running build.
func (s *Session) sceneFile(name string) string {
	if s.NewLayout() {
		return devRoot + "/scenes/" + name + ".bin"
	}
	return "scene_" + name + ".bin"
}
