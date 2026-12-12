//go:build windows

// scratch: run a throwaway Python script so that nothing is left behind (#787, D-proc-238). Go standard library only.
package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	exitTime    = 124 // time limit hit, the tree was killed
	exitRefused = 125 // the launcher refused: usage, empty script, no Python, a limit it must have could not be set
	exitGuard   = 126 // a guard rail inside the script refused a write or an open (the script's own exit code is 126 then)
	exitShell   = 127 // the calling shell ended, the tree was killed (nobody is left to read the line)

	defTime  = 120 * time.Second
	maxTime  = 30 * time.Minute
	memLimit = 2 << 30

	maxScript = 4 << 20 // a script read from stdin may be this long
)

const helpText = `scratch: run a throwaway Python script; the whole process tree dies with the launcher.
  scratch py [--time T] [--cpus N] [--cwd DIR] [FILE.py | -] [ARGS...]
  FILE.py runs in place; with no FILE (or -) the script is all of stdin, read first (a heredoc works), saved under
  agent/scratch/ and never waits on the shell's stdin (at most 4 MB, within --time). An empty script is refused.
  Everything after FILE is ARGS. Windows PowerShell 5.1 pipes ASCII: set $OutputEncoding to UTF-8 first or pass FILE.
  --time T   limit, seconds or 90s / 5m (default 120s, max 30m)       --cpus N   CPU cap in threads (default 1)
  --cwd DIR  start folder (default: the project root, wherever the shell stands)
Limits: kill-on-close job, no breakaway, below-normal priority, 2 GB memory, CPU hard cap for the whole tree.
Also stops when the calling shell ends. UTF-8, unbuffered; stderr is merged into stdout.
Output over 200 lines or 20 KB shows the first and last 100 lines / 10 KB; the whole text is in the file named on
the last line: "scratch: exit N | time | cpu | out PATH". An error shows its last script frames and line numbers.
Guard rails (a help, not a boundary): writes in the checkout or a worktree (except builds/, tmp/, ...), to CLAUDE.md,
.claude, toolchain or a \\?\ path, and opens of key or token files are refused with exit 126; use Edit for source.
A process started through Windows itself (WMI, Task Scheduler, a service) is not covered; the PM's hook reports those.
Exit: the script's own code; 124 time limit; 125 refused (usage, empty script, no python, limit); 126 guard rail;
127 calling shell gone. Python is found on PATH. Override of the root for tests: SCRATCH_ROOT.
`

type opts struct {
	timeLimit time.Duration
	cpus      int
	cwd       string
	file      string // "" or "-" = stdin
	args      []string
}

func main() { os.Exit(realMain(os.Args[1:], os.Stdout, os.Stderr)) }

func refuse(errw io.Writer, format string, a ...any) int {
	fmt.Fprintf(errw, "scratch: "+format+"\n", a...)
	return exitRefused
}

func parseTime(s string) (time.Duration, error) {
	if f, err := strconv.ParseFloat(s, 64); err == nil {
		return time.Duration(f * float64(time.Second)), nil
	}
	return time.ParseDuration(s)
}

func parseArgs(args []string) (*opts, error) {
	o := &opts{timeLimit: defTime, cpus: 1}
	i := 0
	for ; i < len(args); i++ {
		a := args[i]
		if a == "--" {
			i++
			break
		}
		if a == "-" || !strings.HasPrefix(a, "-") {
			break
		}
		name, val, hasVal := strings.Cut(a, "=")
		need := func() (string, error) {
			if hasVal {
				return val, nil
			}
			if i+1 >= len(args) {
				return "", fmt.Errorf("%s needs a value", name)
			}
			i++
			return args[i], nil
		}
		switch name {
		case "--time":
			v, err := need()
			if err != nil {
				return nil, err
			}
			d, err := parseTime(v)
			if err != nil || d <= 0 || d > maxTime {
				return nil, fmt.Errorf("--time %q: want 1s to 30m (seconds, 90s, 5m)", v)
			}
			o.timeLimit = d
		case "--cpus":
			v, err := need()
			if err != nil {
				return nil, err
			}
			n, err := strconv.Atoi(v)
			if err != nil || n < 1 || n > 256 {
				return nil, fmt.Errorf("--cpus %q: want a whole number from 1", v)
			}
			o.cpus = n
		case "--cwd":
			v, err := need()
			if err != nil {
				return nil, err
			}
			o.cwd = v
		default:
			return nil, fmt.Errorf("unknown flag %s (scratch help)", name)
		}
	}
	if i < len(args) {
		o.file = args[i]
		o.args = args[i+1:]
	}
	return o, nil
}

func realMain(args []string, out, errw io.Writer) int {
	if len(args) == 0 || args[0] == "help" || args[0] == "-h" || args[0] == "--help" {
		fmt.Fprint(out, helpText)
		if len(args) == 0 {
			return exitRefused
		}
		return 0
	}
	if args[0] != "py" {
		return refuse(errw, "unknown command %q (scratch help)", args[0])
	}
	o, err := parseArgs(args[1:])
	if err != nil {
		return refuse(errw, "%v", err)
	}
	return runPy(o, out, errw)
}

// findRoot is the project root: SCRATCH_ROOT, else two folders above toolchain/bin/scratch.exe, else the outermost
// folder above the current one that holds CLAUDE.md (a worktree has its own, the project folder is the outer one).
func findRoot() (string, error) {
	if r := os.Getenv("SCRATCH_ROOT"); r != "" {
		return filepath.Abs(r)
	}
	if exe, err := os.Executable(); err == nil {
		d := filepath.Dir(exe)
		if strings.EqualFold(filepath.Base(d), "bin") && strings.EqualFold(filepath.Base(filepath.Dir(d)), "toolchain") {
			return filepath.Dir(filepath.Dir(d)), nil
		}
	}
	wd, err := os.Getwd()
	if err != nil {
		return "", err
	}
	root := ""
	for d := wd; ; {
		if _, err := os.Stat(filepath.Join(d, "CLAUDE.md")); err == nil {
			root = d
		}
		p := filepath.Dir(d)
		if p == d {
			break
		}
		d = p
	}
	if root == "" {
		return "", fmt.Errorf("no project root (no CLAUDE.md above %s); set SCRATCH_ROOT", wd)
	}
	return root, nil
}

// findPython scans PATH for python.exe, then python3.exe; a zero-byte entry is the Microsoft Store stub and is skipped.
func findPython() (string, error) {
	for _, name := range []string{"python.exe", "python3.exe"} {
		for _, d := range filepath.SplitList(os.Getenv("PATH")) {
			if d == "" {
				continue
			}
			p := filepath.Join(d, name)
			if st, err := os.Stat(p); err == nil && !st.IsDir() && st.Size() > 0 {
				return p, nil
			}
		}
	}
	return "", fmt.Errorf("no python.exe or python3.exe on PATH (the Microsoft Store stub does not count); install Python or fix PATH")
}

func isTerminal(f *os.File) bool {
	var mode uint32
	return syscall.GetConsoleMode(syscall.Handle(f.Fd()), &mode) == nil // NUL is a character device but not a console
}

func fmtDur(d time.Duration) string { return fmt.Sprintf("%.2fs", d.Seconds()) }

// readStdin reads the script from stdin: at most maxScript bytes and within the time limit (a pipe that never closes
// or endless input is refused, not waited for). The reading goroutine may stay blocked; the process ends right after.
func readStdin(limit time.Duration) ([]byte, error) {
	type res struct {
		b   []byte
		err error
	}
	ch := make(chan res, 1)
	go func() {
		b, err := io.ReadAll(io.LimitReader(os.Stdin, maxScript+1))
		ch <- res{b, err}
	}()
	select {
	case r := <-ch:
		if r.err != nil {
			return nil, fmt.Errorf("reading the script from stdin: %v", r.err)
		}
		if len(r.b) > maxScript {
			return nil, fmt.Errorf("the script on stdin is over %d MB; refused, nothing started (save it as a file and pass FILE)", maxScript>>20)
		}
		return r.b, nil
	case <-time.After(limit):
		return nil, fmt.Errorf("stdin did not end within the time limit (%s); refused, nothing started (is the pipe left open?)", fmtDur(limit))
	}
}

func runPy(o *opts, out, errw io.Writer) int {
	tStart := time.Now()
	defer SetUTF8Console()()
	var notes []string
	// If the calling shell dies we stop at once; the kill-on-close job takes the script down with us.
	var job *Job
	if n := WatchParent(func() {
		if job != nil {
			job.Kill()
		}
		os.Exit(exitShell)
	}); n != "" {
		notes = append(notes, n)
	}

	root, err := findRoot()
	if err != nil {
		return refuse(errw, "%v", err)
	}
	dir := filepath.Join(root, "agent", "scratch")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return refuse(errw, "%v", err)
	}

	// The script: a file in place, or all of stdin, saved first.
	var src []byte
	script := o.file
	if o.file == "" || o.file == "-" {
		if isTerminal(os.Stdin) {
			return refuse(errw, "no FILE and stdin is a terminal; give FILE.py or a heredoc")
		}
		src, err = readStdin(o.timeLimit)
		if err != nil {
			return refuse(errw, "%v", err)
		}
	} else {
		if src, err = os.ReadFile(script); err != nil {
			return refuse(errw, "%v", err)
		}
		if script, err = filepath.Abs(script); err != nil {
			return refuse(errw, "%v", err)
		}
	}
	if len(bytes.TrimSpace(bytes.TrimPrefix(src, []byte("\xef\xbb\xbf")))) == 0 {
		return refuse(errw, "empty script, nothing started")
	}
	stamp := fmt.Sprintf("%s-%d", time.Now().Format("20060102-150405"), os.Getpid())
	if o.file == "" || o.file == "-" {
		script = filepath.Join(dir, stamp+".py")
		if err := os.WriteFile(script, src, 0o644); err != nil {
			return refuse(errw, "%v", err)
		}
	}
	py, err := findPython()
	if err != nil {
		return refuse(errw, "%v", err)
	}
	sum := sha256.Sum256([]byte(runnerSrc))
	runner := filepath.Join(dir, "_run-"+hex.EncodeToString(sum[:4])+".py")
	if st, err := os.Stat(runner); err != nil || st.Size() != int64(len(runnerSrc)) {
		if err := os.WriteFile(runner, []byte(runnerSrc), 0o644); err != nil {
			return refuse(errw, "%v", err)
		}
	}
	outPath := filepath.Join(dir, stamp+".out")
	of, err := os.Create(outPath)
	if err != nil {
		return refuse(errw, "%v", err)
	}
	defer of.Close()

	job, lim, err := NewJob(memLimit, o.cpus)
	if err != nil {
		return refuse(errw, "%v", err)
	}
	notes = append(notes, lim.Notes...)

	pr, pw, err := os.Pipe()
	if err != nil {
		job.Kill()
		return refuse(errw, "%v", err)
	}
	nul, err := os.Open(os.DevNull)
	if err != nil {
		job.Kill()
		return refuse(errw, "%v", err)
	}
	defer nul.Close()

	cwd := root
	if o.cwd != "" {
		if cwd, err = filepath.Abs(o.cwd); err != nil {
			job.Kill()
			return refuse(errw, "%v", err)
		}
	}
	env := append(os.Environ(), "PYTHONUTF8=1", "PYTHONIOENCODING=utf-8", "PYTHONUNBUFFERED=1",
		"PYTHONDONTWRITEBYTECODE=1", "SCRATCH_ROOT="+root)
	t0 := time.Now()
	// The child is created inside the job in one step: no moment outside, no breakaway flag anywhere.
	proc, _, err := job.Spawn(py, append([]string{"-X", "utf8", "-u", "-B", runner, script}, o.args...), env, cwd, syscall.Handle(nul.Fd()), syscall.Handle(pw.Fd()))
	pw.Close()
	if err != nil {
		job.Kill()
		return refuse(errw, "cannot start %s: %v", py, err)
	}
	defer syscall.CloseHandle(proc)

	lw := &limitWriter{w: of}
	copied := make(chan struct{})
	go func() { io.Copy(lw, pr); close(copied) }()
	done := make(chan struct{})
	go func() { syscall.WaitForSingleObject(proc, syscall.INFINITE); close(done) }()

	timedOut := false
	select {
	case <-done:
	case <-time.After(max(o.timeLimit-time.Since(tStart), time.Millisecond)): // reading stdin counted too
		timedOut = true
	}
	cpu := time.Duration(job.CPUTime()) * 100
	elapsed := time.Since(t0)
	job.Kill() // the script is done or out of time: whatever it left running ends here
	<-done
	select {
	case <-copied:
	case <-time.After(3 * time.Second):
	}
	pr.Close()

	var ec uint32
	syscall.GetExitCodeProcess(proc, &ec)
	code := int(int32(ec))
	full, _ := os.ReadFile(outPath)
	shown := headTail(full, outPath)
	if lw.dropped > 0 {
		shown = headTailCut(full, lw.Tail(), lw.dropped, outPath)
	}
	reason := ""
	switch {
	case timedOut:
		code, reason = exitTime, " (time limit "+fmtDur(o.timeLimit)+", tree killed)"
	case code == exitGuard && bytes.Contains(lw.Tail(), []byte("error: ScratchRefused:")):
		reason = " (guard rail refused)"
	case code >= exitTime && code <= exitShell:
		reason = " (the script's own exit code, not a scratch refusal)"
	}
	for _, n := range notes {
		fmt.Fprintf(out, "scratch: note: %s\n", n)
	}
	out.Write(shown)
	if len(shown) > 0 && shown[len(shown)-1] != '\n' {
		fmt.Fprintln(out)
	}
	if lw.dropped > 0 {
		fmt.Fprintf(out, "scratch: output over %d MB, %d bytes dropped from the file\n", fileCap>>20, lw.dropped)
	}
	fmt.Fprintf(out, "scratch: exit %d%s | %s | cpu %s | out %s\n", code, reason, fmtDur(elapsed), fmtDur(cpu), outPath)
	return code
}
