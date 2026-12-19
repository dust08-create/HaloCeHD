package main

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
)

// Where things live. The project folder is found by walking up from the working
// directory (then from the xbx.exe folder) to the first folder that holds
// agent/config.json and the HaloCeHD checkout. Override with XBX_ROOT.

func exists(p string) bool { _, err := os.Stat(p); return err == nil }

// walkUp returns start/rel or the first ancestor's rel that exists, else "".
func walkUp(start, rel string) string {
	dir := start
	for {
		p := filepath.Join(dir, rel)
		if exists(p) {
			return p
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return ""
		}
		dir = parent
	}
}

func projectRoot() (string, error) {
	if r := os.Getenv("XBX_ROOT"); r != "" {
		return r, nil
	}
	var starts []string
	if wd, err := os.Getwd(); err == nil {
		starts = append(starts, wd)
	}
	if exe, err := os.Executable(); err == nil {
		starts = append(starts, filepath.Dir(exe))
	}
	// The project folder holds both agent/config.json and HaloCeHD (a stray wt/agent/ exists).
	for _, s := range starts {
		for dir := s; ; {
			if exists(filepath.Join(dir, "agent", "config.json")) && exists(filepath.Join(dir, "HaloCeHD")) {
				return dir, nil
			}
			parent := filepath.Dir(dir)
			if parent == dir {
				break
			}
			dir = parent
		}
	}
	return "", errors.New("project folder not found (no agent/config.json above the working directory or xbx.exe); set XBX_ROOT")
}

// agentDir is the local runtime-state folder (seat.lock, xbx.log.tsv, config.json).
func agentDir() (string, error) {
	if a := os.Getenv("XBX_AGENT"); a != "" {
		return a, nil
	}
	r, err := projectRoot()
	if err != nil {
		return "", err
	}
	return filepath.Join(r, "agent"), nil
}

func agentPath(parts ...string) (string, error) {
	a, err := agentDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(append([]string{a}, parts...)...), nil
}

func copyFile(src, dst string) error {
	b, err := os.ReadFile(src)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
		return err
	}
	return os.WriteFile(dst, b, 0o644)
}

func readJSON(path string, dst any) bool {
	b, err := os.ReadFile(path)
	return err == nil && json.Unmarshal(b, dst) == nil
}

func readAgentJSON(name string, dst any) string {
	p, err := agentPath(name)
	if err != nil {
		return ""
	}
	readJSON(p, dst)
	return p
}

func writeJSON(path string, v any, indent bool) {
	var b []byte
	if indent {
		b, _ = json.MarshalIndent(v, "", "  ")
	} else {
		b, _ = json.Marshal(v)
	}
	tmp := path + ".tmp"
	if os.WriteFile(tmp, b, 0o644) == nil {
		os.Rename(tmp, path)
	}
}

func writeAgentJSON(name string, v any) {
	if p, err := agentPath(name); err == nil {
		writeJSON(p, v, false)
	}
}

// repoFile finds a repo-relative path: first in the working directory's tree (a worktree
// being edited wins), then in the project's HaloCeHD checkout.
func repoFile(rel string) (string, error) {
	if wd, err := os.Getwd(); err == nil {
		if p := walkUp(wd, rel); p != "" {
			return p, nil
		}
	}
	if r, err := projectRoot(); err == nil {
		p := filepath.Join(r, "HaloCeHD", rel)
		if exists(p) {
			return p, nil
		}
	}
	return "", errors.New(rel + " not found (looked above the working directory and in <project>/HaloCeHD)")
}

func dataDir() (string, error) {
	if d := os.Getenv("XBX_DATA"); d != "" {
		return d, nil
	}
	return repoFile(filepath.Join("tools", "xbx", "data"))
}

func buildsDir() (string, error) {
	if d := os.Getenv("XBX_BUILDS"); d != "" {
		return d, nil
	}
	return repoFile("builds")
}
