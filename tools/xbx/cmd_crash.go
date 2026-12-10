package main

import (
	"encoding/binary"
	"errors"
	"flag"
	"fmt"
	"hash/crc32"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// #671 (#659 S2): the dw module writes one folder per crash, D:\crashes\C<seq>-<crc16>\report.txt (the folder name is the crash id; nine kept, the tenth rotates the oldest out).
// ls lists them with their ids, pull downloads every file below D:\crashes, decode names the id, cause, drill and site. D:\crash.log and the two-slot D:\crashes\crashNNNN.txt are the
// old formats: still read when a console holds them, no longer written.
//
// crash ls / pull / decode. The console keeps crash reports on its disk: D:\crash.log (four
// 16 KB slots, each "H720 CRASH OK len= crc= seq=" + a CRC-checked body: the crash catcher's
// text, the bugcheck record, the hang record of the watchdog) and D:\crashes\crashNNNN.txt (two
// slots, the same text). ls and pull use the file ops; decode runs on the PC alone: it reads the
// slots, checks their CRC, and symbolizes the code addresses in the text against the build's own
// .nm / .map (builds/<tag>.*) and re/names.tsv. The tag is read from the report ("build <tag>",
// "build=<tag>"); --tag overrides. No symbol name lives in this file.

const crashSlot = 16 * 1024

var crashMark = regexp.MustCompile(`^H720 (CRASH|DEBUG) OK len=([0-9A-F]{8}) crc=([0-9A-F]{8})(?: seq=([0-9A-F]{8}))? *\r\n`)

// CrashReport is one valid slot of a crash.log (or a whole plain-text report).
type CrashReport struct {
	Slot int
	Seq  uint32
	Kind string
	Body []byte
}

// readCrashReports takes the slots of a pulled crash.log whose length and CRC hold, newest first.
// A file that is not a slot file (a D:\crashes report, an old plain log) is one report as it is.
func readCrashReports(data []byte) []CrashReport {
	var out []CrashReport
	marked := false // some slot header is there: a damaged slot file is never read as a plain report
	for slot := 0; slot < 4; slot++ {
		base := slot * crashSlot
		if base >= len(data) {
			break
		}
		end := base + 64
		if end > len(data) {
			end = len(data)
		}
		m := crashMark.FindSubmatch(data[base:end])
		if m == nil {
			continue
		}
		marked = true
		n64, _ := strconv.ParseUint(string(m[2]), 16, 32)
		crc, _ := strconv.ParseUint(string(m[3]), 16, 32)
		var seq uint64
		if len(m[4]) > 0 {
			seq, _ = strconv.ParseUint(string(m[4]), 16, 32)
		}
		limit := crashSlot - 64
		if slot == 0 && len(m[4]) > 0 {
			limit -= 64
		}
		n := int(n64)
		if n > limit || base+64+n > len(data) {
			continue
		}
		body := data[base+64 : base+64+n]
		if uint64(crc32.ChecksumIEEE(body)) != crc {
			continue
		}
		out = append(out, CrashReport{Slot: slot, Seq: uint32(seq), Kind: strings.ToLower(string(m[1])), Body: body})
	}
	if len(out) > 0 {
		newest := out[0].Seq
		for _, r := range out[1:] {
			if d := r.Seq - newest; d > 0 && d < 0x80000000 {
				newest = r.Seq
			}
		}
		sort.SliceStable(out, func(i, j int) bool { return newest-out[i].Seq < newest-out[j].Seq })
		return out
	}
	if t := strings.Trim(string(data), " \x00\r\n"); t != "" && !marked && !strings.HasPrefix(t, "H720 ") {
		return []CrashReport{{Kind: "report", Body: []byte(t)}}
	}
	return nil
}

var (
	hexWord = regexp.MustCompile(`\b[0-9A-Fa-f]{8}\b`)
	keyHex  = regexp.MustCompile(`\b([A-Za-z_][A-Za-z_0-9.]*)=([0-9A-Fa-f]{8})\b`)
	// the tag becomes a file name (builds/<tag>.nm): only [A-Za-z0-9._-], so a report cannot name a path (#634 F5)
	buildTag = regexp.MustCompile(`(?:\bbuild[ =])([A-Za-z0-9._-]+)`)
)

const captureMagic = "BUG040 CAPTURE1\n"

var captureRegs = []string{"edi", "esi", "ebx", "edx", "ecx", "eax", "ebp", "eip", "cs", "eflags", "esp", "ss"}

// reportTag reads the build tag out of a report's text.
func reportTag(text string) string {
	if m := buildTag.FindStringSubmatch(text); m != nil && validTag.MatchString(m[1]) { // not ".." or "." (a path part)
		return m[1]
	}
	return ""
}

// codeSym names addr as sym+0xOFF if it falls in the image and a code symbol lies within reach below it.
func codeSym(t *SymTab, addr uint32) string {
	const reach = 0x4000
	if t == nil || addr < 0x11000 || addr >= 0x800000 {
		return ""
	}
	s, off, ok := t.Nearest(addr)
	if !ok || off > reach {
		return ""
	}
	if s.Src == "names" && s.Kind == "data" {
		return ""
	}
	if s.Src == "nm" && strings.ContainsAny(s.Kind, "bBdDrRvVsS") {
		return ""
	}
	if off == 0 {
		return s.Name
	}
	return fmt.Sprintf("%s+%#x", s.Name, off)
}

// dwHeader reads the first lines of a dw report ("H7 CRASH REPORT v1 id=C0007-5A3C build=TAG", then "cause=HANG ... drill=3 (PASSIVE spin)"):
// the crash id, the cause and the drill, or "" for a report of another format. src/dw/dw_boot.c writes them.
var (
	dwID    = regexp.MustCompile(`^H7 CRASH REPORT v\d+ id=(C\d+-[0-9A-Fa-f]{4})\b`)
	dwCause = regexp.MustCompile(`(?m)^cause=([A-Z0-9]+)\b`)
	dwDrill = regexp.MustCompile(`(?m)\bdrill=(\d+) \(([^)\n]*)\)`)
)

func dwHeader(text string) (id, cause, drill string) {
	m := dwID.FindStringSubmatch(text)
	if m == nil {
		return "", "", ""
	}
	id = m[1]
	if c := dwCause.FindStringSubmatch(text); c != nil {
		cause = c[1]
	}
	if d := dwDrill.FindStringSubmatch(text); d != nil && d[1] != "0" {
		drill = d[1] + " " + d[2]
	}
	return id, cause, drill
}

// crashIDName is a crash folder of the dw module: C<seq>-<4 hex>.
var crashIDName = regexp.MustCompile(`^C\d+-[0-9A-Fa-f]{4}$`)

// noRegs: the report says its registers are not a captured context (dw_text prints regs_valid=).
var noRegs = regexp.MustCompile(`regs_valid=0{8}`)

// DecodedCrash is the result of decoding one report.
type DecodedCrash struct {
	ID    string   `json:"id,omitempty"`    // the crash id (the folder name on D:\crashes)
	Cause string   `json:"cause,omitempty"` // EXC, KBCEX, KBC, HRTF, HANG
	Drill string   `json:"drill,omitempty"` // the drill class the build fired, when it was one
	Tag   string   `json:"build"`
	Title string   `json:"title"`
	Site  string   `json:"site"`  // the best guess: sym+off
	Why   string   `json:"why"`   // where the site came from
	Lines []string `json:"lines"` // the report as text with annotations
}

// decodeCrash renders one report body: the title, the site, the named values and the stack words
// that land in code, each with its symbol. t may be nil (no symbols: the site is a raw address).
func decodeCrash(body []byte, t *SymTab) DecodedCrash {
	var d DecodedCrash
	var site uint32
	var siteWhy string
	text := string(body)
	var pre []string
	if strings.HasPrefix(text, captureMagic) && len(body) >= 256 {
		var b [64]uint32
		for i := range b {
			b[i] = binary.LittleEndian.Uint32(body[i*4:])
		}
		text = string(body[256:])
		if b[7] != 0 && b[6] <= 256 && b[11] <= 16 {
			var parts []string
			// b[9] counts the stack words that look like a trap context (src/dev/telem.c tl_fcapture): one is a
			// fair read, several mean the first one is only a candidate, never an unwind (#634 F6)
			label, why := "saved context: ", "eip of the saved trap context"
			if b[9] > 1 {
				label = fmt.Sprintf("saved context candidate (first of %d matches): ", b[9])
				why = fmt.Sprintf("eip of the first of %d saved-context candidates", b[9])
			}
			for i, n := range captureRegs {
				v := b[12+i]
				if s := codeSym(t, v); s != "" {
					parts = append(parts, fmt.Sprintf("%s=%08x (%s)", n, v, s))
				} else {
					parts = append(parts, fmt.Sprintf("%s=%08x", n, v))
				}
				if n == "eip" && site == 0 && codeSym(t, v) != "" {
					site, siteWhy = v, why
				}
			}
			pre = append(pre, label+strings.Join(parts, " "))
		}
	}
	if k := strings.Index(text, "HANG REC v1 "); k >= 0 {
		text = text[k:]
	}
	text = strings.ReplaceAll(text, "\r\n", "\n")
	lines := strings.Split(strings.TrimRight(text, "\n \x00"), "\n")
	if len(lines) > 0 {
		d.Title = strings.TrimSpace(lines[0])
		if len(d.Title) > 160 {
			d.Title = d.Title[:160]
		}
	}
	d.Tag = reportTag(text)
	d.ID, d.Cause, d.Drill = dwHeader(text)
	d.Lines = append(d.Lines, pre...)
	// values named on the header lines: eip=, caller=, ret=, ... each shown with its symbol; the first code one is the site
	instack := false
	var stack []uint32
	for li, ln := range lines {
		low := strings.ToLower(ln)
		if li < 6 && !instack {
			var note []string
			for _, m := range keyHex.FindAllStringSubmatch(ln, -1) {
				v64, _ := strconv.ParseUint(m[2], 16, 32)
				v := uint32(v64)
				if s := codeSym(t, v); s != "" {
					note = append(note, fmt.Sprintf("%s=%08x (%s)", m[1], v, s))
					if site == 0 && (strings.Contains(m[1], "eip") || strings.Contains(m[1], "ret") || strings.Contains(m[1], "caller")) {
						site, siteWhy = v, m[1]+" in the report header"
					}
				}
			}
			if len(note) > 0 {
				d.Lines = append(d.Lines, "named code addresses: "+strings.Join(note, " "))
			}
		}
		switch {
		case strings.HasPrefix(low, "stack from") || strings.HasPrefix(low, "stack n="):
			instack = true
			continue
		case strings.HasPrefix(low, "bc frame"), strings.HasPrefix(low, "gown"), strings.HasPrefix(low, "nv2a"), strings.HasPrefix(low, "fr current"):
			instack = false
		}
		if instack {
			for _, w := range hexWord.FindAllString(ln, -1) {
				v64, _ := strconv.ParseUint(w, 16, 32)
				stack = append(stack, uint32(v64))
			}
		}
	}
	var hits []string
	for i, v := range stack {
		if s := codeSym(t, v); s != "" {
			hits = append(hits, fmt.Sprintf("  [%3d] %08x  %s", i, v, s))
			if site == 0 {
				site, siteWhy = v, fmt.Sprintf("first code address on the stack (word %d)", i)
			}
		}
	}
	if len(hits) > 0 {
		d.Lines = append(d.Lines, fmt.Sprintf("stack words that land in code (%d of %d):", len(hits), len(stack)))
		if len(hits) > 40 {
			hits = append(hits[:40], fmt.Sprintf("  ... %d more", len(hits)-40))
		}
		d.Lines = append(d.Lines, hits...)
	}
	if noRegs.MatchString(text) {
		site = 0 // regs_valid=0: eip= is only a hint (the caller), the stack words are no site either; say unknown rather than guess
		d.Why = "no registers were recorded (regs_valid=0)"
	}
	switch {
	case site != 0 && t != nil:
		d.Site, d.Why = codeSym(t, site), siteWhy
	case site != 0:
		d.Site, d.Why = fmt.Sprintf("%08x", site), siteWhy
	case d.Why == "":
		d.Why = "no code address in the report resolves to a symbol"
	}
	return d
}

func crashFiles(args []string) ([]string, error) {
	var out []string
	for _, a := range args {
		fi, err := os.Stat(a)
		if err != nil {
			return nil, err
		}
		if !fi.IsDir() {
			out = append(out, a)
			continue
		}
		if _, err := os.ReadDir(a); err != nil {
			return nil, err
		}
		crashTree(a, &out)
		crashTree(filepath.Join(a, "crashes"), &out)
	}
	return out, nil
}

// crashTree appends the files of dir and the files of the crash folders (C<seq>-<hex>, one per crash id) below it.
func crashTree(dir string, out *[]string) {
	ents, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	for _, e := range ents {
		p := filepath.Join(dir, e.Name())
		if !e.IsDir() {
			*out = append(*out, p)
			continue
		}
		if !crashIDName.MatchString(e.Name()) {
			continue
		}
		if sub, err := os.ReadDir(p); err == nil {
			for _, s := range sub {
				if !s.IsDir() {
					*out = append(*out, filepath.Join(p, s.Name()))
				}
			}
		}
	}
}

// newestCrashDir is the latest folder crash pull made under agent/crash.
func newestCrashDir() (string, error) {
	a, err := agentDir()
	if err != nil {
		return "", err
	}
	ents, err := os.ReadDir(filepath.Join(a, "crash"))
	if err != nil {
		return "", errors.New("no crash pull yet (agent/crash is empty): give a file or folder, or run crash pull")
	}
	var best string
	for _, e := range ents {
		if e.IsDir() && e.Name() > best {
			best = e.Name()
		}
	}
	if best == "" {
		return "", errors.New("no crash pull yet (agent/crash is empty): give a file or folder, or run crash pull")
	}
	return filepath.Join(a, "crash", best), nil
}

func init() {
	register(&Cmd{
		Name:    "crash ls",
		Short:   "list crash reports and the boot guard counters",
		Summary: "list the crash reports on the console's disk and show its boot guard and crash counters",
		Usage:   "xbx --ticket N crash ls",
		Help: `
Lists D:\crash.log and D:\crashes\ (size and time), then the boot guard's record (the image
attempting the boot, the image marked bad, strikes, the stage it last reached) and the crash and
watchdog counters from the console's counter stream. Read-only.

Example:
  xbx --ticket 633 crash ls

Exit codes: 0 listed; 1 failed; 2 refused (no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 0 {
					return c.Refuse("usage", "crash ls takes no arguments", nil)
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				files, err := s.crashList()
				if err != nil {
					return c.Fatal(s, err)
				}
				var b strings.Builder
				for _, e := range files {
					fmt.Fprintf(&b, "%10d  %-19s %s\n", e.Size, e.MTime, e.Path)
				}
				if len(files) == 0 {
					b.WriteString("no crash folder on the console's disk\n")
				}
				res := map[string]any{"ok": true, "build_tag": s.Hello.Tag, "files": files}
				if ids := crashIDs(files); len(ids) > 0 {
					fmt.Fprintf(&b, "crash ids (oldest first, the folder names): %s\n", strings.Join(ids, " "))
					res["crash_ids"] = ids
				}
				if infos, err := s.X.Streams(s.Soon()); err == nil {
					if bi, ok := findStream(infos, "boot"); ok {
						if r, err := s.X.Pull(bi, 0, 0, s.Soon()); err == nil && r.Count == 1 {
							row := map[string]string{}
							fmt.Fprint(&b, "boot guard:")
							for i, f := range bi.Fields {
								v := bi.Row(r.Recs)[i]
								row[f.Name] = v
								if f.Name != "magic" {
									fmt.Fprintf(&b, " %s=%s", f.Name, v)
								}
							}
							b.WriteByte('\n')
							res["boot"] = row
						}
					}
					if m, _, err := s.counters(infos); err == nil {
						var names []string
						for k, v := range m {
							if v != 0 && (strings.HasPrefix(k, "crash.") || strings.HasPrefix(k, "hg.") || strings.HasPrefix(k, "bg.")) {
								names = append(names, k)
							}
						}
						sort.Strings(names)
						if len(names) > 0 {
							fmt.Fprint(&b, "counters:")
							for _, k := range names {
								fmt.Fprintf(&b, " %s=%d", k, m[k])
							}
							b.WriteByte('\n')
						}
						res["counters"] = m
					}
				}
				c.Detail = fmt.Sprintf("%d files tag=%s", len(files), s.Hello.Tag)
				c.Emit(res, b.String())
				return ExitOK
			}
		},
	})

	register(&Cmd{
		Name:    "crash pull",
		Short:   "download the crash logs from the console, optionally decode",
		Summary: "download crash.log and the crashes folder from the console, optionally decode them",
		Usage:   "xbx --ticket N crash pull [--out DIR] [--decode] [--dumps] [--bundles]",
		Help: `
Downloads D:\crash.log and every file under D:\crashes into DIR (default agent/crash/<tag>_<time>),
checked by crc like get. Nothing is deleted on the console. With --decode the reports are decoded
right after, as crash decode does. The full RAM dumps (dump.h7d, 70-100 MB each, #673) are skipped unless
--dumps: read one with crash mem, crash bt and crash rings. The S13 bundle files (input.bin, snap.bin
3.4 MB each, up to 9 folders) are skipped too unless --bundles or --dumps: xbx bundle pull ID takes one.

Arguments:
  --out DIR   where the files go
  --decode    decode what was pulled
  --dumps     also pull the full RAM dumps (dump.h7d) and the bundle files
  --bundles   also pull input.bin and snap.bin of every crash folder

Example:
  xbx --ticket 633 crash pull --decode

Exit codes: 0 pulled (also when the console has no crash files); 1 failed; 2 refused (no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			out := fs.String("out", "", "output folder")
			dec := fs.Bool("decode", false, "decode after the pull")
			dumps := fs.Bool("dumps", false, "also pull the full RAM dumps (dump.h7d) and the bundle files")
			bundles := fs.Bool("bundles", false, "also pull the S13 bundle files (input.bin, snap.bin 3.4 MB each)")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 0 {
					return c.Refuse("usage", "crash pull takes no arguments", nil)
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				files, err := s.crashList()
				if err != nil {
					return c.Fatal(s, err)
				}
				dir := *out
				if dir == "" {
					a, err := agentDir()
					if err != nil {
						return c.Fail(err.Error())
					}
					dir = filepath.Join(a, "crash", s.Hello.Tag+"_"+time.Now().Format("20060102_150405"))
				}
				var names []string
				dest := map[string]string{}
				for _, e := range files {
					if !pullable(e, *dumps, *bundles) {
						continue
					}
					names = append(names, e.Path)
					dest[e.Path] = filepath.Join(dir, filepath.FromSlash(e.Path))
				}
				var b strings.Builder
				res := map[string]any{"ok": true, "dir": dir, "build_tag": s.Hello.Tag}
				if len(names) == 0 {
					b.WriteString("the console has no crash files\n")
					c.Emit(res, b.String())
					return ExitOK
				}
				if err := os.MkdirAll(dir, 0o755); err != nil {
					return c.Fail(err.Error())
				}
				for _, n := range names {
					if err := os.MkdirAll(filepath.Dir(dest[n]), 0o755); err != nil {
						return c.Fail(err.Error())
					}
				}
				gr, err := s.GetFiles(names, dest, false)
				if err != nil {
					return c.TransferFail(s, err, "get")
				}
				fmt.Fprintf(&b, "pulled %d files into %s\n", len(gr.Files), dir)
				res["files"] = gr.Files
				if *dec {
					text, list := decodeFiles(gr.Files, "", "")
					b.WriteString(text)
					res["decoded"] = list
				}
				c.Detail = fmt.Sprintf("%d files", len(gr.Files))
				c.Emit(res, b.String())
				return ExitOK
			}
		},
	})

	register(&Cmd{
		Name:    "crash decode",
		Short:   "decode crash reports and name the crash site",
		Summary: "decode crash reports (a crash.log, a report file or a pulled folder) and name the crash site",
		Usage:   "xbx crash decode [--tag TAG] [FILE|DIR...]",
		Help: `
Reads pulled crash files on the PC (no console, no seat). A crash.log has four slots; every slot
whose length and CRC hold is decoded, newest first. For each report it prints the title, the SITE
(the best code address: the saved trap context's eip, an eip= / caller= / ret= value on the first
lines, else the first code address on the stack) as sym+0xOFFSET, the code addresses it named, and
the stack words that land in code, all symbolized against builds/<tag>.nm and .map and
re/names.tsv of the build that crashed. The tag is read from the report ("build <tag>" or
"build=<tag>"); --tag overrides it. A report of a build whose symbol files are not here is shown
with raw addresses and says so.

With no FILE it takes the newest folder crash pull made under agent/crash.

Arguments:
  --tag TAG   take the symbols of this build

Example:
  xbx crash decode agent/crash/t633pta1_20261208_231500
  xbx crash decode --tag t633pta1 crash.log

Exit codes: 0 decoded; 1 failed (nothing readable); 2 refused (no such file).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tag := fs.String("tag", "", "build tag for the symbols")
			return func(c *Ctx, pos []string) int {
				if len(pos) == 0 {
					d, err := newestCrashDir()
					if err != nil {
						return c.Refuse("no-file", err.Error(), nil)
					}
					pos = []string{d}
				}
				files, err := crashFiles(pos)
				if err != nil {
					return c.Refuse("no-file", err.Error(), nil)
				}
				text, list := decodeFiles(files, *tag, "")
				if len(list) == 0 {
					return c.Fail("no readable crash report in: " + strings.Join(pos, " "))
				}
				c.Detail = fmt.Sprintf("%d reports", len(list))
				c.Emit(map[string]any{"ok": true, "reports": list}, text)
				return ExitOK
			}
		},
	})
}

// crashList lists crash.log and the files of crashes/ on the console.
func (s *Session) crashList() ([]LsEntry, error) {
	var out []LsEntry
	root, err := s.Ls("", s.Soon())
	if err != nil {
		return nil, err
	}
	for _, e := range root {
		if strings.EqualFold(e.Path, "crash.log") {
			out = append(out, e)
		}
	}
	sub, err := s.Ls("crashes", s.Soon())
	var je *JobError
	if err != nil && !errors.As(err, &je) {
		return nil, err
	}
	if err == nil {
		for _, e := range sub {
			out = append(out, e)
			if e.Dir && crashIDName.MatchString(strings.TrimPrefix(e.Path, "crashes/")) { // a crash folder: its files too (report.txt)
				if in, err := s.Ls(e.Path, s.Soon()); err == nil {
					out = append(out, in...)
				}
			}
		}
	}
	return out, nil
}

// crashSeq is the sequence number of a crash id C<seq>-<hex> (the digits, so C10000 sorts after C9999).
func crashSeq(id string) uint64 {
	n, _ := strconv.ParseUint(strings.TrimPrefix(strings.SplitN(id, "-", 2)[0], "C"), 10, 64)
	return n
}

// crashIDs is the crash ids among the listed entries (the folder names), oldest first by sequence number.
func crashIDs(files []LsEntry) []string {
	var ids []string
	for _, e := range files {
		if n := strings.TrimPrefix(e.Path, "crashes/"); e.Dir && n != e.Path && crashIDName.MatchString(n) {
			ids = append(ids, n)
		}
	}
	sort.SliceStable(ids, func(i, j int) bool { return crashSeq(ids[i]) < crashSeq(ids[j]) })
	return ids
}

// isDumpFile is a full RAM dump (.h7d) or the writer's in-progress copy (.tmp): not a report.
func isDumpFile(path string) bool {
	p := strings.ToLower(path)
	return strings.HasSuffix(p, ".h7d") || strings.HasSuffix(p, ".tmp")
}

// pullable says whether crash pull fetches e: never a directory or the in-progress dump.tmp, a .h7d only with --dumps.
// The S13 bundle files (input.bin, snap.bin 3.4 MB each) only with --bundles (bundle pull takes them) or --dumps.
func pullable(e LsEntry, dumps, bundles bool) bool {
	if e.Dir {
		return false
	}
	p := strings.ToLower(e.Path)
	if strings.HasSuffix(p, ".tmp") {
		return false
	}
	if strings.HasSuffix(p, "/snap.bin") || strings.HasSuffix(p, "/input.bin") {
		return dumps || bundles
	}
	return dumps || !strings.HasSuffix(p, ".h7d")
}

// decodeFiles decodes every report of the files; tag overrides the report's own tag.
func decodeFiles(files []string, tag, _ string) (string, []DecodedCrash) {
	var b strings.Builder
	var list []DecodedCrash
	cache := map[string]*SymTab{}
	for _, f := range files {
		if isDumpFile(f) {
			continue
		}
		data, err := os.ReadFile(f)
		if err != nil {
			fmt.Fprintf(&b, "%s: %v\n", f, err)
			continue
		}
		reps := readCrashReports(data)
		if len(reps) == 0 && len(data) > 0 {
			fmt.Fprintf(&b, "%s: no valid report (a bad crc, or not a crash file)\n", f)
		}
		for _, r := range reps {
			t := tag
			if t == "" {
				t = reportTag(string(r.Body))
			}
			var st *SymTab
			var serr error
			if t != "" {
				var ok bool
				if st, ok = cache[t]; !ok {
					st, serr = loadSymTab(t)
					if serr != nil {
						st = nil
					}
					cache[t] = st
				}
			}
			d := decodeCrash(r.Body, st)
			if d.Tag == "" {
				d.Tag = t
			}
			fmt.Fprintf(&b, "== %s", f)
			if r.Kind != "report" {
				fmt.Fprintf(&b, " slot %d seq %d", r.Slot, r.Seq)
			}
			b.WriteString("\n")
			fmt.Fprintf(&b, "title: %s\nbuild: %s", d.Title, d.Tag)
			switch {
			case st != nil:
				fmt.Fprintf(&b, " (symbols: %s)\n", strings.Join(st.Sources, ", "))
			case t == "":
				b.WriteString(" (the report names no build: pass --tag; addresses are raw)\n")
			default:
				fmt.Fprintf(&b, " (no builds/%s.nm or .map here: addresses are raw)\n", t)
			}
			if d.ID != "" {
				fmt.Fprintf(&b, "ID: %s   cause: %s", d.ID, d.Cause)
				if d.Drill != "" {
					fmt.Fprintf(&b, "   drill: %s", d.Drill)
				}
				b.WriteString("\n")
			}
			if d.Site != "" {
				fmt.Fprintf(&b, "SITE: %s   (%s)\n", d.Site, d.Why)
			} else {
				fmt.Fprintf(&b, "SITE: unknown (%s)\n", d.Why)
			}
			for _, l := range d.Lines {
				b.WriteString(l + "\n")
			}
			b.WriteString("\n")
			list = append(list, d)
		}
	}
	return b.String(), list
}
