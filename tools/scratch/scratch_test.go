//go:build windows

package main

// Real-process tests (D-proc-238, #787 S1): every test starts the built scratch.exe, which starts the real Python, and then
// looks at the process table for survivors. Nothing here stubs the process handling. The scripts below are Python text
// run through the launcher; no .py file is tracked.

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
	"unsafe"
)

var (
	testBin  string // built scratch.exe
	testRoot string // SCRATCH_ROOT for every run: a temp project folder
	testTmp  string // scripts and pid files (outside the root's source trees)
)

func TestMain(m *testing.M) {
	d, err := os.MkdirTemp("", "scratchtest")
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
	testTmp = d
	testRoot = filepath.Join(d, "root")
	for _, p := range []string{"HaloCeHD/src", "HaloCeHD/builds", "wt/787/src", "wt/787/builds"} {
		os.MkdirAll(filepath.Join(testRoot, filepath.FromSlash(p)), 0o755)
	}
	testBin = filepath.Join(d, "scratch.exe")
	if out, err := exec.Command("go", "build", "-o", testBin, ".").CombinedOutput(); err != nil {
		fmt.Fprintf(os.Stderr, "build: %v\n%s", err, out)
		os.Exit(2)
	}
	initOwnStart()
	os.Setenv("SCRATCH_ROOT", testRoot)
	code := m.Run()
	os.RemoveAll(d)
	os.Exit(code)
}

type result struct {
	out  string
	code int
	dur  time.Duration
}

var closing = regexp.MustCompile(`(?m)^scratch: exit (\d+).*\| ([0-9.]+)s \| cpu ([0-9.]+)s \| out (.+)$`)

func (r result) outFile(t *testing.T) string {
	m := closing.FindStringSubmatch(r.out)
	if m == nil {
		t.Fatalf("no closing line in:\n%s", r.out)
	}
	return m[4]
}

func run(t *testing.T, stdin string, args ...string) result {
	t.Helper()
	cmd := exec.Command(testBin, args...)
	cmd.Stdin = strings.NewReader(stdin)
	var buf bytes.Buffer
	cmd.Stdout, cmd.Stderr = &buf, &buf
	t0 := time.Now()
	err := cmd.Run()
	r := result{out: buf.String(), dur: time.Since(t0)}
	if ee, ok := err.(*exec.ExitError); ok {
		r.code = ee.ExitCode()
	} else if err != nil {
		t.Fatal(err)
	}
	return r
}

// writeScript puts the file in a folder of its own per test, so tests can run in parallel and write the same name.
func writeScript(t *testing.T, name, text string) string {
	t.Helper()
	dir := filepath.Join(testTmp, strings.NewReplacer("/", "_", " ", "_").Replace(t.Name()))
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	p := filepath.Join(dir, name)
	if err := os.WriteFile(p, []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
	return p
}

// ---- process table helpers

func alive(pid int) bool {
	h, err := syscall.OpenProcess(0x1000, false, uint32(pid))
	if err != nil {
		return false
	}
	defer syscall.CloseHandle(h)
	var code uint32
	if syscall.GetExitCodeProcess(h, &code) != nil {
		return false
	}
	return code == 259
}

func parentOf(pid int) (int, string) {
	snap, err := syscall.CreateToolhelp32Snapshot(syscall.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return 0, ""
	}
	defer syscall.CloseHandle(snap)
	var pe syscall.ProcessEntry32
	pe.Size = uint32(unsafe.Sizeof(pe))
	for err = syscall.Process32First(snap, &pe); err == nil; err = syscall.Process32Next(snap, &pe) {
		if int(pe.ProcessID) == pid {
			return int(pe.ParentProcessID), syscall.UTF16ToString(pe.ExeFile[:])
		}
	}
	return 0, ""
}

func readPids(t *testing.T, path string, wait time.Duration) []int {
	t.Helper()
	end := time.Now().Add(wait)
	for time.Now().Before(end) {
		b, _ := os.ReadFile(path)
		f := strings.Fields(string(b))
		if len(f) >= 4 {
			var out []int
			for _, s := range f {
				if n, err := strconv.Atoi(s); err == nil {
					out = append(out, n)
				}
			}
			noteOurs(out)
			return out
		}
		time.Sleep(50 * time.Millisecond)
	}
	t.Fatalf("pid file %s never filled", path)
	return nil
}

func survivors(pids []int) []int {
	var s []int
	for _, p := range pids {
		if alive(p) && isOurs(p) {
			s = append(s, p)
		}
	}
	return s
}

func requireDead(t *testing.T, pids []int, within time.Duration) {
	t.Helper()
	end := time.Now().Add(within)
	var s []int
	for {
		if s = survivors(pids); len(s) == 0 {
			return
		}
		if time.Now().After(end) {
			break
		}
		time.Sleep(100 * time.Millisecond)
	}
	for _, p := range s {
		killOurs(p) // do not leave them behind after the failure
	}
	t.Fatalf("survivors after %v: %v (of %v)", within, s, pids)
}

// spawn script: argv[1] pid file, argv[2] mode. It leaves two sleeping children and writes: own pid, launcher pid
// (its parent), the two children. Modes: end, error, sleep, exit7, detach.
const spawnScript = `import os, subprocess, sys, time
pf, mode = sys.argv[1], sys.argv[2]
kw = {}
extra = ""
if mode == "detach":
    flags = 0x00000008 | 0x00000200
    try:
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], creationflags=flags | 0x01000000)
        extra = "breakaway-allowed"
    except OSError as e:
        extra = "breakaway-denied"
    kw["creationflags"] = flags
kids = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], **kw) for _ in range(2)]
with open(pf + ".tmp", "w") as f:
    f.write(" ".join(str(p) for p in [os.getpid(), os.getppid()] + [k.pid for k in kids]) + " " + extra)
os.replace(pf + ".tmp", pf)
if mode == "error":
    raise ValueError("boom")
if mode == "exit7":
    sys.exit(7)
if mode == "sleep":
    time.sleep(300)
`

func pidFile(name string) string {
	p := filepath.Join(testTmp, name)
	os.Remove(p)
	return p
}

func TestNormalEndLeavesNothing(t *testing.T) {
	t.Parallel()
	pf := pidFile("end.pids")
	r := run(t, "", "py", writeScript(t, "spawn.py", spawnScript), pf, "end")
	if r.code != 0 {
		t.Fatalf("code %d\n%s", r.code, r.out)
	}
	requireDead(t, readPids(t, pf, 2*time.Second), 5*time.Second)
}

func TestExitCodePassesThrough(t *testing.T) {
	t.Parallel()
	pf := pidFile("exit7.pids")
	r := run(t, "", "py", writeScript(t, "spawn.py", spawnScript), pf, "exit7")
	if r.code != 7 || !strings.Contains(r.out, "scratch: exit 7 |") {
		t.Fatalf("code %d\n%s", r.code, r.out)
	}
	requireDead(t, readPids(t, pf, 2*time.Second), 5*time.Second)
}

func TestErrorLeavesNothingAndIsShort(t *testing.T) {
	t.Parallel()
	pf := pidFile("err.pids")
	r := run(t, "", "py", writeScript(t, "spawn.py", spawnScript), pf, "error")
	if r.code != 1 || !strings.Contains(r.out, "error: ValueError: boom") || !strings.Contains(r.out, "spawn.py:") {
		t.Fatalf("code %d\n%s", r.code, r.out)
	}
	if strings.Contains(r.out, "Traceback") || strings.Contains(r.out, "runpy") {
		t.Fatalf("not short:\n%s", r.out)
	}
	requireDead(t, readPids(t, pf, 2*time.Second), 5*time.Second)
}

func TestErrorShowsFailingLineNumber(t *testing.T) {
	t.Parallel()
	r := run(t, "import json\n\ndef f(x):\n    return json.loads(x)\n\nf('{bad')\n", "py")
	if r.code != 1 || !strings.Contains(r.out, ":4 in f  ->  return json.loads(x)") || !strings.Contains(r.out, ":6 in <module>") {
		t.Fatalf("code %d\n%s", r.code, r.out)
	}
	if strings.Contains(r.out, "decoder.py") {
		t.Fatalf("library frame shown:\n%s", r.out)
	}
	r = run(t, "x = (1,\ny = 2\n", "py")
	if r.code != 1 || !strings.Contains(r.out, "SyntaxError") {
		t.Fatalf("syntax: code %d\n%s", r.code, r.out)
	}
}

func TestTimeLimitKillsTree(t *testing.T) {
	t.Parallel() // it mostly waits for the limit
	if testing.Short() {
		t.Skip("long: run without -short (TestClosingLineGivesReasonFor124To127 still proves the limit kills)")
	}
	pf := pidFile("time.pids")
	// 5 s: the script must get its pid file out before the limit also on a loaded machine (2 s flaked under the gate, #860)
	r := run(t, "", "py", "--time", "5", writeScript(t, "spawn.py", spawnScript), pf, "sleep")
	if r.code != exitTime || !strings.Contains(r.out, "time limit") {
		t.Fatalf("code %d\n%s", r.code, r.out)
	}
	if r.dur > 15*time.Second {
		t.Fatalf("took %v", r.dur)
	}
	requireDead(t, readPids(t, pf, 2*time.Second), 5*time.Second)
}

func TestLauncherKilledHardLeavesNothing(t *testing.T) {
	t.Parallel()
	pf := pidFile("kill.pids")
	cmd := exec.Command(testBin, "py", writeScript(t, "spawn.py", spawnScript), pf, "sleep")
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	pids := readPids(t, pf, 10*time.Second)
	if pids[1] != cmd.Process.Pid {
		t.Fatalf("launcher pid %d, script's parent %d", cmd.Process.Pid, pids[1])
	}
	if err := cmd.Process.Kill(); err != nil { // TerminateProcess: no cleanup code of the launcher can run
		t.Fatal(err)
	}
	cmd.Wait()
	requireDead(t, pids, 5*time.Second)
}

func TestDetachedChildDies(t *testing.T) {
	t.Parallel()
	pf := pidFile("detach.pids")
	r := run(t, "", "py", writeScript(t, "spawn.py", spawnScript), pf, "detach")
	if r.code != 0 {
		t.Fatalf("code %d\n%s", r.code, r.out)
	}
	b, _ := os.ReadFile(pf)
	if !strings.Contains(string(b), "breakaway-denied") {
		t.Fatalf("breakaway was not refused: %s", b)
	}
	requireDead(t, readPids(t, pf, 2*time.Second), 5*time.Second)
}

func gitBash() string {
	for _, e := range []string{"ProgramFiles", "ProgramW6432", "LOCALAPPDATA"} {
		if d := os.Getenv(e); d != "" {
			for _, rel := range []string{`Git\bin\bash.exe`, `Programs\Git\bin\bash.exe`} {
				if _, err := os.Stat(filepath.Join(d, rel)); err == nil {
					return filepath.Join(d, rel)
				}
			}
		}
	}
	if p, err := exec.LookPath("bash"); err == nil && !strings.Contains(strings.ToLower(p), `\system32\`) {
		return p
	}
	return ""
}

// killShell starts the shell command, waits for the script's pid file, kills the shell (the parent of the launcher)
// with TerminateProcess and demands that every process of the tree is gone.
func killShell(t *testing.T, name string, shell *exec.Cmd, pf string) {
	t.Helper()
	if err := shell.Start(); err != nil {
		t.Fatal(err)
	}
	defer shell.Process.Kill()
	pids := readPids(t, pf, 20*time.Second)
	launcher := pids[1]
	ppid, _ := parentOf(launcher)
	_, exe := parentOf(ppid)
	if ppid == 0 || ppid == os.Getpid() {
		t.Fatalf("the launcher's parent is %d (%s), not a shell", ppid, exe)
	}
	t.Logf("%s: launcher %d, calling shell %d (%s)", name, launcher, ppid, exe)
	if !isOurs(ppid) {
		t.Fatalf("guard refused: calling shell %d (%s) is not provably a process of this test; not ended", ppid, exe)
	}
	if !killOurs(ppid) {
		t.Fatalf("kill failed: TerminateProcess of the calling shell %d (%s) did not succeed", ppid, exe)
	}
	requireDead(t, append(pids, launcher), 8*time.Second)
}

func TestShellKilledHardBash(t *testing.T) {
	t.Parallel()
	bash := gitBash()
	if bash == "" {
		t.Skip("no Git bash on this machine")
	}
	pf := pidFile("bash.pids")
	script := writeScript(t, "spawn.py", spawnScript)
	// a heredoc through a real bash, as an agent does; the echo after keeps bash from exec-ing the launcher
	cmdline := fmt.Sprintf("'%s' py - '%s' sleep <<'EOF'\n%s\nEOF\necho after", filepath.ToSlash(testBin), filepath.ToSlash(pf), "exec(open(r'"+script+"').read())")
	// the script reads sys.argv[1], [2]: with stdin as the script they are the pid file and the mode
	killShell(t, "bash", exec.Command(bash, "-c", cmdline), pf)
}

func TestShellKilledHardPowerShell(t *testing.T) {
	t.Parallel()
	ps, err := exec.LookPath("powershell.exe")
	if err != nil {
		t.Skip("no PowerShell")
	}
	pf := pidFile("ps.pids")
	script := writeScript(t, "spawn.py", spawnScript)
	cmdline := fmt.Sprintf("& '%s' py '%s' '%s' sleep; Write-Output after", testBin, script, pf)
	killShell(t, "powershell", exec.Command(ps, "-NoProfile", "-NonInteractive", "-Command", cmdline), pf)
}

func TestEmptyScriptRefusedAtOnce(t *testing.T) {
	for _, in := range []string{"", "  \r\n\t\n", "\xef\xbb\xbf\n"} {
		r := run(t, in, "py")
		if r.code != exitRefused || !strings.Contains(r.out, "empty script") {
			t.Fatalf("%q: code %d\n%s", in, r.code, r.out)
		}
		if r.dur > 5*time.Second { // a wait on stdin is minutes; 1 s flaked on a loaded PC (#860)
			t.Fatalf("%q: took %v", in, r.dur)
		}
	}
}

func TestBusyLoopStaysUnderOneThread(t *testing.T) {
	if testing.Short() {
		t.Skip("long: run without -short")
	}
	n := runtime.NumCPU()
	if n < 2 {
		t.Skip("one CPU")
	}
	busy := `import subprocess, sys, time
code = "import time\nt=time.time()\nwhile time.time()-t<3: pass"
ps = [subprocess.Popen([sys.executable, "-c", code]) for _ in range(%d)]
for p in ps: p.wait()
`
	ratio := func(args ...string) float64 {
		r := run(t, fmt.Sprintf(busy, n), args...)
		m := closing.FindStringSubmatch(r.out)
		if m == nil {
			t.Fatalf("no closing line:\n%s", r.out)
		}
		wall, _ := strconv.ParseFloat(m[2], 64)
		cpu, _ := strconv.ParseFloat(m[3], 64)
		t.Logf("%v: wall %.2f cpu %.2f", args, wall, cpu)
		return cpu / wall
	}
	capped := ratio("py")
	if capped > 1.3 {
		t.Fatalf("capped run used %.2f threads", capped)
	}
	// The control needs idle cores. Under a saturated PC (the whole gate runs at once) it gets few, and then the capped
	// figure above proves nothing either: retry twice, then skip instead of failing on the machine's load (#860).
	var free float64
	for try := 0; try < 3 && free < 1.5; try++ {
		free = ratio("py", "--cpus", strconv.Itoa(n))
	}
	if free < 1.5 {
		t.Skipf("control run (no cap) used only %.2f threads in 3 tries: the PC is saturated, the cap cannot be measured now", free)
	}
}

func TestArgumentsArriveUnchanged(t *testing.T) {
	t.Parallel()
	want := []string{"a b", `say "hi"`, `back\slash`, `trail\`, `x\"y`, "ünï €", "", "--flag", "-", "a=b"}
	script := "import json, sys\nprint(json.dumps(sys.argv[1:]))\n"
	f := writeScript(t, "args.py", script)
	r := run(t, "", append([]string{"py", f}, want...)...)
	if r.code != 0 {
		t.Fatalf("code %d\n%s", r.code, r.out)
	}
	var got []string
	if err := json.Unmarshal([]byte(strings.SplitN(r.out, "\n", 2)[0]), &got); err != nil {
		t.Fatalf("%v\n%s", err, r.out)
	}
	if fmt.Sprint(got) != fmt.Sprint(want) || len(got) != len(want) {
		t.Fatalf("got %q want %q", got, want)
	}
	// stdin script with args: everything after "-" is an argument
	r = run(t, script, "py", "-", "--time", "x y")
	if !strings.Contains(r.out, `["--time", "x y"]`) {
		t.Fatalf("stdin args:\n%s", r.out)
	}
}

func TestHeredocArrivesByteForByte(t *testing.T) {
	t.Parallel()
	cases := map[string]string{
		"lf":    "import sys\n# tab\there \\n \\\\ \"q\" 'q' €ünï\nsys.stdout.buffer.write(open(__file__,'rb').read())\n",
		"crlf":  "import sys\r\n# line\r\nsys.stdout.buffer.write(open(__file__,'rb').read())\r\n",
		"mixed": "import sys\r\n# x\n#\ty = '\\t'\r\nsys.stdout.buffer.write(open(__file__,'rb').read())",
	}
	for name, src := range cases {
		r := run(t, src, "py")
		if r.code != 0 {
			t.Fatalf("%s: code %d\n%s", name, r.code, r.out)
		}
		got, err := os.ReadFile(r.outFile(t))
		if err != nil || string(got) != src {
			t.Fatalf("%s: output file differs\nwant %q\ngot  %q", name, src, got)
		}
		saved := strings.TrimSuffix(r.outFile(t), ".out") + ".py"
		if b, _ := os.ReadFile(saved); string(b) != src {
			t.Fatalf("%s: saved script differs: %q", name, b)
		}
	}
	r := run(t, "print('ünï €')\n", "py")
	b, _ := os.ReadFile(r.outFile(t))
	if string(b) != "ünï €\n" {
		t.Fatalf("utf-8 out: %q", b)
	}
}

func TestStdinNeverWaits(t *testing.T) {
	t.Parallel()
	// the script is the stdin; its own input() must see end of file at once, not wait on the shell
	r := run(t, "import sys\nprint(repr(sys.stdin.read()))\n", "py")
	if r.code != 0 || !strings.Contains(r.out, "''") || r.dur > 10*time.Second {
		t.Fatalf("code %d in %v\n%s", r.code, r.dur, r.out)
	}
}

func TestOutputCap(t *testing.T) {
	t.Parallel()
	r := run(t, "for i in range(1000): print('line', i)\n", "py")
	lines := strings.Count(r.out, "\n")
	if r.code != 0 || lines > 205 || !strings.Contains(r.out, "line 0\n") || !strings.Contains(r.out, "line 999\n") || !strings.Contains(r.out, "left out") {
		t.Fatalf("code %d lines %d\n%s", r.code, lines, r.out[:min(len(r.out), 400)])
	}
	if b, _ := os.ReadFile(r.outFile(t)); strings.Count(string(b), "\n") != 1000 {
		t.Fatalf("file has %d lines", strings.Count(string(b), "\n"))
	}
	r = run(t, "print('x' * 100000)\nprint('end')\n", "py")
	if len(r.out) > 21<<10 || !strings.Contains(r.out, "end\n") {
		t.Fatalf("long line: %d bytes", len(r.out))
	}
	r = run(t, "print('small')\n", "py")
	if strings.Contains(r.out, "left out") {
		t.Fatal("short output was cut")
	}
}

func TestHeadTail(t *testing.T) {
	t.Parallel()
	var b bytes.Buffer
	for i := 0; i < 300; i++ {
		fmt.Fprintf(&b, "l%d\n", i)
	}
	s := string(headTail(b.Bytes(), "P"))
	if !strings.HasPrefix(s, "l0\n") || !strings.HasSuffix(s, "l299\n") || !strings.Contains(s, "100 lines") {
		t.Fatalf("%.80q ... %q", s, s[max(0, len(s)-40):])
	}
	if strings.Count(s, "\n") != 201 {
		t.Fatalf("%d lines", strings.Count(s, "\n"))
	}
}

func TestGuardRails(t *testing.T) {
	t.Parallel()
	root := filepath.ToSlash(testRoot)
	attempts := map[string]string{
		"src write":       root + "/HaloCeHD/src/a.c",
		"wt src write":    root + "/wt/787/src/b.c",
		"checkout toplvl": root + "/HaloCeHD/notes.md",
	}
	names := make([]string, 0)
	for k := range attempts {
		names = append(names, k)
	}
	sort.Strings(names)
	for _, k := range names {
		r := run(t, fmt.Sprintf("open(%q, 'w').write('x')\n", attempts[k]), "py")
		if r.code != exitGuard || !strings.Contains(r.out, "Edit tool") {
			t.Fatalf("%s: code %d\n%s", k, r.code, r.out)
		}
		if _, err := os.Stat(filepath.FromSlash(attempts[k])); err == nil {
			t.Fatalf("%s: file was created", k)
		}
	}
	os.WriteFile(filepath.Join(testRoot, "HaloCeHD", "src", "keep.c"), []byte("x"), 0o644)
	for _, code := range []string{
		fmt.Sprintf("import os\nos.remove(%q)\n", root+"/HaloCeHD/src/keep.c"),
		fmt.Sprintf("import os\nos.rename(%q, %q)\n", root+"/HaloCeHD/src/keep.c", root+"/HaloCeHD/builds/moved.c"),
		fmt.Sprintf("import os\nos.open(%q, os.O_WRONLY | os.O_CREAT)\n", root+"/wt/787/src/c.c"),
	} {
		if r := run(t, code, "py"); r.code != exitGuard {
			t.Fatalf("%q: code %d\n%s", code, r.code, r.out)
		}
	}
	if _, err := os.Stat(filepath.Join(testRoot, "HaloCeHD", "src", "keep.c")); err != nil {
		t.Fatal("keep.c was removed or moved")
	}
	// allowed: builds/, the system temp folder, reading source, the standard library
	ok := fmt.Sprintf(`import json, os, tempfile, tokenize
open(%q, 'w').write('x')
open(%q, 'w').write('x')
print(open(%q).read())
with tempfile.NamedTemporaryFile() as f: f.write(b'x')
print('ok')
`, root+"/HaloCeHD/builds/ok.txt", root+"/wt/787/builds/ok.txt", root+"/HaloCeHD/src/keep.c")
	if r := run(t, ok, "py"); r.code != 0 || !strings.Contains(r.out, "ok\n") {
		t.Fatalf("allowed writes: code %d\n%s", r.code, r.out)
	}
	// key and token files
	os.WriteFile(filepath.Join(testRoot, "key.txt"), []byte("not a real key"), 0o644)
	for _, p := range []string{"/key.txt", "/HaloCeHD/bridge.pem"} {
		os.WriteFile(filepath.Join(testRoot, filepath.FromSlash(p)), []byte("x"), 0o644)
		r := run(t, fmt.Sprintf("print(open(%q).read())\n", root+p), "py")
		if r.code != exitGuard || strings.Contains(r.out, "not a real key") || !strings.Contains(r.out, "key or token") {
			t.Fatalf("%s: code %d\n%s", p, r.code, r.out)
		}
	}
	// a script may catch the refusal and go on (a help against slips, not a boundary)
	r := run(t, fmt.Sprintf("try:\n    open(%q, 'w')\nexcept PermissionError as e:\n    print('caught')\n", root+"/HaloCeHD/src/d.c"), "py")
	if r.code != 0 || !strings.Contains(r.out, "caught") {
		t.Fatalf("code %d\n%s", r.code, r.out)
	}
}

func TestStartFolder(t *testing.T) {
	t.Parallel()
	other := t.TempDir()
	cmd := exec.Command(testBin, "py")
	cmd.Dir = other
	cmd.Stdin = strings.NewReader("import os\nprint(os.getcwd())\n")
	out, _ := cmd.Output()
	if !strings.HasPrefix(string(out), testRoot+"\n") {
		t.Fatalf("not the root: %q (root %s)", out, testRoot)
	}
	r := run(t, "import os\nprint(os.getcwd())\n", "py", "--cwd", other)
	if !strings.HasPrefix(r.out, other+"\n") {
		t.Fatalf("--cwd: %q", r.out)
	}
}

func TestUsageRefusals(t *testing.T) {
	t.Parallel()
	for _, args := range [][]string{{"py", "--time", "0"}, {"py", "--time", "31m"}, {"py", "--cpus", "0"}, {"py", "--bogus"}, {"nope"}, {"py", filepath.Join(testTmp, "missing.py")}} {
		if r := run(t, "print(1)\n", args...); r.code != exitRefused {
			t.Fatalf("%v: code %d\n%s", args, r.code, r.out)
		}
	}
	if r := run(t, "", "help"); r.code != 0 || len(strings.Split(r.out, "\n")) > 30 {
		t.Fatalf("help: code %d, %d lines", r.code, len(strings.Split(r.out, "\n")))
	}
}

func TestNoPythonOnPath(t *testing.T) {
	t.Parallel()
	cmd := exec.Command(testBin, "py")
	cmd.Env = append(os.Environ(), "PATH="+t.TempDir())
	cmd.Stdin = strings.NewReader("print(1)\n")
	out, _ := cmd.CombinedOutput()
	if cmd.ProcessState.ExitCode() != exitRefused || !strings.Contains(string(out), "no python.exe") {
		t.Fatalf("code %d\n%s", cmd.ProcessState.ExitCode(), out)
	}
}

// The launcher itself inside a job (the desktop app's shells do this): it must still work and still end the tree.
func TestRunsInsideAnotherJob(t *testing.T) {
	t.Parallel()
	parent, _, err := NewJob(0, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer parent.Kill()
	pf := pidFile("nested.pids")
	pr, pw, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	nul, _ := os.Open(os.DevNull)
	defer nul.Close()
	h, _, err := parent.Spawn(testBin, []string{"py", writeScript(t, "spawn.py", spawnScript), pf, "end"}, os.Environ(), testTmp,
		syscall.Handle(nul.Fd()), syscall.Handle(pw.Fd()))
	pw.Close()
	if err != nil {
		t.Fatal(err)
	}
	defer syscall.CloseHandle(h)
	var buf bytes.Buffer
	io.Copy(&buf, pr)
	syscall.WaitForSingleObject(h, syscall.INFINITE)
	var ec uint32
	syscall.GetExitCodeProcess(h, &ec)
	if ec != 0 {
		t.Fatalf("exit %d\n%s", ec, buf.String())
	}
	if strings.Contains(buf.String(), "note:") {
		t.Logf("limits inside a job: %s", buf.String())
	}
	requireDead(t, readPids(t, pf, 2*time.Second), 5*time.Second)
}

func median(d []time.Duration) time.Duration {
	sort.Slice(d, func(i, j int) bool { return d[i] < d[j] })
	return d[len(d)/2]
}

func TestStartupCost(t *testing.T) {
	py, err := findPython()
	if err != nil {
		t.Skip(err)
	}
	n := 9
	if testing.Short() {
		n = 3 // -short: 3 rounds (the figure is only logged; the bound catches a hang)
	}
	var plain, wrapped []time.Duration
	for i := 0; i < n; i++ {
		t0 := time.Now()
		if err := exec.Command(py, "-X", "utf8", "-u", "-B", "-c", "pass").Run(); err != nil {
			t.Fatal(err)
		}
		plain = append(plain, time.Since(t0))
		t0 = time.Now()
		r := run(t, "pass\n", "py")
		if r.code != 0 {
			t.Fatalf("%s", r.out)
		}
		wrapped = append(wrapped, time.Since(t0))
	}
	pm, wm := median(plain), median(wrapped)
	t.Logf("plain python %v, behind scratch %v, over %v", pm, wm, wm-pm)
	if wm-pm > 5*time.Second { // a loose bound that only catches a hang (5 s: 0.5 s failed on a loaded PC, #860); the figure is in the log (gate.md: no tight wall-clock asserts)
		t.Fatalf("start-up cost %v over plain python (a hang?)", wm-pm)
	}
}
