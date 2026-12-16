package main

import (
	"errors"
	"fmt"
	"net"
	"time"
)

// What every console command shares: the seat check, the socket, the hello, the symbol table
// that matches the console's build, and the "console down" answer.

// RequireSeat is the seat check of every command that talks to the console: the seat must be
// held, live, by this --ticket. Otherwise it refuses (exit 2, nothing sent) and says how to take it.
// ok is false when the command must return code.
func (c *Ctx) RequireSeat() (code int, ok bool) {
	if c.Ticket == "" {
		return c.Refuse("no-ticket", "console commands need --ticket N (or env XBX_TICKET) and the seat: xbx --ticket N seat take", nil), false
	}
	env, err := realSeatEnv()
	if err != nil {
		return c.Fail(err.Error()), false
	}
	cur, err := env.Read()
	if err != nil {
		return c.Fail(err.Error()), false
	}
	if cur == nil {
		return c.Refuse("no-seat", fmt.Sprintf("you do not hold the console seat; take it first: xbx --ticket %s seat take", c.Ticket), nil), false
	}
	if why := env.StaleReason(cur); why != "" {
		return c.Refuse("seat-stale", fmt.Sprintf("the seat is stale (%s); take it again: xbx --ticket %s seat take", why, c.Ticket), nil), false
	}
	if cur.Ticket != c.Ticket {
		return c.Refuse("seat-held", fmt.Sprintf("the console seat is held by %q for ticket %s, not %s", cur.Holder, cur.Ticket, c.Ticket),
			map[string]any{"holder": cur.Holder, "ticket": cur.Ticket}), false
	}
	return 0, true
}

// Session is an open xl link for one command.
type Session struct {
	X        *XL
	Deadline time.Time // the command's deadline (--timeout)
	Timeout  time.Duration
	Hello    HelloInfo
	HelloRTT time.Duration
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
func dialXL(bind string, waitBusy bool) (Timings, linkPlan, int, *XL, string, error) {
	t, err := loadTimings()
	if err != nil {
		return nil, linkPlan{}, 0, nil, "", err
	}
	rc, err := loadRTOCfg(t)
	if err != nil {
		return nil, linkPlan{}, 0, nil, "", err
	}
	port, err := t.Int("xl_port")
	if err != nil {
		return nil, linkPlan{}, 0, nil, "", err
	}
	var (
		conn     net.PacketConn
		plan     linkPlan
		uni, bcA *net.UDPAddr
	)
	if linkOverride != nil { // tests: the real client over loopback to the fake console
		if conn, plan, uni, bcA, err = linkOverride(port); err != nil {
			return nil, linkPlan{}, 0, nil, "", err
		}
	} else {
		var refusal string
		if plan, refusal, err = planLink(bind); refusal != "" || err != nil {
			return nil, linkPlan{}, 0, nil, refusal, err
		}
		conn, err = bindUDP(plan.Link.Local, port)
		if waitBusy && errors.Is(err, errPortBusy) {
			in, ierr := t.Ints("port_busy_retries", "port_busy_ms")
			if ierr != nil {
				return nil, linkPlan{}, 0, nil, "", ierr
			}
			// The previous xbx command may still be closing its socket (seen on hardware, back to back): ask again.
			for i := 0; i < in[0] && errors.Is(err, errPortBusy); i++ {
				time.Sleep(time.Duration(in[1]) * time.Millisecond)
				conn, err = bindUDP(plan.Link.Local, port)
			}
			if errors.Is(err, errPortBusy) {
				return nil, linkPlan{}, 0, nil, "port-busy", fmt.Errorf("UDP %d is in use: another xbx command is running (one at a time)", port)
			}
		}
		if err != nil {
			return nil, linkPlan{}, 0, nil, "", err
		}
		uni, bcA = &net.UDPAddr{IP: plan.CIP, Port: port}, &net.UDPAddr{IP: net.IPv4bcast, Port: port}
	}
	return t, plan, port, newXL(conn, plan.CIP, uni, bcA, rc), "", nil
}

// open2 binds UDP 7721 and says hello (the seat was checked by Open). A non-zero code
// means the command must return it (2 refused, 1 failed, 3 console down). Close the session.
func (c *Ctx) open2(bind string) (*Session, int) {
	timeout, err := c.DefaultTimeout()
	if err != nil {
		return nil, c.Fail(err.Error())
	}
	t, plan, port, x, refusal, err := dialXL(bind, true)
	if refusal != "" {
		return nil, c.Refuse(refusal, err.Error(), nil)
	}
	if err != nil {
		return nil, c.Fail(err.Error())
	}
	bc, err := loadBulkCfg(t)
	if err != nil {
		x.Close()
		return nil, c.Fail(err.Error())
	}
	s := &Session{X: x, Timeout: timeout, Deadline: time.Now().Add(timeout), Plan: plan, Timings: t, Bulk: bc, Port: port}
	s.Hello, s.HelloRTT, err = x.Hello(s.Deadline)
	if errors.Is(err, errTimeout) {
		x.Close()
		if v := x.foreignVer.Load(); v != 0 {
			return nil, c.Fail(fmt.Sprintf("the console answers with xl protocol version %d, this xbx speaks %d: deploy a matching dev image", v, xlVer))
		}
		return nil, c.downResult(timeout, plan.Conf.ConsoleIP, fmt.Sprintf("255.255.255.255:%d from %s (%s)", port, plan.Link.Local, plan.Link.Adapter), port)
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

// Fatal turns a client error into an exit code: no reply 3, anything else 1.
func (c *Ctx) Fatal(s *Session, err error) int {
	if errors.Is(err, errTimeout) {
		return c.Down(s, "unicast "+s.Plan.Conf.ConsoleIP)
	}
	return c.Fail(err.Error())
}

// Symbols loads the symbol table of the build the console runs (the tag from its hello): a
// symbol is never resolved against another build's map. A console build without symbol files
// here refuses symbol use.
func (s *Session) Symbols() (*SymTab, error) {
	if s.Hello.Tag == "" {
		return nil, errors.New("the console reported no build tag: symbols cannot be matched")
	}
	t, err := loadSymTab(s.Hello.Tag)
	if err != nil {
		return nil, fmt.Errorf("no symbols for the console's build %q (%v): use raw addresses, or deploy a build whose builds/%s.nm is here (or agent/ftp/default.json names it)", s.Hello.Tag, err, s.Hello.Tag)
	}
	return t, nil
}

// linkOverride is the test seam of Open: when set, the socket and the console addresses come from
// it instead of the adapter plan, so command tests run the real client against a fake console on
// loopback. Never set outside tests.
var linkOverride func(port int) (conn net.PacketConn, plan linkPlan, uni, bc *net.UDPAddr, err error)

// Soon is a fresh deadline of one --timeout from now: each step of a longer command (a chain of
// jobs, a transfer's closing wait) gets its own, instead of sharing the one set at open.
func (s *Session) Soon() time.Time { return time.Now().Add(s.Timeout) }

// errorsIsDown: the error is "no reply" (the console is down), not a refusal by the console.
func errorsIsDown(err error) bool { return errors.Is(err, errTimeout) }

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

func (c *Ctx) withSession(fn func(*Session) int) int {
	s, rc := c.Open()
	if s == nil {
		return rc
	}
	defer s.Close()
	return fn(s)
}
