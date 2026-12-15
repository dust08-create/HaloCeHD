package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// Command-layer tests: the real commands (realMain: flags, seat, symbols, exit codes, output) run
// the real client over loopback against the fake console. Nothing the tests check is stubbed.

type cmdEnv struct {
	t      *testing.T
	f      *fakeXL
	agent  string
	builds string
	limit  string // the --timeout of every run
}

func newCmdEnv(t *testing.T) *cmdEnv {
	f := newFakeXL(t)
	e := cmdEnvAt(t, f.addr())
	e.f = f
	return e
}

// cmdEnvAt is a command env with fresh folders, a held seat and a link to the fake console at addr.
func cmdEnvAt(t *testing.T, addr *net.UDPAddr) *cmdEnv {
	e := &cmdEnv{t: t, agent: t.TempDir(), builds: t.TempDir(), limit: "4s"}
	t.Setenv("XBX_AGENT", e.agent)
	t.Setenv("XBX_BUILDS", e.builds)
	t.Setenv("XBX_TICKET", "")
	e.seat(true)
	linkOverride = func(port int) (net.PacketConn, linkPlan, *net.UDPAddr, *net.UDPAddr, error) {
		conn, err := net.ListenPacket("udp4", "127.0.0.1:0")
		return conn, linkPlan{CIP: loop.To4(), Conf: Config{ConsoleIP: "127.0.0.1"}}, addr, addr, err
	}
	t.Cleanup(func() { linkOverride = nil })
	return e
}

// store puts small files on the fake console's disk; holds fails unless every name is there (want) or none is (!want).
func (e *cmdEnv) store(names ...string) {
	for _, n := range names {
		e.f.files[n] = []byte("x")
	}
}

func (e *cmdEnv) holds(want bool, names ...string) {
	e.t.Helper()
	for _, n := range names {
		if _, ok := e.f.files[n]; ok != want {
			e.t.Errorf("%s on the console: %v, want %v", n, ok, want)
		}
	}
}

func (e *cmdEnv) seat(held bool) {
	p := filepath.Join(e.agent, seatFile)
	if !held {
		os.Remove(p)
		return
	}
	now := time.Now().Unix()
	b, _ := json.Marshal(Lock{Holder: "test", Ticket: "630", Taken: now, Expires: now + 3600})
	if err := os.WriteFile(p, b, 0o644); err != nil {
		e.t.Fatal(err)
	}
}

// run: xbx --ticket 630 --timeout LIMIT ARGS
func (e *cmdEnv) run(args ...string) (code int, out, errs string) {
	var o, er bytes.Buffer
	code = realMain(append([]string{"--ticket", "630", "--timeout", e.limit}, args...), &o, &er)
	return code, o.String(), er.String()
}

// expect runs the command and fails the test unless it exits with code and prints every one of texts (separated by |) on
// stdout (prints) or stderr (warns). It returns what that stream got.
func (e *cmdEnv) expect(code int, texts string, stderr bool, args []string) string {
	e.t.Helper()
	got, out, errs := e.run(args...)
	s := out
	if stderr {
		s = errs
	}
	for _, x := range strings.Split(texts, "|") {
		if got != code || !strings.Contains(s, x) {
			e.t.Fatalf("xbx %q: exit %d, want %d with %q (on stderr: %v)\nstdout: %s\nstderr: %s", args, got, code, x, stderr, out, errs)
		}
	}
	return s
}

func (e *cmdEnv) prints(code int, texts string, args ...string) string {
	e.t.Helper()
	return e.expect(code, texts, false, args)
}

func (e *cmdEnv) warns(code int, texts string, args ...string) string {
	e.t.Helper()
	return e.expect(code, texts, true, args)
}

// locFile is a local file of a fresh folder.
func locFile(t *testing.T, name string, data []byte) string {
	p := filepath.Join(t.TempDir(), name)
	if err := os.WriteFile(p, data, 0o644); err != nil {
		t.Fatal(err)
	}
	return p
}

func (e *cmdEnv) nm(tag string, syms map[string]uint32) {
	var b strings.Builder
	for n, a := range syms {
		fmt.Fprintf(&b, "%08x d %s\n", a, n)
	}
	if err := os.WriteFile(filepath.Join(e.builds, tag+".nm"), []byte(b.String()), 0o644); err != nil {
		e.t.Fatal(err)
	}
}

func TestCmdToggleVerify(t *testing.T) {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"cm_req": fakeBase + 0x100, "cm_on": fakeBase + 0x104})
	// the game applies the request at the next Present: cm_on follows 120 ms later
	e.f.onPoke = func(a uint32, d []byte) {
		if a == fakeBase+0x100 {
			go func() {
				time.Sleep(120 * time.Millisecond)
				e.f.mu.Lock()
				e.f.mem[0x104] = d[0]
				e.f.mu.Unlock()
			}()
		}
	}
	e.prints(0, "off", "toggle", "camo", "show")
	e.prints(0, "verified", "toggle", "camo", "on")
	e.prints(0, "already on", "toggle", "camo", "on")
	if n := e.f.pokes.Load(); n != 1 {
		t.Fatalf("on again must write nothing: %d pokes", n)
	}
	// a console that never applies the request: the verify fails (exit 1)
	e.f.onPoke = nil
	e.f.mem[0x104] = 0
	e.warns(1, "still reads", "toggle", "camo", "on")
}

func TestCmdWaitExitCodes(t *testing.T) {
	e := newCmdEnv(t)
	e.prints(0, "all conditions held", "wait", "frame>=300", "map==b30")
	e.warns(1, "timed out", "--timeout", "1200ms", "wait", "frame>=999") // the console answers
	e.warns(2, "", "wait", "frame~~3")
	// silent console: only the hello is answered
	e.f.dropReq = func(n int64) bool { return n > 1 }
	e.warns(3, "", "--timeout", "1200ms", "wait", "frame>=300")
}

func TestCmdPokeRouting(t *testing.T) {
	e := newCmdEnv(t)
	// --code goes out as a cpoke (op 5) and shows the read-back
	e.prints(0, "read-back c3", "poke", "--code", "0x10010=hex:c3")
	// a plain poke into the read-only range is refused by the console (exit 1) and says use --code
	e.prints(1, "use --code", "poke", "0x10810=u8:1")
	e.prints(0, "", "poke", "0x10020=u32:0x01020304")
	if m := e.f.mem; m[0x10] != 0xC3 || m[0x20] != 4 || m[0x23] != 1 {
		t.Fatalf("poked memory: %x", m[0x10:0x24])
	}
	e.warns(2, "", "poke", "0x10020=u8:300") // refused before anything is sent
	// a poke cut off in the middle prints what was answered before the cut
	args := []string{"--timeout", "600ms", "poke"}
	for i := 0; i < 100; i++ {
		args = append(args, fmt.Sprintf("%#x=u8:%d", 0x10100+i, i+1))
	}
	var seen atomic.Int64
	e.f.dropReq = func(int64) bool { return seen.Add(1) > 2 } // the hello and the first datagram only
	e.warns(3, "stopped part way|0x00010100", args...)
}

func TestCmdMissingNmRefused(t *testing.T) {
	e := newCmdEnv(t)
	e.warns(2, "no symbols", "peek", "cm_on")
	if e.f.rx.Load() > 1 {
		t.Fatalf("nothing but the hello may be sent, console saw %d datagrams", e.f.rx.Load())
	}
	e.prints(0, "0x00010000", "peek", "0x10000:4")
}

func TestEveryConsoleCommandNeedsTheSeat(t *testing.T) {
	e := newCmdEnv(t)
	e.seat(false)
	loc := locFile(t, "f.bin", []byte("x"))
	for _, args := range [][]string{
		{"status"}, {"peek", "0x10000"}, {"poke", "0x10000=u8:1"}, {"wait", "frame>=1"}, {"toggle", "camo", "show"}, {"reboot"},
		{"ls"}, {"rm", "a.bin"}, {"df"}, {"hash", "a.bin"}, {"put", loc, "a.bin"}, {"put", "--dry-run", loc, "a.bin"}, {"get", "a.bin", loc + ".o"},
		{"ram", "0x10000", "16"}, {"launch"}, {"link", "hello"},
	} {
		e.warns(2, "seat", args...)
	}
	if e.f.rx.Load() != 0 {
		t.Fatalf("a refused command sent %d datagrams", e.f.rx.Load())
	}
}

func TestCmdFileCommandsEndToEnd(t *testing.T) {
	e := newCmdEnv(t)
	data := randBytes(21, 120_000)
	loc := locFile(t, "up.bin", data)
	dir := filepath.Dir(loc)
	lossy(e.f, 25, 25)
	const up = "h720dev/xbx/xlt/up.bin"
	e.prints(0, "MB/s", "put", loc, up)
	if !bytes.Equal(e.f.files[up], data) {
		t.Fatal("uploaded file differs")
	}
	e.prints(0, "nothing to send", "put", "--resume", loc, up)
	e.prints(0, "h720dev/xbx/xlt/dir/up.bin|nothing sent", "put", "--dry-run", dir, "h720dev/xbx/xlt/dir")
	e.prints(0, up, "ls", "-R", "h720dev/xbx/xlt")
	e.prints(0, "same as", "hash", "--against", loc, up)
	os.WriteFile(loc, []byte("different"), 0o644)
	e.prints(1, "DIFFERS", "hash", "--against", loc, up)
	e.prints(0, "", "get", up, filepath.Join(dir, "back.bin"))
	e.prints(0, "", "get", "h720dev/xbx/xlt", filepath.Join(dir, "tree"))
	for _, p := range []string{"back.bin", "tree/up.bin"} {
		if got, _ := os.ReadFile(filepath.Join(dir, p)); !bytes.Equal(got, data) {
			t.Fatalf("downloaded %s differs", p)
		}
	}
	e.prints(0, "1024.0 MiB", "df")
	e.prints(0, "", "rm", "-r", "h720dev/xbx/xlt")
	if len(e.f.files) != 0 {
		t.Fatalf("rm -r: files=%d", len(e.f.files))
	}
	e.f.files["dev.xbe"] = []byte("x")
	e.prints(1, "protected", "rm", "dev.xbe")
	e.warns(2, "", "put", loc, "../x")
}

func TestCmdRamAndHelp(t *testing.T) {
	e := newCmdEnv(t)
	for i := range e.f.mem {
		e.f.mem[i] = byte(i)
	}
	out := filepath.Join(t.TempDir(), "r.bin")
	e.prints(0, "MB/s", "ram", "--out", out, "0x10000", "0x400")
	if got, _ := os.ReadFile(out); !bytes.Equal(got, e.f.mem[:0x400]) {
		t.Fatal("capture differs")
	}
	e.warns(2, "", "ram", "0x10000", "0")
	// every new command has help with usage, example and exit codes
	for _, c := range []string{"ls", "rm", "df", "hash", "put", "get", "ram", "launch"} {
		e.prints(0, "Usage:|Example|Exit codes", "help", c)
	}
}

// ---- deploy

func (e *cmdEnv) image(tag string, seed int64, flavour string, dev bool) []byte {
	img := append([]byte("TAG:"+tag+"\n"), randBytes(seed, 1_300_000)...)
	os.WriteFile(filepath.Join(e.builds, tag+".xbe"), img, 0o644)
	meta, _ := json.Marshal(map[string]any{"tag": tag, "dirty": false, "flags": map[string]any{"dev": dev, "flavour": flavour}})
	os.WriteFile(filepath.Join(e.builds, tag+".json"), meta, 0o644)
	os.WriteFile(filepath.Join(e.builds, tag+".nm"), []byte("00417000 T main_"+tag+"\n"), 0o644)
	return img
}

// a console that reboots: silent for 300 ms, then the build whose tag the booted file carries
// (dev.xbe for a reboot, the named file for a launch), the guard's record naming the attempt
// pending at its first Present. asTag overrides the tag (a fallback boot); after is run once the
// new boot is up (an unplanned second reboot, for instance).
func (e *cmdEnv) rebooting(asTag string, after func(f *fakeXL)) {
	e.f.onBoot = func(f *fakeXL, file string) {
		if file == "" {
			file = "dev.xbe"
		}
		f.down.Store(true)
		time.Sleep(80 * time.Millisecond)
		f.mu.Lock()
		f.boot++
		f.sess = map[uint32]*fakeSess{}
		tag := "?"
		if d := f.files[file]; bytes.HasPrefix(d, []byte("TAG:")) {
			tag = strings.SplitN(string(d[4:]), "\n", 2)[0]
		}
		if asTag != "" {
			tag = asTag
		}
		f.tag = tag
		f.mu.Unlock()
		f.down.Store(false)
		if after != nil {
			after(f)
		}
	}
}

func TestCmdPutRefusesBootFiles(t *testing.T) {
	e := newCmdEnv(t)
	loc := locFile(t, "x.bin", []byte("x"))
	for _, n := range []string{"dev.xbe", "good.xbe", "test.xbe", "DEV.XBE"} {
		e.warns(2, "boot file", "put", loc, n)
	}
	if e.f.putBlks.Load() != 0 {
		t.Fatal("nothing may be sent")
	}
	e.warns(0, "", "put", "--boot-file", loc, "test.xbe")
}

func TestCmdLaunch(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("tfake2", nil)
	e.prints(0, "tfake2", "launch")
	if n := e.f.reboots.Load(); n != 1 {
		t.Fatalf("launch: %d reboots", n)
	}
	e.rebooting("tfake3", nil)
	e.warns(1, "tfake3", "launch", "--tag", "wanted") // another build came up
	e.warns(2, "unavailable", "launch", "--file", "test.xbe")
}

// The commands whose console side went away in #733 refuse with "unavailable ... deploy by FTP",
// send nothing and need no seat; the help names them as unavailable.
func TestRemovedCommandsAreUnavailable(t *testing.T) {
	e := newCmdEnv(t)
	e.seat(false)
	for name := range removedCmds {
		args := strings.Fields(name)
		e.warns(2, "unavailable|deploy by FTP", args...)
		if _, ok := registry[name]; !ok {
			t.Errorf("%s: not registered", name)
		}
		e.prints(0, "UNAVAILABLE", append([]string{"help"}, args...)...)
	}
	if e.f.rx.Load() != 0 {
		t.Fatalf("a removed command sent %d datagrams", e.f.rx.Load())
	}
}

// A seat is renewed by every command and a lapsed one is not revived.
func TestSeatRenewedByCommands(t *testing.T) {
	e := newCmdEnv(t)
	p := filepath.Join(e.agent, seatFile)
	now := time.Now().Unix()
	b, _ := json.Marshal(Lock{Holder: "test", Ticket: "630", Taken: now, Expires: now + 30})
	os.WriteFile(p, b, 0o644)
	e.prints(0, "", "status")
	raw, _ := os.ReadFile(p)
	var l Lock
	json.Unmarshal(raw, &l)
	if l.Expires < now+600 {
		t.Fatalf("the seat was not renewed: expires in %d s", l.Expires-now)
	}
	b, _ = json.Marshal(Lock{Holder: "test", Ticket: "630", Taken: now - 100, Expires: now - 5})
	os.WriteFile(p, b, 0o644)
	e.warns(2, "", "status")
}

// ram_piece fits in one peek piece, so a capture datagram is a single entry.
func TestRamPieceFitsPeekPiece(t *testing.T) {
	tm, err := loadTimings()
	if err != nil {
		t.Fatal(err)
	}
	rp, _ := tm.Int("ram_piece")
	xp, _ := tm.Int("xl_max_piece")
	if rp > xp || 8+4+rp > xlMaxP {
		t.Fatalf("ram_piece %d, xl_max_piece %d", rp, xp)
	}
}

// A reboot or launch is refused while a put holds the one job slot.
func TestCmdRebootLaunchRefusedWhileJobHeld(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("", nil)
	slotProbeWait = 300 * time.Millisecond
	defer func() { slotProbeWait = 2 * time.Second }()
	e.f.files["test.xbe"] = []byte("TAG:x\n")
	e.warns(1, "", "--timeout", "1s", "put", "--fault", "abort=40", locFile(t, "big.bin", randBytes(5, 300_000)), "h720dev/xbx/big.bin")
	for _, args := range [][]string{{"reboot"}, {"launch"}, {"launch", "--no-wait"}} {
		e.warns(1, "job slot", args...)
	}
	if n := e.f.reboots.Load(); n != 0 {
		t.Fatalf("%d reboots with a put held", n)
	}
}

// #689: a folder named without -r fails 0xc00000ba on the console; the answer says how to delete it.
func TestCmdRmFolderWithoutRHintsAtR(t *testing.T) {
	e := newCmdEnv(t)
	e.f.files["xlt/a.bin"] = []byte("a")
	e.prints(ExitFailed, "use -r for a folder|0xc00000ba", "rm", "xlt")
	if len(e.f.files) != 1 {
		t.Fatal("nothing may be deleted")
	}
	if out := e.prints(ExitFailed, "", "rm", "nothere.bin"); strings.Contains(out, "use -r") {
		t.Fatalf("a missing file gets no folder hint: %q", out)
	}
	e.prints(0, "", "rm", "-r", "xlt")
	if len(e.f.files) != 0 {
		t.Fatal("rm -r left the file")
	}
}

// rlCell is the address of the n-th relaunch request cell of the fake console.
func rlCell(n uint32) uint32 { return fakeBase + 0x200 + n*0x40 }

// relaunchEnv is a console that runs tag tfake and takes a relaunch: a poke of rl_req reboots it. The addresses poked so far
// are in the list; relaunchLocalDirs is one empty folder.
func relaunchEnv(t *testing.T) (*cmdEnv, *[]uint32) {
	e, order := newCmdEnv(t), new([]uint32)
	e.nm("tfake", rlSyms(nil))
	e.rebooting("tfake", nil)
	e.f.onPoke = func(a uint32, d []byte) {
		*order = append(*order, a)
		if a == rlCell(3) && d[0] == 1 {
			go e.f.onBoot(e.f, "")
		}
	}
	relaunchLocalDirs = []string{t.TempDir()}
	t.Cleanup(func() { relaunchLocalDirs = []string{"builds"} })
	return e, order
}

// #764 relaunch: the request cells are poked (name, mask, drill, then rl_req last); back means a new
// boot id AND advancing presents; the LaunchData-carry flags are refused (not-supported); a console refusal
// (rl_st=2) ends the wait with its reason.
func TestCmdRelaunch(t *testing.T) {
	e, order := relaunchEnv(t)
	e.nm("t764dev2", rlSyms(map[string]uint32{"xl_tick": 0x1000}))
	for _, fl := range [][]string{{"--drill", "7"}, {"--snap"}, {"--snap-gpu"}} {
		e.warns(2, "not-supported|carry", append([]string{"relaunch", "t764dev2.xbe"}, fl...)...)
	}
	if len(*order) != 0 {
		t.Fatalf("a refused flag sends nothing: %x", *order)
	}
	e.f.files["h720dev/xbx/t764dev2.xbe"] = []byte("xbe")
	e.prints(0, "relaunched|frames advancing", "relaunch", "h720dev/xbx/t764dev2.xbe")
	if o := *order; len(o) != 4 || o[3] != rlCell(3) {
		t.Fatalf("rl_req must be poked last: %x", o)
	}
	e.f.mu.Lock()
	cells := e.f.mem[rlCell(0)-fakeBase:]
	name := string(bytes.TrimRight(cells[:48], "\x00"))
	mask, drill := cells[0x40], cells[0x80]
	e.f.mu.Unlock()
	if name != "h720dev\\xbx\\t764dev2.xbe" || mask != 0 || drill != 0 {
		t.Fatalf("cells: %q mask %#x drill %d", name, mask, drill)
	}
	e.warns(1, "rl_name holds", "relaunch", strings.Repeat("x", 60))
	// a hello without advancing presents is not "back"
	e.rebooting("tfake", func(f *fakeXL) { f.freeze.Store(true) })
	framesLimit = 1 * time.Second
	defer func() { framesLimit = 0 }()
	if code, out, _ := e.run("relaunch"); code == 0 || strings.Contains(out, "relaunched") {
		t.Fatalf("a boot whose presents do not advance must fail: %d %q", code, out)
	}
	e.f.freeze.Store(false)
	// refused by the console: rl_st=2, rl_err=3, no new boot
	e.f.onPoke = func(a uint32, d []byte) {
		if a == rlCell(3) {
			e.f.mem[rlCell(4)-fakeBase] = 2 // (the fake holds its lock in onPoke)
			e.f.mem[rlCell(4)-fakeBase+4] = 3
		}
	}
	e.warns(1, "rl_err=3", "relaunch")
}

// #767: a relaunch is refused before anything is poked when the xbe is not on the console, or when its size or crc32 differs from a
// local build of the same name; a name starting with a backslash is not checked; the no-reply text names the dashboard.
func TestCmdRelaunchChecksTarget(t *testing.T) {
	e, pokes := relaunchEnv(t)
	for _, t := range []string{"nothere", "x", "y", "z"} {
		e.nm(t, rlSyms(map[string]uint32{"xl_tick": 0x1000}))
	}
	local := func(body string) {
		if err := os.WriteFile(filepath.Join(relaunchLocalDirs[0], "x.xbe"), []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	e.warns(1, "not on the console", "relaunch", "h720dev/xbx/nothere.xbe")
	e.f.files["h720dev/xbx/x.xbe"] = []byte("console copy")
	local("other local build")
	e.warns(1, "differs from the local build", "relaunch", "h720dev\\xbx\\x.xbe")
	if len(*pokes) != 0 {
		t.Fatalf("a missing or differing file must be refused, nothing sent: pokes %x", *pokes)
	}
	local("console copy")
	e.prints(0, "relaunched", "relaunch", "h720dev/xbx/x.xbe")
	e.f.files["h720dev/xbx/y.xbe"] = []byte("no local build")
	e.warns(0, "", "relaunch", "h720dev/xbx/y.xbe") // no local build of the name: no comparison
	before := len(*pokes)
	e.warns(0, "", "relaunch", "\\Device\\Harddisk0\\Partition1\\elsewhere\\z.xbe") // an absolute device path is not checked on the PC
	if len(*pokes) == before {
		t.Fatal("the relaunch of a device path was never sent")
	}
	if !strings.Contains(noHelloHint, "dashboard") || !strings.Contains(noHelloHint, "locked") {
		t.Fatal("the no-hello text must say the console may be at the dashboard")
	}
}
