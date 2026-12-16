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

// Exit codes (the contract every command keeps).
const (
	ExitOK      = 0 // done
	ExitFailed  = 1 // tried and failed
	ExitRefused = 2 // refused, nothing was sent to the console
	ExitDown    = 3 // the console did not answer
	ExitCrashed = 4 // the game crashed and the console relaunched it while xbx was waiting (JSON: crashed true)
)

// Ctx is what a command gets from the dispatcher.
type Ctx struct {
	Ticket   string
	JSON     bool
	Timeout  time.Duration // 0 = not given: use DefaultTimeout()
	Bind     string        // --bind IP: the PC adapter address (global flag); "" = config.json bind, else the adapter on the console subnet
	Out      io.Writer
	Err      io.Writer
	Detail   string // set by the command: one short phrase for the log line
	BootNote string // set when the console restarted since xbx last looked
}

// Cmd is one command: one file registers one of these from init().
type Cmd struct {
	Name  string // "seat take"
	Short string // one complete short phrase for the `xbx help` screen (no truncation anywhere)
	Usage string // "xbx seat take [flags]"
	Help  string // what it does, arguments, an example, exit codes
	// Setup registers the command's own flags on fs and returns the run function.
	// pos are the non-flag arguments. The return value is the exit code.
	Setup func(fs *flag.FlagSet) func(c *Ctx, pos []string) int
	Run   func(c *Ctx, pos []string) int
	// Removed: set by register for the names in removedCmds; main refuses the command before it runs.
	Removed bool
}

var registry = map[string]*Cmd{}

// removedCmds are the commands whose console side was removed in #733 (D-proc-224 / 225 / 226: the
// watchdog, the boot guard, the crash records and logs, the kernel-stop hooks, the quick-reboot launch):
// they refuse with removedMsg and send nothing. The owner puts the .xbe files on the console by FTP
// until a redesign. Only stubs of them remain (removed.go; the code went in #803).
var removedCmds = map[string]bool{
	"deploy": true, "good show": true, "good set": true,
	"crash ls": true, "crash pull": true, "crash decode": true, "crash mem": true, "crash bt": true, "crash rings": true,
	"bundle ls": true, "bundle pull": true, "bundle replay": true,
	"recover status": true, "recover resume": true, "recover dump": true,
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
	var out bytes.Buffer
	out.Write(bytes.TrimRight(b[:len(b)-1], " \t\r\n"))
	if !bytes.HasSuffix(out.Bytes(), []byte("{")) {
		out.WriteByte(',')
	}
	out.WriteString(`"boot_note":`)
	out.Write(nb)
	out.WriteByte('}')
	return out.Bytes()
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
		b = withBootNote(b, c.BootNote)
		var ind bytes.Buffer
		if json.Indent(&ind, b, "", "  ") != nil {
			ind.Reset()
			ind.Write(b)
		}
		fmt.Fprintf(c.Out, "%s\n", ind.Bytes())
		return
	}
	fmt.Fprint(c.Out, text)
	if !strings.HasSuffix(text, "\n") {
		fmt.Fprintln(c.Out)
	}
}

// Refuse reports a refusal (exit 2: nothing was sent).
func (c *Ctx) Refuse(code, msg string, extra map[string]any) int {
	if c.JSON {
		m := map[string]any{"ok": false, "refused": code, "message": msg}
		for k, v := range extra {
			m[k] = v
		}
		c.Emit(m, "")
	} else {
		fmt.Fprintf(c.Err, "xbx: refused (%s): %s\n", code, msg)
	}
	return ExitRefused
}

// RefuseErr reports a refusal with err's message.
func (c *Ctx) RefuseErr(code string, err error) int { return c.Refuse(code, err.Error(), nil) }

// Fail reports a failure (exit 1), or a crash (exit 4, JSON crashed true) when the message is the
// CRASHED + relaunched text: a crash is its own signal, never a plain failure.
func (c *Ctx) Fail(msg string) int {
	if strings.Contains(msg, crashedMarker) {
		return c.Crashed(msg)
	}
	if c.JSON {
		c.Emit(map[string]any{"ok": false, "error": msg}, "")
	} else {
		fmt.Fprintf(c.Err, "xbx: %s\n", msg)
	}
	return ExitFailed
}

// FailErr reports a failure with err's message.
func (c *Ctx) FailErr(err error) int { return c.Fail(err.Error()) }

// Crashed reports that the game crashed and the console relaunched it (exit 4).
func (c *Ctx) Crashed(msg string) int {
	c.Detail = "CRASHED"
	if c.JSON {
		c.Emit(map[string]any{"ok": false, "crashed": true, "error": msg}, "")
	} else {
		fmt.Fprintf(c.Err, "xbx: %s\n", msg)
	}
	return ExitCrashed
}

// parseIntermixed parses flags that may come before, between or after positional arguments.
func parseIntermixed(fs *flag.FlagSet, args []string) ([]string, error) {
	var pos []string
	for {
		if err := fs.Parse(args); err != nil {
			return nil, err
		}
		args = fs.Args()
		if len(args) == 0 {
			return pos, nil
		}
		pos = append(pos, args[0])
		args = args[1:]
	}
}