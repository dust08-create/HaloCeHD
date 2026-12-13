package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

// Data loaders. Tunables live in tools/xbx/data, never in Go code.

// readTSV reads a tab-separated file: first non-comment line is the header; lines
// starting with # and blank lines are skipped. Rows come back keyed by header.
func readTSVFile(path string) ([]map[string]string, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return parseTSV(bufio.NewScanner(f), path)
}

func parseTSV(sc *bufio.Scanner, name string) ([]map[string]string, error) {
	sc.Buffer(make([]byte, 1<<20), 16<<20)
	var header []string
	var rows []map[string]string
	for sc.Scan() {
		line := strings.TrimRight(sc.Text(), "\r")
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		cols := strings.Split(line, "\t")
		if header == nil {
			header = cols
			continue
		}
		row := make(map[string]string, len(header))
		for i, h := range header {
			if i < len(cols) {
				row[h] = cols[i]
			}
		}
		rows = append(rows, row)
	}
	if err := sc.Err(); err != nil {
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	return rows, nil
}

func loadDataTSV(name string) ([]map[string]string, error) {
	d, err := dataDir()
	if err != nil {
		return nil, err
	}
	return readTSVFile(filepath.Join(d, name))
}

func loadDataJSON(name string, v any) error {
	d, err := dataDir()
	if err != nil {
		return err
	}
	b, err := os.ReadFile(filepath.Join(d, name))
	if err != nil {
		return err
	}
	return json.Unmarshal(b, v)
}

// Timings is data/timings.tsv (key, value, unit, note).
type Timings map[string]string

// timingsOverride replaces rows of timings.tsv; only the test binary sets it (TestMain), to shorten waits that are timeouts.
var timingsOverride map[string]string

func loadTimings() (Timings, error) {
	rows, err := loadDataTSV("timings.tsv")
	if err != nil {
		return nil, err
	}
	t := Timings{}
	for _, r := range rows {
		if r["key"] != "" {
			t[r["key"]] = r["value"]
		}
	}
	for k, v := range timingsOverride {
		t[k] = v
	}
	return t, nil
}

func (t Timings) Int(key string) (int, error) {
	v, ok := t[key]
	if !ok {
		return 0, fmt.Errorf("data/timings.tsv has no key %q", key)
	}
	n, err := strconv.Atoi(strings.TrimSpace(v))
	if err != nil {
		return 0, fmt.Errorf("data/timings.tsv key %q: %v", key, err)
	}
	return n, nil
}

func (t Timings) Millis(key string) (time.Duration, error) {
	n, err := t.Int(key)
	return time.Duration(n) * time.Millisecond, err
}

func (t Timings) Seconds(key string) (time.Duration, error) {
	n, err := t.Int(key)
	return time.Duration(n) * time.Second, err
}

// mustInts reads several int keys, returning the first error.
func (t Timings) Ints(keys ...string) ([]int, error) {
	out := make([]int, len(keys))
	for i, k := range keys {
		n, err := t.Int(k)
		if err != nil {
			return nil, err
		}
		out[i] = n
	}
	return out, nil
}

// DefaultTimeout is the --timeout default.
func (c *Ctx) DefaultTimeout() (time.Duration, error) {
	if c.Timeout > 0 {
		return c.Timeout, nil
	}
	t, err := loadTimings()
	if err != nil {
		return 0, err
	}
	return t.Seconds("default_timeout_s")
}

// Config is the part of agent/config.json xbx reads. Nothing else in that file
// (and no token file) is ever read or printed.
type Config struct {
	ConsoleIP string `json:"console_ip"`
	Bind      string `json:"bind"`
}

func loadConfig() (Config, error) {
	var c Config
	a, err := agentDir()
	if err != nil {
		return c, err
	}
	b, err := os.ReadFile(filepath.Join(a, "config.json"))
	if err != nil {
		return c, err
	}
	if err := json.Unmarshal(b, &c); err != nil {
		return c, fmt.Errorf("agent/config.json: %v", err)
	}
	if c.ConsoleIP == "" {
		return c, fmt.Errorf("agent/config.json has no console_ip")
	}
	return c, nil
}
