package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"io"
	"maps"
	"slices"
	"strings"
)

// Shared command/JSON type aliases.
type (
	M    = map[string]any
	xfs  = *flag.FlagSet
	xrun = func(*Ctx, xss) int
	xsb  = strings.Builder
)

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
	Timeout  xdur
	Bind     string
	Out, Err io.Writer
	// Detail is set by the command (one short phrase for the log line); BootNote is set
	// when the console restarted since xbx last looked.
	Detail, BootNote string
}

// Cmd is one command: one file registers one of these from init().
type Cmd struct {
	// Name "seat take"; Short one complete short phrase for the `xbx help` screen (no
	// truncation anywhere); Usage "xbx seat take [flags]"; Help what it does, arguments, an
	// example, exit codes.
	Name, Short, Usage, Help string
	// Setup registers the command's own flags on fs and returns the run function.
	// pos are the non-flag arguments. The return value is the exit code.
	Setup func(fs xfs) xrun
	Run   xrun
}

var registry = map[string]*Cmd{}

func setOf(words ...string) xmb {
	m := xmb{}
	for _, w := range words {
		for _, s := range xfields(w) {
			m[s] = true
		}
	}
	return m
}

type (
	bailFail struct{ err error }
	bailSess struct{ err error }
	bailRef  struct{ code, msg string }
	tryErr   struct{ err error }
)

func catch(err *error) {
	if r := recover(); r != nil {
		if e, ok := r.(tryErr); ok {
			*err = e.err
			return
		}
		panic(r)
	}
}
func try[T any](v T, err error) T {
	if err != nil {
		panic(tryErr{err})
	}
	return v
}
func try2[T, U any](a T, b U, err error) (T, U) {
	if err != nil {
		panic(tryErr{err})
	}
	return a, b
}
func tryOK(err error) {
	if err != nil {
		panic(tryErr{err})
	}
}
func bail(f string, a ...any) { panic(tryErr{xef(f, a...)}) }

func wrapBail(fn xrun) xrun {
	if fn == nil {
		return nil
	}
	return func(c *Ctx, pos xss) (rc int) {
		defer func() {
			if r := recover(); r != nil {
				switch b := r.(type) {
				case bailFail:
					rc = c.FailErr(b.err)
				case bailRef:
					rc = c.Refuse(b.code, b.msg)
				default:
					panic(r)
				}
			}
		}()
		return fn(c, pos)
	}
}

func mustROK(code string, err error) {
	if err != nil {
		panic(bailRef{code, err.Error()})
	}
}

func must[T any](v T, err error) T {
	if err != nil {
		panic(bailFail{err})
	}
	return v
}
func must2[T, U any](a T, b U, err error) (T, U) {
	if err != nil {
		panic(bailFail{err})
	}
	return a, b
}
func mustS[T any](v T, err error) T {
	if err != nil {
		panic(bailSess{err})
	}
	return v
}
func mustS2[T, U any](a T, b U, err error) (T, U) {
	if err != nil {
		panic(bailSess{err})
	}
	return a, b
}
func mustOK(err error) {
	if err != nil {
		panic(bailFail{err})
	}
}
func mustSOK(err error) {
	if err != nil {
		panic(bailSess{err})
	}
}

func (c *Ctx) use(msg string) int              { return c.Refuse("usage", msg) }
func xhas[S ~[]E, E comparable](s S, v E) bool { return slices.Contains(s, v) }
func xsort[S ~[]E, E interface {
	~int | ~uint32 | ~float64 | ~string
}](s S) {
	slices.Sort(s)
}

func register(c *Cmd) {
	if registry[c.Name] != nil {
		panic("xbx: command registered twice: " + c.Name)
	}
	c.Run = wrapBail(c.Run)
	if setup := c.Setup; setup != nil {
		c.Setup = func(fs xfs) xrun { return wrapBail(setup(fs)) }
	}
	registry[c.Name] = c
}

func regS(name, short, usage, help string, setup func(xfs) xrun) {
	register(&Cmd{name, short, usage, help, setup, nil})
}
func regR(name, short, usage, help string, run xrun) {
	register(&Cmd{name, short, usage, help, nil, run})
}

func sortedNames() xss { return slices.Sorted(maps.Keys(registry)) }

// Printf writes to the command's stdout.
func (c *Ctx) Printf(format string, a ...any) { xfp(c.Out, format, a...) }

// Errorf writes to stderr.
func (c *Ctx) Errorf(format string, a ...any) { xfp(c.Err, format, a...) }

func (c *Ctx) needSyms(s *Session, specs ...string) (symLookup, int) {
	sym, err := s.symsFor(specs...)
	if err != nil {
		return nil, c.RefuseErr("no-symbols", err)
	}
	return sym, 0
}

// withBootNote adds "boot_note" to a JSON object (every --json result carries it when the console
// restarted since xbx last looked; a non-object value is left alone).
func withBootNote(b xbs, note string) xbs {
	if note == "" || len(b) < 2 || b[0] != '{' {
		return b
	}
	nb, _ := xjm(note)
	out := xtrr(string(b[:len(b)-1]), " \t\r\n")
	if !xsuf(out, "{") {
		out += ","
	}
	return xbs(out + `"boot_note":` + string(nb) + "}")
}

// Emit prints v as one JSON object with --json, else the text. The JSON carries boot_note when the
// console restarted since xbx last looked.
func (c *Ctx) Emit(v any, text string) {
	if c.JSON {
		b, err := xjm(v)
		if err != nil {
			c.Errorf("xbx: json: %v\n", err)
			return
		}
		var ind bytes.Buffer
		if json.Indent(&ind, withBootNote(b, c.BootNote), "", "  ") == nil {
			b = ind.Bytes()
		}
		text = string(b)
	}
	xfp(c.Out, "%s\n", xtsuf(text, "\n"))
}

func (c *Ctx) errOut(code int, m M, msg string) int {
	if c.JSON {
		c.Emit(m, "")
	} else {
		c.Errorf("xbx: %s\n", msg)
	}
	return code
}

func (c *Ctx) emitXfer(n int, skipped xss, st xferStats, m M, b *xsb) int {
	c.Detail = xsp("%d files %.2fMB/s skipped=%d", n, st.MBps(), len(skipped))
	m["ok"], m["skipped"], m["bytes"] = true, skipped, st.Bytes
	if n > 0 {
		m["transfer"] = st.json()
	}
	c.Emit(m, b.String())
	return ExitOK
}

func (c *Ctx) okE(v any, text string) int {
	c.Emit(v, text)
	return ExitOK
}
func (c *Ctx) ok(m M, text string) int {
	m["ok"] = true
	return c.okE(m, text)
}

// Refuse reports a refusal (exit 2: nothing was sent).
func (c *Ctx) Refuse(code, msg string, extra ...M) int {
	m := M{"ok": false, "refused": code, "message": msg}
	for _, e := range extra {
		maps.Copy(m, e)
	}
	return c.errOut(ExitRefused, m, "refused ("+code+"): "+msg)
}

// RefuseErr reports a refusal with err's message.
func (c *Ctx) RefuseErr(code string, err error) int { return c.Refuse(code, err.Error()) }

// Fail reports a failure (exit 1), or a crash (exit 4, JSON crashed true) when the message is the
// CRASHED + relaunched text: a crash is its own signal, never a plain failure.
func (c *Ctx) Fail(msg string) int {
	if xcon(msg, crashedMarker) {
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
func parseIntermixed(fs xfs, args xss) (xss, error) {
	var pos xss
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
