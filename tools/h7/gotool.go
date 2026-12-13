package main

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
)

// goTool finds the Go toolchain for the gotest check and `gate --merge --self`: `go` on PATH, else the first
// toolchain/go/bin/go(.exe) above start (the repository, the current directory, this program). It also returns the
// environment to run it in: GOTMPDIR defaults to the toolchain/bin/gotmp beside it when that directory exists (the owner
// excluded it from the virus scanner), so a build there is not scanned file by file.
func goTool(starts ...string) (prog string, env []string) {
	exe := "go"
	if runtime.GOOS == "windows" {
		exe = "go.exe"
	}
	prog = ""
	var tc string // the project folder's toolchain directory, when found
	for _, s := range starts {
		for a := s; a != ""; a = filepath.Dir(a) {
			if fileExists(filepath.Join(a, "toolchain", "go", "bin", exe)) {
				tc = filepath.Join(a, "toolchain")
				break
			}
			if filepath.Dir(a) == a {
				break
			}
		}
		if tc != "" {
			break
		}
	}
	if p, err := exec.LookPath("go"); err == nil {
		prog = p
	} else if tc != "" {
		prog = filepath.Join(tc, "go", "bin", exe)
	}
	env = os.Environ()
	if tc != "" && os.Getenv("GOTMPDIR") == "" {
		if d := filepath.Join(tc, "bin", "gotmp"); dirExists(d) {
			env = append(env, "GOTMPDIR="+d)
		}
	}
	return prog, env
}

func dirExists(p string) bool {
	st, err := os.Stat(p)
	return err == nil && st.IsDir()
}

// selfStarts is where goTool looks for the toolchain: the repository, the current directory, this program.
func selfStarts(root string) []string {
	s := []string{root}
	if wd, err := os.Getwd(); err == nil {
		s = append(s, wd)
	}
	if exe, err := os.Executable(); err == nil {
		s = append(s, filepath.Dir(exe))
	}
	return s
}

// runGo runs the Go tool in dir under ctx (the whole process tree dies with ctx) and returns its combined output.
func runGo(ctx context.Context, dir string, prog string, env []string, args ...string) ([]byte, error) {
	cmd := exec.CommandContext(ctx, prog, args...)
	cmd.Dir, cmd.Env = dir, env
	var out bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &out
	cmd.Cancel = func() error { return killTree(cmd.Process.Pid) }
	cmd.WaitDelay = killGrace
	err := cmd.Run()
	return out.Bytes(), err
}
