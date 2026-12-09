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
	Port     int
}

// Open checks the seat, binds UDP 7721 on the console's adapter and says hello. A non-zero code
// means the command must return it (2 refused, 1 failed, 3 console down). Close the session.
func (c *Ctx) Open(bind string) (*Session, int) {
	if code, ok := c.RequireSeat(); !ok {
		return nil, code
	}
	t, err := loadTimings()
	if err != nil {
		return nil, c.Fail(err.Error())
	}
	timeout, err := c.DefaultTimeout()
	if err != nil {
		return nil, c.Fail(err.Error())
	}
	rc, err := loadRTOCfg(t)
	if err != nil {
		return nil, c.Fail(err.Error())
	}
	port, err := t.Int("xl_port")
	if err != nil {
		return nil, c.Fail(err.Error())
	}
	plan, refusal, err := planLink(bind)
	if refusal != "" {
		return nil, c.Refuse(refusal, err.Error(), nil)
	}
	if err != nil {
		return nil, c.Fail(err.Error())
	}
	conn, err := bindUDP(plan.Link.Local, port)
	// The previous xbx command may still be closing its socket (seen on hardware, back to back): ask again for 1 s.
	for i := 0; i < 10 && errors.Is(err, errPortBusy); i++ {
		time.Sleep(100 * time.Millisecond)
		conn, err = bindUDP(plan.Link.Local, port)
	}
	if errors.Is(err, errPortBusy) {
		return nil, c.Refuse("port-busy", fmt.Sprintf("UDP %d is in use: another xbx command is running (one at a time)", port), nil)
	}
	if err != nil {
		return nil, c.Fail(err.Error())
	}
	x := newXL(conn, plan.CIP, &net.UDPAddr{IP: plan.CIP, Port: port}, &net.UDPAddr{IP: net.IPv4bcast, Port: port}, rc)
	s := &Session{X: x, Timeout: timeout, Deadline: time.Now().Add(timeout), Plan: plan, Timings: t, Port: port}
	s.Hello, s.HelloRTT, err = x.Hello(s.Deadline)
	if errors.Is(err, errTimeout) {
		x.Close()
		return nil, c.downResult(timeout, plan.Conf.ConsoleIP, fmt.Sprintf("255.255.255.255:%d from %s (%s)", port, plan.Link.Local, plan.Link.Adapter), port)
	}
	if err != nil {
		x.Close()
		return nil, c.Fail("hello: " + err.Error())
	}
	return s, 0
}

func (s *Session) Close() { s.X.Close() }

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
		return nil, fmt.Errorf("no symbols for the console's build %q (%v): use raw addresses, or deploy a build whose builds/%s.nm is here", s.Hello.Tag, err, s.Hello.Tag)
	}
	return t, nil
}
