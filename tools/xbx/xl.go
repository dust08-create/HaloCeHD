package main

import (
	"bytes"
	"encoding/binary"
	"errors"
	"fmt"
	"maps"
	"math/rand"
	"net"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// Token-trim aliases for the tools/code meter, shared across the xbx package files.
var (
	xef    = fmt.Errorf
	xsp    = fmt.Sprintf
	xfp    = fmt.Fprintf
	xsplit = strings.Split
	xcut   = strings.Cut
	xtrim  = strings.TrimSpace
	xlow   = strings.ToLower
	xjoin  = strings.Join
	xpre   = strings.HasPrefix
	xsuf   = strings.HasSuffix
	xtpre  = strings.TrimPrefix
	xtsuf  = strings.TrimSuffix
	xnow   = time.Now
	xslp   = time.Sleep
	xms    = time.Millisecond
	xsec   = time.Second
	xsince = time.Since
	xis    = errors.Is
	xrm    = os.Remove
	xrn    = os.Rename
	xmk    = os.MkdirAll
	xfj    = filepath.Join
	xfb    = filepath.Base
	xrall  = strings.ReplaceAll
	xpu    = strconv.ParseUint
	xtrr   = strings.TrimRight
)

type (
	xbs  = []byte
	xtm  = time.Time
	xdur = time.Duration
	xus  = []uint32
	xss  = []string
	xpr  = []PeekReq
	xpw  = []PokeReq
	xps  = []PeekRes
	xmb  = map[string]bool
)

// PC client of the console's xl link (src/dev/xl/xl.c, UDP 7721). Datagram: 16-byte header
// {"XLNK", u8 version, u8 op, u16 flags, u32 session, u32 sequence} + up to 1400 B payload, LE.
// A reply echoes op/session/sequence with flags bit 0 set; payload starts with u32 status (0=ok).
// The console keeps the last 32 small replies per session, so a resent sequence replays the stored
// reply, never re-executes: pick a sequence, send, resend on the timer until reply or deadline.

const (
	xlHdr  = 16
	xlMaxP = 1400
	xlVer  = 1

	// Hello is the one op known by number; it carries every other op's name -> number table.
	opHello = 1

	xlENoSess = 0x10
	xlEBad    = 0x11
	xlEOp     = 0x12
	xlEBig    = 0x20

	xlMaxEntries = 64 // entries per peek / poke datagram (console limit)
)

var errTimeout = xef("no reply before the deadline")

// rtoCfg: link tunables (data/timings.tsv): resend timer (smoothed RTT + K*variance, clamped
// [Min, Max]), longest peek piece, re-hello limit.
type rtoCfg struct {
	Init, Min, Max xdur
	// MaxPiece: one peek piece (longer ranges split); Rehello: "no session" replies retried.
	K, MaxPiece, Rehello int
}

func loadRTOCfg(t Timings) (cfg rtoCfg, err error) {
	v, err := t.Ints(strings.Fields("xl_rto_init_ms xl_rto_min_ms xl_rto_max_ms xl_rto_var_k xl_max_piece xl_rehello_max")...)
	if err != nil {
		return
	}
	ms := func(i int) xdur { return xdur(v[i]) * xms }
	return rtoCfg{ms(0), ms(1), ms(2), v[3], v[4], v[5]}, nil
}

// rttEst: smoothed RTT estimator (RFC 6298), concurrent-safe. Karn's rule: a reply after a
// resend gives no sample, and boff (the backed-off timer) stays until a first-send reply samples.
type rttEst struct {
	sync.Mutex
	cfg              rtoCfg
	srtt, rvar, boff xdur // boff: the backed-off timer, 0 = none
	have             bool
	samples          int
}

func (e *rttEst) backoff(rto xdur) {
	e.Lock()
	e.boff = max(e.boff, rto)
	e.Unlock()
}

func (e *rttEst) sample(r xdur) {
	e.Lock()
	if !e.have {
		e.srtt, e.rvar, e.have = r, r/2, true
	} else {
		e.rvar = (3*e.rvar + max(e.srtt-r, r-e.srtt)) / 4
		e.srtt = (7*e.srtt + r) / 8
	}
	e.samples++
	e.boff = 0 // a clean exchange: the backoff of Karn's rule ends
	e.Unlock()
}

func (e *rttEst) RTO() xdur {
	e.Lock()
	defer e.Unlock()
	base := e.cfg.Init
	if e.have {
		base = e.srtt + xdur(e.cfg.K)*e.rvar
	}
	return max(e.cfg.Min, min(max(base, e.boff), e.cfg.Max))
}

type xlReply struct {
	payload xbs
	at      xtm
}

type xlWait struct {
	op byte
	ch chan xlReply
}

type xlResult struct {
	Payload xbs  // after the header; the first 4 bytes are the status
	RTT     xdur // first send to reply
	Resends int
	Op      byte // the op that was called
}

// XL is one session with the console. Do and Call are safe for concurrent use.
type XL struct {
	conn    net.PacketConn
	cip     net.IP
	uni, bc *net.UDPAddr
	session uint32
	seq     atomic.Uint32
	est     rttEst
	unicast atomic.Bool
	done    chan struct{}

	mu, helloMu sync.Mutex
	pending     map[uint32]*xlWait
	Info        HelloInfo
	ops         atomic.Pointer[map[string]byte] // op name -> number, from the last hello

	sink       atomic.Pointer[bulkSink] // the one bulk transfer that takes the get data datagrams
	foreignVer atomic.Uint32            // a reply seen with another protocol version (0 = none)

	Sent, Resent atomic.Int64 // datagrams sent, of which resends
}

// op resolves name in the hello's table; the client never assumes a number.
func (x *XL) op(name string) (byte, error) {
	m := x.ops.Load()
	if m == nil {
		return 0, xef("no hello yet: the op table is unknown")
	}
	if n, ok := (*m)[name]; ok {
		return n, nil
	}
	return 0, xef("this console build (%q) has no %q op (it has: %s): deploy a newer dev image", x.Info.Tag, name, strings.Join(slices.Sorted(maps.Keys(*m)), ", "))
}

func (x *XL) callCheck(name string, payload xbs, deadline xtm) (res xlResult, p xbs, err error) {
	res, err = x.callNamed(name, payload, deadline)
	if err == nil {
		p, err = check(res.Op, res)
	}
	return
}

func (x *XL) callNamed(name string, payload xbs, deadline xtm) (xlResult, error) {
	op, err := x.op(name)
	if err != nil {
		return xlResult{}, err
	}
	return x.Call(op, payload, deadline)
}

// newXL starts the receive dispatcher. uni: console_ip:7721; bc: 255.255.255.255:7721.
func newXL(conn net.PacketConn, cip net.IP, uni, bc *net.UDPAddr, cfg rtoCfg) *XL {
	x := &XL{conn: conn, cip: cip, uni: uni, bc: bc, session: rand.Uint32() | 1,
		est: rttEst{cfg: cfg}, done: make(chan struct{}), pending: map[uint32]*xlWait{}}
	rxc := startRx(conn)
	go func() {
		for {
			select {
			case p := <-rxc:
				x.handle(p)
			case <-x.done:
				return
			}
		}
	}()
	return x
}

func (x *XL) Close() {
	select {
	case <-x.done:
	default:
		close(x.done)
	}
	x.conn.Close()
}

func (x *XL) RTO() xdur { return x.est.RTO() }

func (x *XL) handle(p rxPkt) {
	d := p.data
	if len(d) < xlHdr || le32(d, 0) != 0x4b4e4c58 || le16(d, 6)&1 == 0 || !acceptSource(p.from, x.cip) { // "XLNK"
		return
	}
	if d[4] != xlVer {
		x.foreignVer.Store(uint32(d[4]))
		return
	}
	if le32(d, 8) != x.session {
		return
	}
	if s := x.sink.Load(); s != nil && (d[5] == s.dataOp || d[5] == s.reqOp) {
		s.put(bulkPkt{op: d[5], p: d[xlHdr:], at: p.at})
		return
	}
	x.mu.Lock()
	w := x.pending[le32(d, 12)]
	x.mu.Unlock()
	if w != nil && w.op == d[5] { // else a reply to a command that is done (a duplicate) or not ours
		select {
		case w.ch <- xlReply{d[xlHdr:], p.at}:
		default:
		}
	}
}

func buildPkt(op byte, session, seq uint32, payload xbs) xbs {
	var b xbs
	return append(appendU32(append(append(b, "XLNK"...), xlVer, op, 0, 0), session, seq), payload...)
}

// send: broadcast until the console answers (no ARP yet) and alongside resends (stale ARP).
func (x *XL) send(pkt xbs, attempt int, bcast bool) {
	useBC := bcast || !x.unicast.Load()
	if !useBC {
		x.conn.WriteTo(pkt, x.uni)
	}
	if useBC || attempt >= 1 { // broadcast before unicast works, and alongside resends
		x.conn.WriteTo(pkt, x.bc)
	}
	x.Sent.Add(1)
	if attempt >= 1 {
		x.Resent.Add(1)
	}
}

// Do resends the same datagram on the timer until a reply or the deadline (errTimeout).
func (x *XL) Do(op byte, payload xbs, deadline xtm, bcast bool) (xlResult, error) {
	if len(payload) > xlMaxP {
		return xlResult{}, xef("payload %d bytes is over the %d limit", len(payload), xlMaxP)
	}
	seq := x.seq.Add(1)
	w := &xlWait{op, make(chan xlReply, 1)}
	x.mu.Lock()
	x.pending[seq] = w
	x.mu.Unlock()
	defer func() { x.mu.Lock(); delete(x.pending, seq); x.mu.Unlock() }()
	pkt := buildPkt(op, x.session, seq, payload)
	first := xnow()
	rto := x.est.RTO()
	for attempt := 0; ; attempt++ {
		x.send(pkt, attempt, bcast)
		wait := min(rto, time.Until(deadline))
		if wait <= 0 {
			return xlResult{Resends: attempt}, errTimeout
		}
		t := time.NewTimer(wait)
		select {
		case r := <-w.ch:
			t.Stop()
			rtt := r.at.Sub(first)
			if attempt == 0 { // a reply after a resend is ambiguous (Karn): no sample
				x.est.sample(rtt)
			}
			return xlResult{r.payload, rtt, attempt, op}, nil
		case <-t.C:
		case <-x.done:
			t.Stop()
			return xlResult{Resends: attempt}, net.ErrClosed
		}
		rto = min(rto*2, x.est.cfg.Max)
		x.est.backoff(rto) // Karn: the next command starts from this timer until a clean exchange samples again
		if !xnow().Before(deadline) {
			return xlResult{Resends: attempt + 1}, errTimeout
		}
	}
}

// Call is Do plus session recovery: "no session" triggers a new hello and a retry.
func (x *XL) Call(op byte, payload xbs, deadline xtm) (res xlResult, err error) {
	for tries := 0; ; tries++ {
		res, err = x.Do(op, payload, deadline, false)
		if err != nil || len(res.Payload) < 4 || le32(res.Payload, 0) != xlENoSess || tries >= x.est.cfg.Rehello {
			return
		}
		if _, _, err = x.Hello(deadline); err != nil {
			return
		}
	}
}

type xlError struct {
	Op   byte
	Code uint32
}

func (e *xlError) Error() string {
	n := ""
	if e.Code == xlEBig {
		n = "reply would not fit one datagram"
	} else if i := int(e.Code - xlENoSess); i >= 0 && i < 3 {
		n = xsplit("no session (hello first)|malformed request|unknown op", "|")[i]
	}
	if n == "" {
		n = xsp("status %#x", e.Code)
	}
	return xsp("console refused op %d: %s", e.Op, n)
}

func check(op byte, res xlResult) (xbs, error) {
	p := res.Payload
	if len(p) < 4 {
		return nil, xef("op %d: reply of %d bytes has no status", op, len(p))
	}
	if st := le32(p, 0); st != 0 {
		return nil, &xlError{op, st}
	}
	return p, nil
}

var le = binary.LittleEndian

func le32(b xbs, o int) uint32 { return le.Uint32(b[o:]) }
func le16(b xbs, o int) uint16 { return le.Uint16(b[o:]) }
func appendU32(b xbs, vs ...uint32) xbs {
	for _, v := range vs {
		b = le.AppendUint32(b, v)
	}
	return b
}

func (x *XL) peek1(addr uint32, n int, deadline xtm) (xbs, bool, error) {
	r, err := x.Peek(xpr{{addr, n}}, deadline)
	if err != nil || len(r) != 1 || r[0].Status != 0 || len(r[0].Data) < n {
		return nil, false, err
	}
	return r[0].Data, true, nil
}

func (x *XL) peekMust(addr uint32, n int, dl xtm, what string) (xbs, error) {
	b, ok, err := x.peek1(addr, n, dl)
	if err == nil && !ok {
		err = xef("%s", what)
	}
	return b, err
}

func (x *XL) peekU32s(addrs xus, deadline xtm) (xus, int, error) {
	var reqs xpr
	for _, a := range addrs {
		reqs = append(reqs, PeekReq{a, 4})
	}
	reps, err := x.Peek(reqs, deadline)
	if err != nil {
		return nil, -1, err
	}
	if len(reps) != len(addrs) {
		return nil, 0, nil
	}
	var out xus
	for i, r := range reps {
		if r.Status != 0 || len(r.Data) < 4 {
			return nil, i, nil
		}
		out = append(out, le32(r.Data, 0))
	}
	return out, -1, nil
}

type OpName struct {
	Op   int    `json:"op"`
	Name string `json:"name"`
}

type Range struct {
	Lo uint32 `json:"lo"`
	Hi uint32 `json:"hi"`
}

type HelloInfo struct {
	Boot   uint32   `json:"boot_id"`
	Proto  uint16   `json:"proto"`
	MaxP   uint16   `json:"max_payload"`
	TscUS  uint32   `json:"tsc_per_us"`
	MyIP   string   `json:"console_ip"`
	Caps   uint32   `json:"caps"`
	Tag    string   `json:"build_tag"`
	Ops    []OpName `json:"ops"`
	RO     []Range  `json:"read_only"`
	BulkBS int      `json:"bulk_block"` // bytes per bulk block (0: the console has no bulk path)
	BulkRB int      `json:"bulk_ring"`  // blocks in the console's transfer ring
}

func parseHello(p xbs) (HelloInfo, error) {
	lp := len(p)
	if lp < 50 {
		return HelloInfo{}, xef("hello reply of %d bytes is too short", lp)
	}
	h := HelloInfo{Boot: le32(p, 4), Proto: le16(p, 8), MaxP: le16(p, 10), TscUS: le32(p, 12),
		MyIP: net.IP(p[16:20]).String(), Caps: le32(p, 20), Tag: cstr(p[24:48])}
	n, o := int(le16(p, 48)), 50
	for i := 0; i < n && o < lp; i++ {
		e := bytes.IndexByte(p[o+1:], 0)
		if e < 0 {
			e = lp - o - 1
		}
		h.Ops = append(h.Ops, OpName{int(p[o]), string(p[o+1 : o+1+e])})
		o += e + 2
	}
	if o+2 <= lp {
		nr := int(le16(p, o))
		o += 2
		for i := 0; i < nr && o+8 <= lp; i++ {
			h.RO = append(h.RO, Range{le32(p, o), le32(p, o+4)})
			o += 8
		}
		if o+4 <= lp { // the bulk geometry follows the ranges (#629)
			h.BulkBS, h.BulkRB = int(le16(p, o)), int(le16(p, o+2))
		}
	}
	return h, nil
}

// Hello opens/renews the session, always by broadcast (no ARP before the console announces
// itself; after it answers, the PC switches to unicast).
func (x *XL) Hello(deadline xtm) (h HelloInfo, rtt xdur, err error) {
	x.helloMu.Lock()
	defer x.helloMu.Unlock()
	res, err := x.Do(opHello, x.cip.To4(), deadline, true)
	rtt = res.RTT
	var p xbs
	if err == nil {
		p, err = check(opHello, res)
	}
	if err != nil {
		return
	}
	h, err = parseHello(p)
	if err == nil && h.Proto != xlVer {
		err = xef("the console speaks xl protocol %d, this xbx speaks %d: deploy a matching dev image (or use the xbx that matches it)", h.Proto, xlVer)
	}
	if err != nil {
		return
	}
	tbl := map[string]byte{}
	for _, o := range h.Ops {
		tbl[o.Name] = byte(o.Op)
	}
	x.ops.Store(&tbl)
	x.Info = h
	x.unicast.Store(true)
	return
}

type StatusInfo struct {
	Presents uint32 `json:"presents"`
	Ticks    uint32 `json:"ticks"`
	Frame    uint32 `json:"frame"`
	NetUp    uint32 `json:"netup"`
	Boot     uint32 `json:"boot_id"`
	Map      string `json:"map"`
	Rx       uint32 `json:"rx"`
	Tx       uint32 `json:"tx"`
	Replay   uint32 `json:"replay"`
	BadSum   uint32 `json:"badsum"`
	BadReq   uint32 `json:"badreq"`
	TxDrop   uint32 `json:"txdrop"`
	Arps     uint32 `json:"arps"`
	Hellos   uint32 `json:"hellos"`
	BC       uint32 `json:"bc"`
	NoSess   uint32 `json:"nosess"`
}

func parseStatus(p xbs) (s StatusInfo, err error) {
	if len(p) < 96 {
		return s, xef("status reply of %d bytes is too short (want 96)", len(p))
	}
	v := reflect.ValueOf(&s).Elem()
	for i := range v.NumField() {
		f := v.Field(i)
		if f.Kind() == reflect.String {
			f.SetString(cstr(p[24:56]))
			continue
		}
		off := 4 + 4*i
		if i > 5 {
			off += 28
		}
		f.SetUint(uint64(le32(p, off)))
	}
	return
}

// field gives a status field by name (JSON tag names; boot = boot_id); map is the string one.
func (s StatusInfo) field(name string) (uint32, string, bool, bool) {
	if name == "boot" {
		name = "boot_id"
	}
	v := reflect.ValueOf(s)
	for i, n := range xsplit("presents|ticks|frame|netup|boot_id|map|rx|tx|replay|badsum|badreq|txdrop|arps|hellos|bc|nosess", "|") {
		if n == name {
			f := v.Field(i)
			if f.Kind() == reflect.String {
				return 0, f.String(), true, true
			}
			return uint32(f.Uint()), "", false, true
		}
	}
	return 0, "", false, false
}

func (x *XL) Status(deadline xtm) (s StatusInfo, res xlResult, err error) {
	var p xbs
	res, p, err = x.callCheck("status", nil, deadline)
	if err == nil {
		s, err = parseStatus(p)
	}
	return
}

type PeekReq struct {
	Addr uint32
	Len  int
}

type PeekRes struct {
	Addr   uint32
	Status uint16 // 0 ok, 1 unreadable
	Data   xbs
}

type piece struct {
	idx, n int    // which request, byte count
	addr   uint32 // start
}

// planPeek splits requests into maxPiece pieces, packed into datagrams of at most
// xlMaxEntries entries and xlMaxP reply bytes (8 + 4/entry + data).
func planPeek(reqs xpr, maxPiece int) (out [][]piece) {
	var cur []piece
	need := 8
	for i, r := range reqs {
		for off := 0; off < r.Len; {
			n := min(r.Len-off, maxPiece)
			if len(cur) >= xlMaxEntries || need+4+n > xlMaxP {
				out = append(out, cur)
				cur, need = nil, 8
			}
			cur = append(cur, piece{i, n, r.Addr + uint32(off)})
			need += 4 + n
			off += n
		}
	}
	if len(cur) > 0 {
		out = append(out, cur)
	}
	return
}

func encodePeek(ps []piece) xbs {
	b := appendU32(nil, uint32(len(ps)))
	for _, p := range ps {
		b = appendU32(b, p.addr, uint32(p.n))
	}
	return b
}

func decodePeek(p xbs, want int) (xps, error) {
	lp := len(p)
	if lp < 8 || int(le16(p, 4)) != want {
		return nil, xef("peek reply has the wrong shape (%d bytes, want %d entries)", lp, want)
	}
	var out xps
	o := 8
	for i := range want {
		if o+4 > lp {
			return nil, xef("peek reply is cut off at entry %d", i)
		}
		st, n := le16(p, o), int(le16(p, o+2))
		if o+4+n > lp {
			return nil, xef("peek reply is cut off in entry %d", i)
		}
		out = append(out, PeekRes{0, st, slices.Clone(p[o+4 : o+4+n])})
		o += 4 + n
	}
	return out, nil
}

// Peek reads every request in as few datagrams as fit; an unreadable range gets Status 1.
func (x *XL) Peek(reqs xpr, deadline xtm) (xps, error) {
	var out xps
	for _, r := range reqs {
		out = append(out, PeekRes{r.Addr, 0, make(xbs, 0, r.Len)})
	}
	for _, batch := range planPeek(reqs, x.est.cfg.MaxPiece) {
		_, p, err := x.callCheck("peek", encodePeek(batch), deadline)
		var ents xps
		if err == nil {
			ents, err = decodePeek(p, len(batch))
		}
		if err != nil {
			return nil, err
		}
		for i, e := range ents {
			r := &out[batch[i].idx]
			if e.Status != 0 || len(e.Data) != batch[i].n {
				r.Status = 1
				continue
			}
			r.Data = append(r.Data, e.Data...)
		}
	}
	for i := range out {
		if out[i].Status != 0 {
			out[i].Data = nil
		}
	}
	return out, nil
}

type PokeReq struct {
	Addr uint32
	Data xbs
}

func statusTextLabel(table string, st int) string {
	if n := xsplit(table, "|"); st >= 0 && st < len(n) {
		return n[st]
	}
	return xsp("status %d", st)
}

func pokeStatusText(st uint16) string {
	if st == pokeUnknown {
		return "no reply (the write may or may not have been applied)"
	}
	return statusTextLabel("ok|read-only image (use --code)|address not readable on the console|zero length|the console's own link memory (refused)", int(st))
}

// planPoke packs pokes into datagrams of at most xlMaxEntries entries, xlMaxP bytes.
func planPoke(reqs xpw) (out [][]int, err error) {
	var cur []int
	used := 4
	for i, r := range reqs {
		n := 8 + len(r.Data)
		if n > xlMaxP-4 {
			return nil, xef("poke of %d bytes at %#x does not fit one datagram (max %d)", n-8, r.Addr, xlMaxP-12)
		}
		if len(cur) >= xlMaxEntries || used+n > xlMaxP {
			out = append(out, cur)
			cur, used = nil, 4
		}
		cur = append(cur, i)
		used += n
	}
	if len(cur) > 0 {
		out = append(out, cur)
	}
	return
}

// pokeUnknown: no usable reply; the write may or may not have been applied.
const pokeUnknown = 0xFFFF

// Poke writes every request (one status each, 0 ok). A datagram parses atomically on the
// console; several datagrams together do not.
func (x *XL) Poke(reqs xpw, deadline xtm) ([]uint16, error) {
	plan, err := planPoke(reqs)
	if err != nil {
		return nil, err
	}
	out := slices.Repeat([]uint16{pokeUnknown}, len(reqs))
	for _, batch := range plan {
		nb := len(batch)
		b := appendU32(nil, uint32(nb))
		for _, i := range batch {
			r := reqs[i]
			b = append(appendU32(b, r.Addr, uint32(len(r.Data))), r.Data...)
		}
		_, p, err := x.callCheck("poke", b, deadline)
		if err != nil {
			return out, err
		}
		if len(p) < 8+2*nb || int(le16(p, 4)) != nb {
			return out, xef("poke reply has the wrong shape (%d bytes for %d entries)", len(p), nb)
		}
		for k, i := range batch {
			out[i] = le16(p, 8+2*k)
		}
	}
	return out, nil
}

func (x *XL) poke1(addr uint32, data xbs, what string, deadline xtm) error {
	sts, err := x.Poke(xpw{{addr, data}}, deadline)
	if err == nil && sts[0] != 0 {
		err = xef("%s: %s", what, pokeStatusText(sts[0]))
	}
	return err
}

func cpokeStatusText(st uint32) string {
	return statusTextLabel("ok|address is outside the code range|address not readable on the console|bad length (1 to 64 bytes)|written, but the read-back differs|the hook site of the xl link (refused)", int(st))
}

// Cpoke writes up to 64 code bytes; returns the console status and read-back.
func (x *XL) Cpoke(addr uint32, data xbs, deadline xtm) (uint32, xbs, error) {
	b := appendU32(nil, addr, uint32(len(data)))
	res, err := x.callNamed("cpoke", append(b, data...), deadline)
	if err != nil {
		return 0, nil, err
	}
	p := res.Payload
	lp := len(p)
	if lp < 8 {
		if _, err := check(res.Op, res); err != nil {
			return 0, nil, err
		}
		return 0, nil, xef("cpoke reply of %d bytes is too short", lp)
	}
	st, n := le32(p, 0), int(le16(p, 4))
	if 8+n > lp {
		return st, nil, xef("cpoke reply is cut off")
	}
	return st, slices.Clone(p[8 : 8+n]), nil
}

// Reboot: game-thread cold boot (mode 0, the only mode taken).
func (x *XL) Reboot(deadline xtm) error {
	_, _, err := x.callCheck("reboot", xbs("BOOT\x00\x00\x00\x00"), deadline)
	return err
}

// Launch word (status tail, xq.c xq_lstat) byte 0: 0 none, 1 page set, 0x54 file missing,
// 0x55 no launch page.
const (
	xlLaunchWordOff = 272 // offset of the launch word in the status payload (after the xw and xq tails)
	xlLaunchNoFile  = 0x54
	xlLaunchNoPage  = 0x55
)

// LaunchFile boots D:\NAME via the launch op (payload: NUL-terminated name; accept is sent
// before the reboot). The game thread checks the file at the next Present, so a few status reads
// follow: a refusal (0x54/0x55) fails at once; a silent console is already launching.
func (x *XL) LaunchFile(name string, deadline xtm) error {
	if _, _, err := x.callCheck("launch", append(xbs(name), 0), deadline); err != nil {
		return err
	}
	for range 4 {
		xslp(60 * xms)
		d := xnow().Add(250 * xms)
		if d.After(deadline) {
			d = deadline
		}
		_, p, err := x.callCheck("status", nil, d)
		if err != nil || len(p) < xlLaunchWordOff+4 {
			return nil // silent (rebooting) or an older tail
		}
		switch w := le32(p, xlLaunchWordOff) & 0xFF; w {
		case xlLaunchNoFile, xlLaunchNoPage:
			msg := "no launch page could be made"
			if w == xlLaunchNoFile {
				msg = xsp("D:\\%s does not open", name)
			}
			return xef("the console refused the launch: %s (status %#x); nothing rebooted", msg, w)
		case 1:
			return nil
		}
	}
	return nil
}
