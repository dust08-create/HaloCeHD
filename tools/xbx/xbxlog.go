package main

import (
	"bufio"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

// agent/xbx.log.tsv: append-only, one short line per command:
//   time <TAB> ticket <TAB> command <TAB> exit <TAB> wall_ms <TAB> detail
// The folder is under OneDrive, which has stalled writes: each attempt runs in a
// goroutine with a timeout and the append is retried.

const logName = "xbx.log.tsv"

type logEntry struct {
	Time   string `json:"time"`
	Ticket string `json:"ticket"`
	Cmd    string `json:"cmd"`
	Exit   int    `json:"exit"`
	WallMS int64  `json:"wall_ms"`
	Detail string `json:"detail"`
}

func clean(s string) string {
	return strings.NewReplacer("\t", " ", "\r", " ", "\n", " ").Replace(s)
}

func (e logEntry) line() string {
	return strings.Join([]string{e.Time, clean(e.Ticket), clean(e.Cmd), strconv.Itoa(e.Exit), strconv.FormatInt(e.WallMS, 10), clean(e.Detail)}, "\t") + "\n"
}

func parseLogLine(line string) (logEntry, bool) {
	f := strings.Split(strings.TrimRight(line, "\r\n"), "\t")
	if len(f) < 5 {
		return logEntry{}, false
	}
	exit, e1 := strconv.Atoi(f[3])
	wall, e2 := strconv.ParseInt(f[4], 10, 64)
	if e1 != nil || e2 != nil {
		return logEntry{}, false
	}
	e := logEntry{Time: f[0], Ticket: f[1], Cmd: f[2], Exit: exit, WallMS: wall}
	if len(f) > 5 {
		e.Detail = f[5]
	}
	return e, true
}

func appendOnce(path, line string, timeout time.Duration) error {
	done := make(chan error, 1)
	go func() {
		f, err := os.OpenFile(path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
		if err != nil {
			done <- err
			return
		}
		_, err = f.WriteString(line)
		if cerr := f.Close(); err == nil {
			err = cerr
		}
		done <- err
	}()
	select {
	case err := <-done:
		return err
	case <-time.After(timeout):
		return fmt.Errorf("append stalled for %v", timeout)
	}
}

// appendLog writes one entry, retrying per data/timings.tsv.
func appendLog(e logEntry) error {
	dir, err := agentDir()
	if err != nil {
		return err
	}
	t, err := loadTimings()
	if err != nil {
		return err
	}
	n, err := t.Int("log_retries")
	if err != nil {
		return err
	}
	gap, err := t.Millis("log_retry_ms")
	if err != nil {
		return err
	}
	to, err := t.Millis("log_write_timeout_ms")
	if err != nil {
		return err
	}
	path := filepath.Join(dir, logName)
	for i := 0; i < n; i++ {
		if err = appendOnce(path, e.line(), to); err == nil {
			gcAfterWrite("log")
			return nil
		}
		time.Sleep(gap)
	}
	return fmt.Errorf("log not written after %d tries: %v", n, err)
}

func nowEntry(ticket, cmd string, exit int, wall time.Duration, detail string) logEntry {
	return logEntry{Time: time.Now().Format(time.RFC3339), Ticket: ticket, Cmd: cmd, Exit: exit, WallMS: wall.Milliseconds(), Detail: detail}
}

func readLog() ([]logEntry, error) {
	dir, err := agentDir()
	if err != nil {
		return nil, err
	}
	f, err := os.Open(filepath.Join(dir, logName))
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	defer f.Close()
	var out []logEntry
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 1<<20), 16<<20)
	for sc.Scan() {
		if e, ok := parseLogLine(sc.Text()); ok {
			out = append(out, e)
		}
	}
	return out, sc.Err()
}
