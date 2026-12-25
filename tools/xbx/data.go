package main

import (
	"bufio"
	"encoding/json"
	"os"
)

// Data loaders. Tunables live in tools/xbx/data, never in Go code.

// readTSV reads a tab-separated file: first non-comment line is the header; lines
// starting with # and blank lines are skipped. Rows come back keyed by header.
func readTSVFile(path string) ([]xmss, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return parseTSV(bufio.NewScanner(f), path)
}

func parseTSV(sc *bufio.Scanner, name string) ([]xmss, error) {
	sc.Buffer(make(xbs, 1<<20), 16<<20)
	var header xss
	var rows []xmss
	for sc.Scan() {
		line := xtrr(sc.Text(), "\r")
		if xtrim(line) == "" || xpre(line, "#") {
			continue
		}
		cols := xsplit(line, "\t")
		if header == nil {
			header = cols
			continue
		}
		row := make(xmss, len(header))
		for i, h := range header {
			if i < len(cols) {
				row[h] = cols[i]
			}
		}
		rows = append(rows, row)
	}
	if err := sc.Err(); err != nil {
		return nil, xef("%s: %w", name, err)
	}
	return rows, nil
}

func loadDataTSV(name string) ([]xmss, error) {
	d, err := dataDir()
	if err != nil {
		return nil, err
	}
	return readTSVFile(xfj(d, name))
}

// Timings is data/timings.tsv (key, value, unit, note).
type Timings xmss

// timingsOverride replaces rows of timings.tsv; only the test binary sets it (TestMain), to shorten waits that are timeouts.
var timingsOverride xmss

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

func (t Timings) raw(key string) (string, error) {
	v, ok := t[key]
	if !ok {
		return "", xef("data/timings.tsv has no key %q", key)
	}
	return xtrim(v), nil
}

func (t Timings) Int(key string) (int, error) {
	v, err := t.raw(key)
	if err != nil {
		return 0, err
	}
	n, err := xatoi(v)
	if err != nil {
		return 0, xef("data/timings.tsv key %q: %v", key, err)
	}
	return n, nil
}

func (t Timings) Millis(key string) (xdur, error) {
	n, err := t.Int(key)
	return xdur(n) * xms, err
}

func (t Timings) Seconds(key string) (xdur, error) {
	n, err := t.Int(key)
	return xdur(n) * xsec, err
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
func (c *Ctx) DefaultTimeout() (xdur, error) {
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
	b, err := xrf(xfj(a, "config.json"))
	if err != nil {
		return c, err
	}
	if err := json.Unmarshal(b, &c); err != nil {
		return c, xef("agent/config.json: %v", err)
	}
	if c.ConsoleIP == "" {
		return c, xef("agent/config.json has no console_ip")
	}
	return c, nil
}
