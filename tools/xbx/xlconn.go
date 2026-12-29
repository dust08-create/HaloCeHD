package main

import (
	"bytes"
	"net"
	"slices"
)

// What every console command shares: the seat check, the socket, the hello, the symbol table
// that matches the console's build, and the "console down" answer.

// RequireSeat is the seat check of every command that talks to the console: the seat must be
// held, live, by this --ticket. Otherwise it refuses (exit 2, nothing sent) and says how to take it.
// ok is false when the command must return code.
func (c *Ctx) RequireSeat() (code int, ok bool) {
	if c.Ticket == "" {
		return c.Refuse("no-ticket", "console commands need --ticket N (or env XBX_TICKET) and the seat: xbx --ticket N seat take"), false
	}
	env, err := realSeatEnv()
	if err != nil {
		return c.FailErr(err), false
	}
	cur, err := env.Read()
	if err != nil {
		return c.FailErr(err), false
	}
	if cur == nil {
		return c.Refuse("no-seat", xsp("you do not hold the console seat; take it first: xbx --ticket %s seat take", c.Ticket)), false
	}
	if why := env.StaleReason(cur); why != "" {
		return c.Refuse("seat-stale", xsp("the seat is stale (%s); take it again: xbx --ticket %s seat take", why, c.Ticket)), false
	}
	if cur.Ticket != c.Ticket {
		return c.Refuse("seat-held", xsp("the console seat is held by %q for ticket %s, not %s", cur.Holder, cur.Ticket, c.Ticket),
			M{"holder": cur.Holder, "ticket": cur.Ticket}), false
	}
	return 0, true
}

// Session is an open xl link for one command.
type Session struct {
	X        *XL
	Deadline xtm // the command's deadline (--timeout)
	Timeout  xdur
	Hello    HelloInfo
	HelloRTT xdur
	Plan     linkPlan
	Timings  Timings
	Bulk     bulkCfg
	Port     int
	// AllowSaves lets Rm delete in the saves folder (#778). Only `rm --delete-saves` sets it.
	AllowSaves bool
	stopSeat   func()
	layout     int8 // 0 not asked, 1 the build has the h720dev folders (#700), 2 it predates them
}

// dialXL loads timings, resolves the console link, binds the UDP socket (retrying port-busy when
// waitBusy is true), and returns an open XL link. If refusal != "", refusal is the refusal code.
func dialXL(bind string, waitBusy bool) (t Timings, plan linkPlan, port int, x *XL, refusal string, err error) {
	defer catch(&err)
	t = try(loadTimings())
	rc := try(loadRTOCfg(t))
	port = try(t.Int("xl_port"))
	var (
		conn     net.PacketConn
		uni, bcA *net.UDPAddr
	)
	if linkOverride != nil { // tests: the real client over loopback to the fake console
		if conn, plan, uni, bcA, err = linkOverride(port); err != nil {
			return
		}
	} else {
		if plan, refusal, err = planLink(bind); refusal != "" || err != nil {
			return
		}
		conn, err = bindUDP(plan.Link.Local, port)
		if waitBusy && xis(err, errPortBusy) {
			in := try(t.Ints("port_busy_retries port_busy_ms"))
			// The previous xbx command may still be closing its socket (seen on hardware, back to back): ask again.
			for i := 0; i < in[0] && xis(err, errPortBusy); i++ {
				xslp(xdur(in[1]) * xms)
				conn, err = bindUDP(plan.Link.Local, port)
			}
			if xis(err, errPortBusy) {
				refusal, err = "port-busy", xef("UDP %d is in use: another xbx command is running (one at a time)", port)
				return
			}
		}
		tryOK(err)
		uni, bcA = &net.UDPAddr{IP: plan.CIP, Port: port}, &net.UDPAddr{IP: net.IPv4bcast, Port: port}
	}
	return t, plan, port, newXL(conn, plan.CIP, uni, bcA, rc), "", nil
}

// open2 binds UDP 7721 and says hello (the seat was checked by Open). A non-zero code
// means the command must return it (2 refused, 1 failed, 3 console down). Close the session.
func (c *Ctx) open2(bind string) (*Session, int) {
	timeout, err := c.DefaultTimeout()
	if err != nil {
		return nil, c.FailErr(err)
	}
	t, plan, port, x, refusal, err := dialXL(bind, true)
	if refusal != "" {
		return nil, c.RefuseErr(refusal, err)
	}
	if err != nil {
		return nil, c.FailErr(err)
	}
	bc, err := loadBulkCfg(t)
	if err != nil {
		x.Close()
		return nil, c.FailErr(err)
	}
	s := &Session{X: x, Timeout: timeout, Deadline: xnow().Add(timeout), Plan: plan, Timings: t, Bulk: bc, Port: port}
	s.Hello, s.HelloRTT, err = x.Hello(s.Deadline)
	if xis(err, errTimeout) {
		x.Close()
		if v := x.foreignVer.Load(); v != 0 {
			return nil, c.Fail(xsp("the console answers with xl protocol version %d, this xbx speaks %d: deploy a matching dev image", v, xlVer))
		}
		return nil, c.downResult(timeout, plan.Conf.ConsoleIP, xsp("255.255.255.255:%d from %s (%s)", port, plan.Link.Local, plan.Link.Adapter), port)
	}
	if err != nil {
		x.Close()
		return nil, c.Fail("hello: " + err.Error())
	}
	return s, 0
}

func (s *Session) Close() {
	if s.stopSeat != nil {
		s.stopSeat()
	}
	s.X.Close()
}

// Down is the answer when a command's own deadline passed without a reply.
func (c *Ctx) Down(s *Session, what string) int {
	c.Detail = "no reply"
	return c.downResult(s.Timeout, s.Plan.Conf.ConsoleIP, what, s.Port)
}

func (c *Ctx) downResult(timeout xdur, consoleIP, dest string, port int) int {
	msg := xsp("no reply from the console in %s (console_ip %s, sent to %s). Check: console on and in the game, same Wi-Fi, firewall rule for inbound UDP %d", timeout, consoleIP, dest, port)
	return c.errOut(ExitDown, M{"ok": false, "console_down": true, "message": msg}, msg)
}

func ms(d xdur) float64 { return float64(d) / float64(xms) }

func pct(sorted xfl, p float64) float64 {
	if len(sorted) == 0 {
		return 0
	}
	return sorted[int(float64(len(sorted)-1)*p/100+0.5)]
}

func sampleStats(vals xfl) (mn, avg, p50, p90, p99, mx float64) {
	if len(vals) == 0 {
		return
	}
	s := slices.Clone(vals)
	xsort(s)
	sum := 0.0
	for _, v := range s {
		sum += v
	}
	return s[0], sum / float64(len(s)), pct(s, 50), pct(s, 90), pct(s, 99), s[len(s)-1]
}

func cstr(b xbs) string {
	if i := bytes.IndexByte(b, 0); i >= 0 {
		b = b[:i]
	}
	return string(b)
}

// Fatal turns a client error into an exit code: no reply 3, anything else 1.
func (c *Ctx) Fatal(s *Session, err error) int {
	if xis(err, errTimeout) {
		return c.Down(s, "unicast "+s.Plan.Conf.ConsoleIP)
	}
	return c.FailErr(err)
}

// Symbols loads the symbol table of the build the console runs (the tag from its hello): a
// symbol is never resolved against another build's map. A console build without symbol files
// here refuses symbol use.
func (s *Session) Symbols() (*SymTab, error) {
	if s.Hello.Tag == "" {
		return nil, xef("the console reported no build tag: symbols cannot be matched")
	}
	t, err := loadSymTab(s.Hello.Tag)
	if err != nil {
		return nil, xef("no symbols for the console's build %q (%v): use raw addresses, or deploy a build whose builds/%s.nm is here (or agent/ftp/default.json names it)", s.Hello.Tag, err, s.Hello.Tag)
	}
	return t, nil
}

// linkOverride is the test seam of Open: when set, the socket and the console addresses come from
// it instead of the adapter plan, so command tests run the real client against a fake console on
// loopback. Never set outside tests.
var linkOverride func(port int) (conn net.PacketConn, plan linkPlan, uni, bc *net.UDPAddr, err error)

// Soon is a fresh deadline of one --timeout from now: each step of a longer command (a chain of
// jobs, a transfer's closing wait) gets its own, instead of sharing the one set at open.
func (s *Session) Soon() xtm                             { return xnow().Add(s.Timeout) }
func (s *Session) status() (StatusInfo, xlResult, error) { return s.X.Status(s.Soon()) }
func (s *Session) pull(si StreamInfo, a int, b uint32) (PullRes, error) {
	return s.X.Pull(si, a, b, s.Soon())
}
func (s *Session) queue(es []qEntry) (QueueAck, error)      { return s.X.Queue(es, s.Soon()) }
func (s *Session) peek1(a uint32, n int) (xbs, bool, error) { return s.X.peek1(a, n, s.Soon()) }
func (s *Session) poke1(a uint32, d xbs, tag string) error  { return s.X.poke1(a, d, tag, s.Soon()) }
func (s *Session) pokeU32(a, v uint32, tag string) error    { return s.poke1(a, appendU32(nil, v), tag) }
func (s *Session) peekU32(a uint32) (uint32, bool, error) {
	b, ok, err := s.peek1(a, 4)
	if err != nil || !ok || len(b) != 4 {
		return 0, false, err
	}
	return le32(b, 0), true, nil
}

// errorsIsDown: the error is "no reply" (the console is down), not a refusal by the console.
func errorsIsDown(err error) bool { return xis(err, errTimeout) }

// Open checks the seat (and renews it: each command refreshes the lock, a long one keeps doing so
// until Close), binds UDP 7721 on the console's adapter and says hello. A non-zero code means the
// command must return it (2 refused, 1 failed, 3 console down). Close the session.
func (c *Ctx) Open() (*Session, int) {
	if code, ok := c.RequireSeat(); !ok {
		return nil, code
	}
	stop := c.keepSeat()
	s, code := c.open2(c.Bind)
	if s == nil {
		stop()
		return nil, code
	}
	s.stopSeat = stop
	c.noteBoot(s)
	return s, 0
}

func (c *Ctx) withSession(fn func(*Session) int) (rc int) {
	s, rc := c.Open()
	if s == nil {
		return rc
	}
	defer s.Close()
	defer func() {
		if r := recover(); r != nil {
			if b, ok := r.(bailSess); ok {
				rc = c.Fatal(s, b.err)
				return
			}
			panic(r)
		}
	}()
	return fn(s)
}
