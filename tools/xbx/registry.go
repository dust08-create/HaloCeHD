package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"maps"
	"slices"
	"strings"
	"time"
)

// M is a JSON object map.
type M = map[string]any

// Exit codes (the contract every command keeps).
const (
	ExitOK      = iota // done
	ExitFailed         // tried and failed
	ExitRefused        // refused, nothing was sent to the console
	ExitDown           // the console did not answer
	ExitCrashed        // the game crashed and the console relaunched it while xbx was waiting (JSON: crashed true)
)

// Ctx is what a command gets from the dispatcher.
type Ctx struct {
	Ticket string
	JSON   bool
	// Timeout 0 = not given: use DefaultTimeout(). Bind is --bind IP, the PC adapter address
	// (global flag); "" = config.json bind, else the adapter on the console subnet.
	Timeout  time.Duration
	Bind     string
	Out, Err io.Writer
	Detail   string // set by the command: one short phrase for the log line
	BootNote string // set when the console restarted since xbx last looked
}

// Cmd is one command: one file registers one of these from init().
type Cmd struct {
	// Name "seat take"; Short one complete short phrase for the `xbx help` screen (no
	// truncation anywhere); Usage "xbx seat take [flags]"; Help what it does, arguments, an
	// example, exit codes.
	Name, Short, Usage, Help string
	// Setup registers the command's own flags on fs and returns the run function.
	// pos are the non-flag arguments. The return value is the exit code.
	Setup func(fs *flag.FlagSet) func(c *Ctx, pos []string) int
	Run   func(c *Ctx, pos []string) int
	// Removed: set by register for the names in removedCmds; main refuses the command before it runs.
	Removed bool
}

var registry = map[string]*Cmd{}

// The commands whose console side was removed in #733 (D-proc-224 / 225 / 226: the watchdog,
// the boot guard, the crash records and logs, the kernel-stop hooks, the quick-reboot launch)
// refuse with removedMsg and send nothing; only stubs remain (removed.go, which also fills
// removedCmds; the code went in #803). The owner puts the .xbe files on the console by FTP
// until a redesign.
func setOf(words ...string) map[string]bool {
	m := map[string]bool{}
	for _, w := range words {
		m[w] = true
	}
	return m
}

const removedMsg = "unavailable: removed by #733 (the console's watchdog, boot guard, crash and launch code is gone); deploy by FTP"

func register(c *Cmd) {
	if _, dup := registry[c.Name]; dup {
		panic("xbx: command registered twice: " + c.Name)
	}
	if removedCmds[c.Name] {
		c.Removed = true
		c.Help = "UNAVAILABLE: " + removedMsg + ".\nWhat it did:" + c.Short + "\n" + c.Help
		c.Short = "unavailable, removed by #733: deploy by FTP"
	}
	registry[c.Name] = c
}

func sortedNames() []string { return slices.Sorted(maps.Keys(registry)) }

// Printf writes to the command's stdout.
func (c *Ctx) Printf(format string, a ...any) { fmt.Fprintf(c.Out, format, a...) }

// Errorf writes to stderr.
func (c *Ctx) Errorf(format string, a ...any) { fmt.Fprintf(c.Err, format, a...) }

func (c *Ctx) needSyms(s *Session, specs ...string) (symLookup, int) {
	sym, err := s.symsFor(specs...)
	if err != nil {
		return nil, c.RefuseErr("no-symbols", err)
	}
	return sym, 0
}

// withBootNote adds "boot_note" to a JSON object (every --json result carries it when the console
// restarted since xbx last looked; a non-object value is left alone).
func withBootNote(b []byte, note string) []byte {
	if note == "" || len(b) < 2 || b[0] != '{' {
		return b
	}
	nb, _ := json.Marshal(note)
	out := strings.TrimRight(string(b[:len(b)-1]), " \t\r\n")
	if !strings.HasSuffix(out, "{") {
		out += ","
	}
	return []byte(out + `"boot_note":` + string(nb) + "}")
}

// Emit prints v as one JSON object with --json, else the text. The JSON carries boot_note when the
// console restarted since xbx last looked.
func (c *Ctx) Emit(v any, text string) {
	if c.JSON {
		b, err := json.Marshal(v)
		if err != nil {
			fmt.Fprintf(c.Err, "xbx: json: %v\n", err)
			return
		}
		var ind bytes.Buffer
		if json.Indent(&ind, withBootNote(b, c.BootNote), "", "  ") == nil {
			b = ind.Bytes()
		}
		fmt.Fprintf(c.Out, "%s\n", b)
		return
	}
	if !strings.HasSuffix(text, "\n") {
		text += "\n"
	}
	fmt.Fprint(c.Out, text)
}

func (c *Ctx) errOut(code int, m M, msg string) int {
	if c.JSON {
		c.Emit(m, "")
	} else {
		fmt.Fprintf(c.Err, "xbx: %s\n", msg)
	}
	return code
}

func (c *Ctx) emitXfer(n int, skipped []string, st xferStats, m M, b *strings.Builder) int {
	c.Detail = fmt.Sprintf("%d files %.2fMB/s skipped=%d", n, st.MBps(), len(skipped))
	m["ok"], m["skipped"], m["bytes"] = true, skipped, st.Bytes
	if n > 0 {
		m["transfer"] = st.json()
	}
	c.Emit(m, b.String())
	return ExitOK
}

// Refuse reports a refusal (exit 2: nothing was sent).
func (c *Ctx) Refuse(code, msg string, extra ...M) int {
	m := M{"ok": false, "refused": code, "message": msg}
	for _, e := range extra {
		maps.Copy(m, e)
	}
	return c.errOut(ExitRefused, m, fmt.Sprintf("refused (%s): %s", code, msg))
}

// RefuseErr reports a refusal with err's message.
func (c *Ctx) RefuseErr(code string, err error) int { return c.Refuse(code, err.Error()) }

// Fail reports a failure (exit 1), or a crash (exit 4, JSON crashed true) when the message is the
// CRASHED + relaunched text: a crash is its own signal, never a plain failure.
func (c *Ctx) Fail(msg string) int {
	if strings.Contains(msg, crashedMarker) {
		return c.Crashed(msg)
	}
	return c.errOut(ExitFailed, M{"ok": false, "error": msg}, msg)
}

// FailErr reports a failure with err's message.
func (c *Ctx) FailErr(err error) int { return c.Fail(err.Error()) }

// Crashed reports that the game crashed and the console relaunched it (exit 4).
func (c *Ctx) Crashed(msg string) int {
	c.Detail = "CRASHED"
	return c.errOut(ExitCrashed, M{"ok": false, "crashed": true, "error": msg}, msg)
}

// parseIntermixed parses flags that may come before, between or after positional arguments.
func parseIntermixed(fs *flag.FlagSet, args []string) ([]string, error) {
	var pos []string
	for len(args) > 0 {
		if err := fs.Parse(args); err != nil {
			return nil, err
		}
		if args = fs.Args(); len(args) > 0 {
			pos, args = append(pos, args[0]), args[1:]
		}
	}
	return pos, nil
}
