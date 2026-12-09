package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// D:\h720boot.flg, the boot guard's record (src/dev/hang.c struct bg_rec): u32 magic 'H7BG',
// u32 state, char cur[40], char bad[40], u32 strikes, stage, prev, seq, ini_ok, ini_cur, ini streak bits (#635; 92 / 100 / 104 / 116 B; the guard reads under 92 B as torn).
// cur and bad are "<leaf>|<tag>" with the leaf in lower case (dev.xbe, test.xbe, good.xbe).
// state: 0 clear (the attempt got healthy, or a reset), 1 pending (never reached healthy),
// 2 planned relaunch, 3 crash after healthy. stage 5 = healthy (60 s, 600 Presents and a map load).
const (
	bgMagic    = 0x47423748
	bgHealthy  = 5
	bgPresent  = 4
	bgFileName = "h720boot.flg"
)

type BootRec struct {
	OK      bool // magic and length good
	State   uint32
	Cur     string
	Bad     string
	Strikes uint32
	Stage   uint32 // 0 when the record is older than 100 B
	HasStg  bool
}

func parseBootRec(b []byte) BootRec {
	var r BootRec
	if len(b) < 92 || le32(b, 0) != bgMagic {
		return r
	}
	r.OK, r.State = true, le32(b, 4)
	r.Cur, r.Bad = cstr(b[8:48]), cstr(b[48:88])
	if len(b) >= 92 {
		r.Strikes = le32(b, 88)
	}
	if len(b) >= 100 {
		r.Stage, r.HasStg = le32(b, 92), true
	}
	return r
}

// is: the record's attempt (cur or bad) names leaf|tag; the tag compare is case-blind and takes a
// tag the guard cut short.
func idMatch(rec, leaf, tag string) bool {
	rec = strings.ToLower(rec)
	want := strings.ToLower(leaf + "|" + tag)
	return rec != "" && (rec == want || strings.HasPrefix(want, rec) && len(rec) >= 39)
}

// BadFor: the guard struck this tag out (as dev.xbe or as test.xbe): it would boot good.xbe or
// the fallback at once.
func (r BootRec) BadFor(tag string) bool {
	return r.OK && (idMatch(r.Bad, "dev.xbe", tag) || idMatch(r.Bad, "test.xbe", tag))
}

// HealthyAs: the last attempt was this tag, as dev.xbe or test.xbe, and the guard marked it
// healthy (state clear, stage 5) and it is not the one recorded bad.
func (r BootRec) HealthyAs(tag string) bool {
	if !r.OK || !r.HasStg || r.State != 0 || r.Stage != bgHealthy || r.BadFor(tag) {
		return false
	}
	return idMatch(r.Cur, "dev.xbe", tag) || idMatch(r.Cur, "test.xbe", tag)
}

// Running: the record says the attempt of leaf|tag is the running one, at least at its first Present.
func (r BootRec) Running(leaf, tag string) bool {
	return r.OK && idMatch(r.Cur, leaf, tag) && !idMatch(r.Bad, leaf, tag) && (!r.HasStg || r.Stage >= bgPresent) && (r.State == 0 || r.State == 1)
}

// BootRec reads D:\h720boot.flg from the console (a one-file get).
func (s *Session) BootRec() (BootRec, error) {
	dir, err := os.MkdirTemp("", "xbx-bootrec")
	if err != nil {
		return BootRec{}, err
	}
	defer os.RemoveAll(dir)
	dst := filepath.Join(dir, bgFileName)
	if _, _, ok, err := s.HashIf(bgFileName, s.Soon()); err != nil || !ok {
		return BootRec{}, err // no record: nothing recorded healthy or bad
	}
	if _, err := s.GetFiles([]string{bgFileName}, map[string]string{bgFileName: dst}, false); err != nil {
		return BootRec{}, err
	}
	b, err := os.ReadFile(dst)
	if err != nil {
		return BootRec{}, err
	}
	return parseBootRec(b), nil
}

// ---- which tag a console image is (the deploys this tool made)

type imageEntry struct {
	Tag string `json:"tag"`
	At  string `json:"at"`
}

func imagesPath() (string, error) {
	a, err := agentDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(a, "xbx_images.json"), nil
}

// loadImages reads the local record crc32 -> tag of images that this tool promoted to dev.xbe.
// It says what a file is, never that it is healthy: health comes from the console's boot record.
func loadImages() map[string]imageEntry {
	m := map[string]imageEntry{}
	if p, err := imagesPath(); err == nil {
		if b, err := os.ReadFile(p); err == nil {
			json.Unmarshal(b, &m)
		}
	}
	return m
}

func saveImages(m map[string]imageEntry) error {
	p, err := imagesPath()
	if err != nil {
		return err
	}
	b, _ := json.MarshalIndent(m, "", "  ")
	return os.WriteFile(p, b, 0o644)
}

func crcKey(crc uint32) string { return fmt.Sprintf("%08x", crc) }

func nowStamp() string { return time.Now().UTC().Format(time.RFC3339) }
