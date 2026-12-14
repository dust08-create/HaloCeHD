//go:build windows

package main

// Tests for the hard cases (#787 S1 review): a launcher or shell killed at a random moment, stdin that never ends,
// output far over the cap followed by an error. Real processes; survivors are counted by pid.

import (
	"fmt"
	"io"
	"math/rand"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
	"unsafe"
)

// descendants is every process whose parent chain leads to root (root itself is not in the list). A dead parent keeps
// its pid in the child's record, so this works after root has ended.
func descendants(root int) []int {
	snap, err := syscall.CreateToolhelp32Snapshot(syscall.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return nil
	}
	defer syscall.CloseHandle(snap)
	parent := map[int]int{}
	var pe syscall.ProcessEntry32
	pe.Size = uint32(unsafe.Sizeof(pe))
	for err = syscall.Process32First(snap, &pe); err == nil; err = syscall.Process32Next(snap, &pe) {
		parent[int(pe.ProcessID)] = int(pe.ParentProcessID)
	}
	var out []int
	for pid := range parent {
		for p, n := pid, 0; n < 32; n++ {
			pp, ok := parent[p]
			if !ok || pp == 0 {
				break
			}
			if pp == root {
				out = append(out, pid)
				break
			}
			p = pp
		}
	}
	noteDescendants(root, out)
	return out
}

// noteDescendants records what a snapshot of root's tree shows as ours. While root lives its chain to us must hold; once it
// is gone (its children keep its pid as their parent) it counts when no live process has root's id any more, because a
// live one with that id is not the process these children came from.
func noteDescendants(root int, pids []int) {
	if _, alive := ctimeOf(root); alive {
		noteOurs(pids)
		return
	}
	var tab procTab
	for _, p := range pids {
		if _, known := seenPids.Load(p); known {
			continue
		}
		if tab == nil {
			tab = snapTab()
		}
		if ct, ok := ctimeOf(p); ok && ct >= testStart && exeOK(tab, p) {
			seenPids.Store(p, ct)
		}
	}
}

// A pid is only ever ended by these tests when it is provably one of ours. Windows reuses pids quickly and the tests run
// in parallel, so a pid read from a file or a process snapshot can name an unrelated program by the time it is used (a
// reused pid once hit the owner's Task Manager, #860). A pid is ours when all of these hold:
//   - it started after this test binary and is one of the programs these tests start (extra guards), and
//   - either its parent chain leads to this test process with every parent no younger than its child (a reused parent id
//     is younger, so it breaks the chain), or this test saw it earlier (descendants snapshot, pid file read with the
//     chain intact) and it still has the creation time it had then.
//
// A detached process whose parent is gone is only ours through the second route. Anything else is neither counted as a
// survivor nor ended.
var (
	testStart int64 // creation time of this test process (FILETIME); set once in TestMain, read only afterwards
	ourExes   = map[string]bool{"python.exe": true, "scratch.exe": true, "bash.exe": true, "powershell.exe": true, "conhost.exe": true, "cmd.exe": true}
	seenPids  sync.Map // pid -> creation time it had when this test saw it as its own
)

func initOwnStart() {
	me, _ := syscall.GetCurrentProcess()
	testStart, _ = startTime(me)
}

// ctimeOf is the creation time of pid.
func ctimeOf(pid int) (int64, bool) {
	h, err := syscall.OpenProcess(0x1000, false, uint32(pid))
	if err != nil {
		return 0, false
	}
	defer syscall.CloseHandle(h)
	return startTime(h)
}

// chainToUs says whether pid's parents, each no younger than its child, lead to this test process.
func chainToUs(tab procTab, pid int) bool {
	ct, ok := ctimeOf(pid)
	if !ok {
		return false
	}
	for n := 0; n < 32; n++ {
		pp := tab[pid].ppid
		if pp == 0 {
			return false
		}
		if pp == os.Getpid() {
			return true
		}
		pt, ok := ctimeOf(pp)
		if !ok || pt > ct {
			return false
		}
		pid, ct = pp, pt
	}
	return false
}

// noteOurs records the pids whose chain to us holds right now, so that they stay ours after their parents are gone.
func noteOurs(pids []int) {
	var tab procTab // one process-table snapshot for the whole list, taken when a pid is new
	for _, p := range pids {
		if _, known := seenPids.Load(p); known {
			continue // already recorded; isOurs compares the creation time, so a reused id is not taken for it
		}
		if tab == nil {
			tab = snapTab()
		}
		if chainToUs(tab, p) && exeOK(tab, p) {
			if ct, ok := ctimeOf(p); ok {
				seenPids.Store(p, ct)
			}
		}
	}
}

// exeOK says whether pid runs one of the programs these tests start.
func exeOK(tab procTab, pid int) bool {
	return ourExes[strings.ToLower(tab[pid].exe)]
}

type procRec struct {
	ppid int
	exe  string
}

// procTab is one snapshot of the process table: parent id and program of every process.
type procTab map[int]procRec

func snapTab() procTab {
	tab := procTab{}
	snap, err := syscall.CreateToolhelp32Snapshot(syscall.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return tab
	}
	defer syscall.CloseHandle(snap)
	var pe syscall.ProcessEntry32
	pe.Size = uint32(unsafe.Sizeof(pe))
	for err = syscall.Process32First(snap, &pe); err == nil; err = syscall.Process32Next(snap, &pe) {
		tab[int(pe.ProcessID)] = procRec{int(pe.ParentProcessID), syscall.UTF16ToString(pe.ExeFile[:])}
	}
	return tab
}

func isOurs(pid int) bool {
	ct, ok := ctimeOf(pid)
	if !ok || ct < testStart {
		return false
	}
	if v, ok := seenPids.Load(pid); ok && v.(int64) == ct {
		return true // decided before for this very process (same creation time)
	}
	tab := snapTab()
	if !exeOK(tab, pid) {
		return false
	}
	if chainToUs(tab, pid) {
		seenPids.Store(pid, ct)
		return true
	}
	return false
}

// killOurs ends pid when isOurs says it is ours; it reports whether it did.
func killOurs(pid int) bool {
	if !isOurs(pid) {
		return false
	}
	h, err := syscall.OpenProcess(1, false, uint32(pid))
	if err != nil {
		return false
	}
	defer syscall.CloseHandle(h)
	return syscall.TerminateProcess(h, 1) == nil
}

// settle waits up to within for every pid to end, then ends and returns the ones that did not.
func settle(pids []int, within time.Duration) []int {
	end := time.Now().Add(within)
	for time.Now().Before(end) && len(survivors(pids)) > 0 {
		time.Sleep(50 * time.Millisecond)
	}
	s := survivors(pids)
	for _, p := range s {
		killOurs(p)
	}
	return s
}

func killPid(pid int) { killOurs(pid) }

// killWorkers is how many kill runs go at once. Each run has its own process tree and pid file, and the survivor count
// is per run, so the runs do not see each other; the random moment is still random.
var killWorkers = min(max(runtime.NumCPU()/2, 2), 6)

// forEachRun calls f(0..n-1) on killWorkers goroutines and returns when all are done.
func forEachRun(n int, f func(i int)) {
	next := make(chan int)
	var wg sync.WaitGroup
	for w := 0; w < killWorkers; w++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := range next {
				f(i)
			}
		}()
	}
	for i := 0; i < n; i++ {
		next <- i
	}
	close(next)
	wg.Wait()
}

func TestLauncherKilledAtRandomMoments(t *testing.T) {
	runs := 150
	if testing.Short() {
		runs = 12 // one short round still proves the cleanup; the full 150 run without -short
	}
	script := writeScript(t, "spawn.py", spawnScript)
	seed := time.Now().UnixNano()
	var mu sync.Mutex
	total, bad, started := 0, 0, 0
	forEachRun(runs, func(i int) {
		rng := rand.New(rand.NewSource(seed + int64(i)))
		d := time.Duration(rng.Intn(251)) * time.Millisecond
		cmd := exec.Command(testBin, "py", script, pidFile(fmt.Sprintf("rk%d.pids", i)), "sleep")
		if err := cmd.Start(); err != nil {
			t.Error(err)
			return
		}
		// look at the tree all the time until the kill: the launcher's death takes the tree down within milliseconds
		var kids []int
		for end := time.Now().Add(d); time.Now().Before(end); time.Sleep(time.Millisecond) {
			kids = union(kids, noConhost(descendants(cmd.Process.Pid)))
		}
		cmd.Process.Kill()
		cmd.Wait() // the launcher is gone: nothing can start a process after this
		kids = union(kids, noConhost(descendants(cmd.Process.Pid)))
		s := settle(kids, 6*time.Second)
		mu.Lock()
		defer mu.Unlock()
		if len(kids) > 0 {
			started++
		}
		total += len(kids)
		if len(s) > 0 {
			bad++
			t.Errorf("run %d (killed after %v): survivors %s", i, d, named(s))
		}
	})
	t.Logf("%d runs, kill after 0 to 250 ms; in %d of them the child existed at the kill (%d processes seen); runs with survivors: %d", runs, started, total, bad)
}

func TestShellKilledAtRandomMoments(t *testing.T) {
	bash := gitBash()
	if bash == "" {
		t.Skip("no Git bash on this machine")
	}
	// Git\bin\bash.exe is a stub that starts usr\bin\bash.exe: killing the stub leaves the real shell alive. Use the real one.
	if real := filepath.Join(filepath.Dir(filepath.Dir(bash)), "usr", "bin", "bash.exe"); fileExists(real) {
		bash = real
	}
	ps, _ := exec.LookPath("powershell.exe")
	script := writeScript(t, "spawn.py", spawnScript)
	seed := time.Now().UnixNano()
	type kind struct {
		name     string
		runs     int
		lo, span int
	}
	for _, k := range []kind{{"bash", 60, 0, 251}, {"powershell", 20, 700, 1500}} {
		if testing.Short() {
			k.runs = max(3, k.runs/10) // -short: a tenth of the rounds; run without -short for all of them
		}
		if k.name == "powershell" && ps == "" {
			continue
		}
		var mu sync.Mutex
		total, started, bad := 0, 0, 0
		forEachRun(k.runs, func(i int) {
			rng := rand.New(rand.NewSource(seed + int64(i)))
			pf := pidFile(fmt.Sprintf("sk%s%d.pids", k.name, i))
			var cmd *exec.Cmd
			if k.name == "bash" {
				cmd = exec.Command(bash, "-c", fmt.Sprintf("'%s' py '%s' '%s' sleep; echo after", filepath.ToSlash(testBin), filepath.ToSlash(script), filepath.ToSlash(pf)))
			} else {
				cmd = exec.Command(ps, "-NoProfile", "-NonInteractive", "-Command", fmt.Sprintf("& '%s' py '%s' '%s' sleep; Write-Output after", testBin, script, pf))
			}
			if err := cmd.Start(); err != nil {
				t.Error(err)
				return
			}
			time.Sleep(time.Duration(k.lo+rng.Intn(k.span)) * time.Millisecond)
			killPid(cmd.Process.Pid)
			cmd.Wait()
			// msys bash forks a child bash that is the real parent of the launcher: the whole shell dies, subshells too.
			// The tree is looked at before and after those kills, because the launcher ends itself within milliseconds.
			before := descendants(cmd.Process.Pid)
			for _, p := range before {
				if _, exe := parentOf(p); strings.EqualFold(exe, "bash.exe") {
					killPid(p)
				}
			}
			kids := noConhost(union(before, descendants(cmd.Process.Pid)))
			kn := named(kids)
			s := settle(kids, 8*time.Second)
			mu.Lock()
			defer mu.Unlock()
			if len(kids) > 0 {
				started++
			}
			total += len(kids)
			if len(s) > 0 {
				bad++
				t.Errorf("%s run %d: survivors %v of %s", k.name, i, s, kn)
			}
		})
		t.Logf("%s: %d runs; the tree existed at the kill in %d (%d processes seen); runs with survivors: %d", k.name, k.runs, started, total, bad)
	}
}

func TestStdinPipeNeverClosesIsRefused(t *testing.T) {
	t.Parallel()
	cmd := exec.Command(testBin, "py", "--time", "2")
	w, _ := cmd.StdinPipe() // held open, nothing written
	var out strings.Builder
	cmd.Stdout, cmd.Stderr = &out, &out
	t0 := time.Now()
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	pid := cmd.Process.Pid
	err := cmd.Wait()
	w.Close()
	if err == nil || time.Since(t0) > 6*time.Second || !strings.Contains(out.String(), "stdin did not end") {
		t.Fatalf("after %v: %v\n%s", time.Since(t0), err, out.String())
	}
	if alive(pid) || len(settle(descendants(pid), 3*time.Second)) > 0 {
		t.Fatal("something is left running")
	}
}

func TestStdinEndlessIsRefused(t *testing.T) {
	t.Parallel()
	cmd := exec.Command(testBin, "py")
	w, _ := cmd.StdinPipe()
	var out strings.Builder
	cmd.Stdout, cmd.Stderr = &out, &out
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	go func() { // endless input, until the launcher stops reading and the pipe breaks
		chunk := []byte(strings.Repeat("x = 1\n", 1<<14))
		for {
			if _, err := w.Write(chunk); err != nil {
				return
			}
		}
	}()
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	select {
	case err := <-done:
		if err == nil || !strings.Contains(out.String(), "over 4 MB") {
			t.Fatalf("%v\n%s", err, out.String())
		}
	case <-time.After(20 * time.Second):
		killPid(cmd.Process.Pid)
		t.Fatal("endless stdin was not refused")
	}
	files, _ := filepath.Glob(filepath.Join(testRoot, "agent", "scratch", "*.py"))
	for _, f := range files {
		if st, err := os.Stat(f); err == nil && st.Size() > maxScript {
			t.Fatalf("saved %s with %d bytes", f, st.Size())
		}
	}
}

func TestLongOutputThenErrorShowsTheError(t *testing.T) {
	t.Parallel()
	r := run(t, "import sys\nline = 'x' * 99 + '\\n'\nfor _ in range(300000):\n    sys.stdout.write(line)\nraise ValueError('THE REAL ERROR')\n", "py", "--time", "60")
	if r.code != 1 || !strings.Contains(r.out, "error: ValueError: THE REAL ERROR") || !strings.Contains(r.out, "left out") {
		t.Fatalf("code %d, %d bytes\n%.300s ... %s", r.code, len(r.out), r.out, r.out[max(0, len(r.out)-400):])
	}
	if len(r.out) > 22<<10 {
		t.Fatalf("shown %d bytes", len(r.out))
	}
	if !strings.Contains(r.out, "dropped from the file") {
		t.Fatalf("no drop line:\n%s", r.out[max(0, len(r.out)-300):])
	}
}

func TestClosingLineGivesReasonFor124To127(t *testing.T) {
	t.Parallel()
	for _, c := range []int{124, 125, 126, 127} {
		r := run(t, fmt.Sprintf("import sys\nsys.exit(%d)\n", c), "py")
		if r.code != c || !strings.Contains(r.out, fmt.Sprintf("scratch: exit %d (the script's own exit code", c)) {
			t.Fatalf("%d: code %d\n%s", c, r.code, r.out)
		}
	}
	r := run(t, "import time\ntime.sleep(30)\n", "py", "--time", "1")
	if !strings.Contains(r.out, "exit 124 (time limit") {
		t.Fatal(r.out)
	}
	r = run(t, "open('"+filepath.ToSlash(testRoot)+"/HaloCeHD/src/z.c', 'w')\n", "py")
	if !strings.Contains(r.out, "exit 126 (guard rail refused)") {
		t.Fatal(r.out)
	}
}

func TestMoreGuardRails(t *testing.T) {
	t.Parallel()
	root := filepath.ToSlash(testRoot)
	for _, p := range []string{root + "/CLAUDE.md", root + "/.claude/hooks/x.txt", root + "/toolchain/bin/x.exe"} {
		os.MkdirAll(filepath.Join(testRoot, ".claude", "hooks"), 0o755)
		os.MkdirAll(filepath.Join(testRoot, "toolchain", "bin"), 0o755)
		r := run(t, fmt.Sprintf("open(%q, 'w').write('x')\n", p), "py")
		if r.code != exitGuard || !strings.Contains(r.out, p) {
			t.Fatalf("%s: code %d\n%s", p, r.code, r.out)
		}
		if _, err := os.Stat(filepath.FromSlash(p)); err == nil {
			t.Fatalf("%s was created", p)
		}
	}
	// the path is shown as given (mixed case), and the \\?\ form is refused
	mixed := root + "/HaloCeHD/SRC/MixedCase.C"
	r := run(t, fmt.Sprintf("open(%q, 'w')\n", mixed), "py")
	if r.code != exitGuard || !strings.Contains(r.out, mixed) {
		t.Fatalf("code %d\n%s", r.code, r.out)
	}
	long := `\\?\` + filepath.Join(testRoot, "HaloCeHD", "src", "long.c")
	r = run(t, fmt.Sprintf("open(%q, 'w')\n", long), "py")
	if r.code != exitGuard || !strings.Contains(r.out, `\\?\`) {
		t.Fatalf("code %d\n%s", r.code, r.out)
	}
	if _, err := os.Stat(filepath.Join(testRoot, "HaloCeHD", "src", "long.c")); err == nil {
		t.Fatal("long.c was created")
	}
}

func TestPowerShell51PipedNonASCII(t *testing.T) {
	t.Parallel()
	ps, err := exec.LookPath("powershell.exe")
	if err != nil {
		t.Skip("no PowerShell")
	}
	// the documented way: set $OutputEncoding to UTF-8 first, then the pipe carries UTF-8
	cmdline := fmt.Sprintf("$OutputEncoding = [System.Text.UTF8Encoding]::new($false); \"print('\u00e9\u4e2d')\" | & '%s' py", testBin)
	cmd := exec.Command(ps, "-NoProfile", "-NonInteractive", "-Command", cmdline)
	b, _ := cmd.CombinedOutput()
	got := string(b)
	t.Logf("with $OutputEncoding = UTF-8: %q", got)
	if !strings.Contains(got, "\u00e9\u4e2d") {
		t.Fatalf("not UTF-8 through the pipe: %q", got)
	}
	cmd = exec.Command(ps, "-NoProfile", "-NonInteractive", "-Command", fmt.Sprintf("\"print('\u00e9\u4e2d')\" | & '%s' py", testBin))
	b, _ = cmd.CombinedOutput()
	t.Logf("default $OutputEncoding: %q", string(b))
	_ = io.Discard
}

func fileExists(p string) bool { _, err := os.Stat(p); return err == nil }

// named is "pid:exe" for each pid, for the failure message.
func named(pids []int) string {
	var s []string
	for _, p := range pids {
		_, exe := parentOf(p)
		s = append(s, fmt.Sprintf("%d:%s", p, exe))
	}
	return strings.Join(s, " ")
}

// noConhost drops console hosts: they end by themselves with the last process of their console.
func noConhost(pids []int) []int {
	var out []int
	for _, p := range pids {
		if _, exe := parentOf(p); !strings.EqualFold(exe, "conhost.exe") {
			out = append(out, p)
		}
	}
	return out
}

func union(a, b []int) []int {
	seen := map[int]bool{}
	var out []int
	for _, p := range append(append([]int{}, a...), b...) {
		if !seen[p] {
			seen[p] = true
			out = append(out, p)
		}
	}
	return out
}
