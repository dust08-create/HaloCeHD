package main

import (
	"bytes"
	"encoding/binary"
	"errors"
	"fmt"
	"math/rand"
	"net"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// The PC client of the console's xl link (src/dev/xl/xl.c, UDP 7721).
//
// Datagram = 16-byte header {"XLNK", u8 version, u8 op, u16 flags, u32 session, u32 sequence} + payload
// up to 1400 B, all little-endian. A reply echoes op, session and sequence with flags bit 0 set and
// starts its payload with u32 status (0 = ok). The console keeps the last 32 small replies per
// session by sequence, so a resent sequence replays the stored reply and is never executed twice.
// A command is therefore: pick a sequence, send, resend the same datagram on the resend timer
// until a reply or the deadline.

const (
	xlHdr  = 16
	xlMaxP = 1400
	xlVer  = 1

	// The hello is the one op the client must know by number: it opens the session that carries the
	// table of every other op (name -> number), so the rest are looked up by name (XL.op).
	opHello = 1

	xlENoSess = 0x10
	xlEBad    = 0x11
	xlEOp     = 0x12
	xlEBig    = 0x20

	xlMaxEntries = 64 // entries per peek / poke datagram (console limit)
)

var errTimeout = errors.New("no reply before the deadline")

// rtoCfg is the client's link tunables (data/timings.tsv): the resend timer (smoothed RTT plus K
// times its variance, clamped to [Min, Max]), the longest peek piece and the re-hello limit.
type rtoCfg struct {
	Init, Min, Max time.Duration
	K              int
	MaxPiece       int // one peek piece; a longer range is split over datagrams
	Rehello        int // "no session" replies answered with a new hello before the call fails
}

func loadRTOCfg(t Timings) (rtoCfg, error) {
	v, err := t.Ints("xl_rto_init_ms", "xl_rto_min_ms", "xl_rto_max_ms", "xl_rto_var_k", "xl_max_piece", "xl_rehello_max")
	if err != nil {
		return rtoCfg{}, err
	}
	return rtoCfg{
		Init:     time.Duration(v[0]) * time.Millisecond,
		Min:      time.Duration(v[1]) * time.Millisecond,
		Max:      time.Duration(v[2]) * time.Millisecond,
		K:        v[3],
		MaxPiece: v[4],
		Rehello:  v[5],
	}, nil
}

// rttEst is the smoothed RTT estimator (RFC 6298 constants), safe for concurrent use.
// Karn's rule: a reply after a resend gives no sample, and the backed-off timer of a command that
// had to resend stays in force (boff) until a reply to a first send gives a sample again; a slow
// link is not probed at the old, too short timer by every following command.
type rttEst struct {
	mu         sync.Mutex
	cfg        rtoCfg
	srtt, rvar time.Duration
	boff       time.Duration // the backed-off timer, 0 = none
	have       bool
	samples    int
}

// backoff records that a command had to wait rto and resend.
func (e *rttEst) backoff(rto time.Duration) {
	e.mu.Lock()
	if rto > e.boff {
		e.boff = rto
	}
	e.mu.Unlock()
}

func (e *rttEst) sample(r time.Duration) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if !e.have {
		e.srtt, e.rvar, e.have = r, r/2, true
	} else {
		d := e.srtt - r
		if d < 0 {
			d = -d
		}
		e.rvar = (3*e.rvar + d) / 4
		e.srtt = (7*e.srtt + r) / 8
	}
	e.samples++
	e.boff = 0 // a clean exchange: the backoff of Karn's rule ends
}

// RTO is the current resend timer.
func (e *rttEst) RTO() time.Duration {
	e.mu.Lock()
	defer e.mu.Unlock()
	base := e.cfg.Init
	if e.have {
		base = e.srtt + time.Duration(e.cfg.K)*e.rvar
	}
	if e.boff > base {
		base = e.boff
	}
	return max(e.cfg.Min, min(base, e.cfg.Max))
}

type xlReply struct {
	payload []byte
	at      time.Time
}

type xlWait struct {
	op byte
	ch chan xlReply
}

// Result of one command.
type xlResult struct {
	Payload []byte        // after the header; the first 4 bytes are the status
	RTT     time.Duration // first send to reply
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

	mu      sync.Mutex
	pending map[uint32]*xlWait

	helloMu sync.Mutex
	Info    HelloInfo
	ops     atomic.Pointer[map[string]byte] // op name -> number, from the last hello

	sink       atomic.Pointer[bulkSink] // the one bulk transfer that takes the get data datagrams
	foreignVer atomic.Uint32            // a reply seen with another protocol version (0 = none)

	Sent   atomic.Int64 // datagrams sent
	Resent atomic.Int64 // of which resends
}

// op is the number of the op called name in the console's hello. The table comes from the hello,
// so the client never assumes a number; a console build without the op gets a clear error.
func (x *XL) op(name string) (byte, error) {
	m := x.ops.Load()
	if m == nil {
		return 0, errors.New("no hello yet: the op table is unknown")
	}
	if n, ok := (*m)[name]; ok {
		return n, nil
	}
	have := make([]string, 0, len(*m))
	for _, o := range x.Info.Ops {
		have = append(have, o.Name)
	}
	return 0, fmt.Errorf("this console build (%q) has no %q op (it has: %s): deploy a newer dev image", x.Info.Tag, name, strings.Join(have, ", "))
}

// callCheck resolves name, sends payload, and checks the console status word.
func (x *XL) callCheck(name string, payload []byte, deadline time.Time) (xlResult, []byte, error) {
	res, err := x.callNamed(name, payload, deadline)
	if err != nil {
		return res, nil, err
	}
	p, err := check(res.Op, res)
	return res, p, err
}

// callNamed resolves the op by name and Calls it.
func (x *XL) callNamed(name string, payload []byte, deadline time.Time) (xlResult, error) {
	op, err := x.op(name)
	if err != nil {
		return xlResult{}, err
	}
	return x.Call(op, payload, deadline)
}

// newXL starts the receive dispatcher on conn. uni is where unicast goes (console_ip:7721),
// bc where the limited broadcast goes (255.255.255.255:7721).
func newXL(conn net.PacketConn, cip net.IP, uni, bc *net.UDPAddr, cfg rtoCfg) *XL {
	x := &XL{conn: conn, cip: cip, uni: uni, bc: bc, session: rand.Uint32() | 1, done: make(chan struct{}), pending: map[uint32]*xlWait{}}
	x.est.cfg = cfg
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

func (x *XL) RTO() time.Duration { return x.est.RTO() }

func (x *XL) handle(p rxPkt) {
	d := p.data
	if len(d) < xlHdr || string(d[:4]) != "XLNK" || binary.LittleEndian.Uint16(d[6:])&1 == 0 || !acceptSource(p.from, x.cip) {
		return
	}
	if d[4] != xlVer {
		x.foreignVer.Store(uint32(d[4]))
		return
	}
	if binary.LittleEndian.Uint32(d[8:]) != x.session {
		return
	}
	if s := x.sink.Load(); s != nil && (d[5] == s.dataOp || d[5] == s.reqOp) {
		s.put(bulkPkt{op: d[5], p: d[xlHdr:], at: p.at})
		return
	}
	seq := binary.LittleEndian.Uint32(d[12:])
	x.mu.Lock()
	w := x.pending[seq]
	x.mu.Unlock()
	if w == nil || w.op != d[5] {
		return // a reply to a command that is done (a duplicate) or not ours
	}
	select {
	case w.ch <- xlReply{payload: d[xlHdr:], at: p.at}:
	default:
	}
}

func buildPkt(op byte, session, seq uint32, payload []byte) []byte {
	b := make([]byte, xlHdr, xlHdr+len(payload))
	copy(b, "XLNK")
	b[4] = xlVer
	b[5] = op
	binary.LittleEndian.PutUint32(b[8:], session)
	binary.LittleEndian.PutUint32(b[12:], seq)
	return append(b, payload...)
}

// send: unicast once the console has answered, the limited broadcast before that (the PC cannot
// ARP for the console yet) and, as a fallback, alongside every resend (a stale ARP entry).
func (x *XL) send(pkt []byte, attempt int, bcast bool) {
	useBC := bcast || !x.unicast.Load()
	if useBC {
		x.conn.WriteTo(pkt, x.bc)
	} else {
		x.conn.WriteTo(pkt, x.uni)
		if attempt >= 1 {
			x.conn.WriteTo(pkt, x.bc)
		}
	}
	x.Sent.Add(1)
	if attempt > 0 {
		x.Resent.Add(1)
	}
}

// Do sends one command and resends the same datagram on the resend timer until a reply or the
// deadline; it never gives up before the deadline. errTimeout: no reply.
func (x *XL) Do(op byte, payload []byte, deadline time.Time, bcast bool) (xlResult, error) {
	if len(payload) > xlMaxP {
		return xlResult{}, fmt.Errorf("payload %d bytes is over the %d limit", len(payload), xlMaxP)
	}
	seq := x.seq.Add(1)
	w := &xlWait{op: op, ch: make(chan xlReply, 1)}
	x.mu.Lock()
	x.pending[seq] = w
	x.mu.Unlock()
	defer func() {
		x.mu.Lock()
		delete(x.pending, seq)
		x.mu.Unlock()
	}()
	pkt := buildPkt(op, x.session, seq, payload)
	first := time.Now()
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
			return xlResult{Payload: r.payload, RTT: rtt, Resends: attempt, Op: op}, nil
		case <-t.C:
		case <-x.done:
			t.Stop()
			return xlResult{Resends: attempt}, net.ErrClosed
		}
		if rto *= 2; rto > x.est.cfg.Max {
			rto = x.est.cfg.Max
		}
		x.est.backoff(rto) // Karn: the next command starts from this timer until a clean exchange samples again
		if !time.Now().Before(deadline) {
			return xlResult{Resends: attempt + 1}, errTimeout
		}
	}
}

// Call is Do plus the session recovery: a reply "no session" (the console forgot us, for example
// after four other sessions) triggers a new hello and a retry.
func (x *XL) Call(op byte, payload []byte, deadline time.Time) (xlResult, error) {
	for tries := 0; ; tries++ {
		res, err := x.Do(op, payload, deadline, false)
		if err != nil {
			return res, err
		}
		if len(res.Payload) >= 4 && binary.LittleEndian.Uint32(res.Payload) == xlENoSess && tries < x.est.cfg.Rehello {
			if _, _, err := x.Hello(deadline); err != nil {
				return res, err
			}
			continue
		}
		return res, nil
	}
}

// xlError is a console status other than 0.
type xlError struct {
	Op   byte
	Code uint32
}

func (e *xlError) Error() string {
	n := map[uint32]string{xlENoSess: "no session (hello first)", xlEBad: "malformed request", xlEOp: "unknown op", xlEBig: "reply would not fit one datagram"}[e.Code]
	if n == "" {
		n = fmt.Sprintf("status %#x", e.Code)
	}
	return fmt.Sprintf("console refused op %d: %s", e.Op, n)
}

// check returns the status error of a reply, or the reply body after the status word.
func check(op byte, res xlResult) ([]byte, error) {
	if len(res.Payload) < 4 {
		return nil, fmt.Errorf("op %d: reply of %d bytes has no status", op, len(res.Payload))
	}
	if st := binary.LittleEndian.Uint32(res.Payload); st != 0 {
		return nil, &xlError{op, st}
	}
	return res.Payload, nil
}

func le32(b []byte, o int) uint32 { return binary.LittleEndian.Uint32(b[o:]) }
func le16(b []byte, o int) uint16 { return binary.LittleEndian.Uint16(b[o:]) }

func (x *XL) peek1(addr uint32, n int, deadline time.Time) ([]byte, bool, error) {
	r, err := x.Peek([]PeekReq{{Addr: addr, Len: n}}, deadline)
	if err != nil {
		return nil, false, err
	}
	if len(r) != 1 || r[0].Status != 0 || len(r[0].Data) < n {
		return nil, false, nil
	}
	return r[0].Data, true, nil
}

func (x *XL) peekU32s(addrs []uint32, deadline time.Time) ([]uint32, int, error) {
	reqs := make([]PeekReq, len(addrs))
	for i, a := range addrs {
		reqs[i] = PeekReq{Addr: a, Len: 4}
	}
	reps, err := x.Peek(reqs, deadline)
	if err != nil {
		return nil, -1, err
	}
	if len(reps) != len(addrs) {
		return nil, 0, nil
	}
	out := make([]uint32, len(addrs))
	for i, r := range reps {
		if r.Status != 0 || len(r.Data) < 4 {
			return nil, i, nil
		}
		out[i] = le32(r.Data, 0)
	}
	return out, -1, nil
}

// ---- hello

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

func parseHello(p []byte) (HelloInfo, error) {
	var h HelloInfo
	if len(p) < 50 {
		return h, fmt.Errorf("hello reply of %d bytes is too short", len(p))
	}
	h.Boot, h.Proto, h.MaxP, h.TscUS = le32(p, 4), le16(p, 8), le16(p, 10), le32(p, 12)
	h.MyIP = net.IP(p[16:20]).String()
	h.Caps = le32(p, 20)
	h.Tag = cstr(p[24:48])
	n, o := int(le16(p, 48)), 50
	for i := 0; i < n && o < len(p); i++ {
		op := int(p[o])
		e := bytes.IndexByte(p[o+1:], 0)
		end := len(p)
		if e >= 0 {
			end = o + 1 + e
		}
		h.Ops = append(h.Ops, OpName{op, string(p[o+1 : end])})
		o = end + 1
	}
	if o+2 <= len(p) {
		nr := int(le16(p, o))
		o += 2
		for i := 0; i < nr && o+8 <= len(p); i++ {
			h.RO = append(h.RO, Range{le32(p, o), le32(p, o+4)})
			o += 8
		}
		if o+4 <= len(p) { // the bulk geometry follows the ranges (#629)
			h.BulkBS, h.BulkRB = int(le16(p, o)), int(le16(p, o+2))
		}
	}
	return h, nil
}

// Hello opens (or renews) the session. It always goes out as the limited broadcast: the PC cannot
// ARP for the console before the console's own announce. The console answers and, from then on,
// announces itself by ARP, so the PC switches to unicast.
func (x *XL) Hello(deadline time.Time) (HelloInfo, time.Duration, error) {
	x.helloMu.Lock()
	defer x.helloMu.Unlock()
	res, err := x.Do(opHello, x.cip.To4(), deadline, true)
	if err != nil {
		return HelloInfo{}, res.RTT, err
	}
	p, err := check(opHello, res)
	if err != nil {
		return HelloInfo{}, res.RTT, err
	}
	h, err := parseHello(p)
	if err != nil {
		return h, res.RTT, err
	}
	if int(h.Proto) != xlVer {
		return h, res.RTT, fmt.Errorf("the console speaks xl protocol %d, this xbx speaks %d: deploy a matching dev image (or use the xbx that matches it)", h.Proto, xlVer)
	}
	tbl := make(map[string]byte, len(h.Ops))
	for _, o := range h.Ops {
		tbl[o.Name] = byte(o.Op)
	}
	x.ops.Store(&tbl)
	x.Info = h
	x.unicast.Store(true)
	return h, res.RTT, nil
}

// ---- status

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

func parseStatus(p []byte) (StatusInfo, error) {
	var s StatusInfo
	if len(p) < 96 {
		return s, fmt.Errorf("status reply of %d bytes is too short (want 96)", len(p))
	}
	s = StatusInfo{Presents: le32(p, 4), Ticks: le32(p, 8), Frame: le32(p, 12), NetUp: le32(p, 16), Boot: le32(p, 20), Map: cstr(p[24:56]),
		Rx: le32(p, 56), Tx: le32(p, 60), Replay: le32(p, 64), BadSum: le32(p, 68), BadReq: le32(p, 72), TxDrop: le32(p, 76),
		Arps: le32(p, 80), Hellos: le32(p, 84), BC: le32(p, 88), NoSess: le32(p, 92)}
	return s, nil
}

// field gives a status field by name as a number (ok) or, for map, a string.
func (s StatusInfo) field(name string) (num uint32, str string, isStr, ok bool) {
	if name == "map" {
		return 0, s.Map, true, true
	}
	v, ok := map[string]uint32{
		"presents": s.Presents, "ticks": s.Ticks, "frame": s.Frame, "netup": s.NetUp,
		"boot": s.Boot, "rx": s.Rx, "tx": s.Tx, "replay": s.Replay, "badsum": s.BadSum,
		"badreq": s.BadReq, "txdrop": s.TxDrop, "arps": s.Arps, "hellos": s.Hellos,
		"bc": s.BC, "nosess": s.NoSess,
	}[name]
	return v, "", false, ok
}

func (x *XL) Status(deadline time.Time) (StatusInfo, xlResult, error) {
	res, p, err := x.callCheck("status", nil, deadline)
	if err != nil {
		return StatusInfo{}, res, err
	}
	s, err := parseStatus(p)
	return s, res, err
}

// ---- peek

type PeekReq struct {
	Addr uint32
	Len  int
}

type PeekRes struct {
	Addr   uint32
	Status uint16 // 0 ok, 1 unreadable
	Data   []byte
}

type piece struct {
	idx  int    // which request
	addr uint32 // start
	n    int
}

// planPeek splits the requests into pieces of at most maxPiece bytes and packs them into
// datagrams: at most xlMaxEntries entries and a reply of at most xlMaxP bytes (8 + 4 per entry
// + the data).
func planPeek(reqs []PeekReq, maxPiece int) [][]piece {
	var out [][]piece
	var cur []piece
	need := 8
	for i, r := range reqs {
		for off := 0; off < r.Len; {
			n := min(r.Len-off, maxPiece)
			if len(cur) >= xlMaxEntries || need+4+n > xlMaxP {
				out = append(out, cur)
				cur, need = nil, 8
			}
			cur = append(cur, piece{i, r.Addr + uint32(off), n})
			need += 4 + n
			off += n
		}
	}
	if len(cur) > 0 {
		out = append(out, cur)
	}
	return out
}

func encodePeek(ps []piece) []byte {
	b := make([]byte, 4+8*len(ps))
	binary.LittleEndian.PutUint16(b, uint16(len(ps)))
	for i, p := range ps {
		binary.LittleEndian.PutUint32(b[4+8*i:], p.addr)
		binary.LittleEndian.PutUint16(b[8+8*i:], uint16(p.n))
	}
	return b
}

// decodePeek reads the entries of one peek reply.
func decodePeek(p []byte, want int) ([]PeekRes, error) {
	if len(p) < 8 || int(le16(p, 4)) != want {
		return nil, fmt.Errorf("peek reply has the wrong shape (%d bytes, want %d entries)", len(p), want)
	}
	out := make([]PeekRes, 0, want)
	o := 8
	for i := 0; i < want; i++ {
		if o+4 > len(p) {
			return nil, fmt.Errorf("peek reply is cut off at entry %d", i)
		}
		st, n := le16(p, o), int(le16(p, o+2))
		o += 4
		if o+n > len(p) {
			return nil, fmt.Errorf("peek reply is cut off in entry %d", i)
		}
		out = append(out, PeekRes{Status: st, Data: append([]byte(nil), p[o:o+n]...)})
		o += n
	}
	return out, nil
}

// Peek reads every request, in as few datagrams as fit. A range the console cannot read comes
// back with Status 1 and no data (the rest still returns).
func (x *XL) Peek(reqs []PeekReq, deadline time.Time) ([]PeekRes, error) {
	out := make([]PeekRes, len(reqs))
	for i, r := range reqs {
		out[i] = PeekRes{Addr: r.Addr, Data: make([]byte, 0, r.Len)}
	}
	for _, batch := range planPeek(reqs, x.est.cfg.MaxPiece) {
		_, p, err := x.callCheck("peek", encodePeek(batch), deadline)
		if err != nil {
			return nil, err
		}
		ents, err := decodePeek(p, len(batch))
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

// ---- poke

type PokeReq struct {
	Addr uint32
	Data []byte
}

func statusTextLabel(m map[uint32]string, st uint32) string {
	if s, ok := m[st]; ok {
		return s
	}
	return fmt.Sprintf("status %d", st)
}

// pokeStatusText explains an entry status of the poke op.
func pokeStatusText(st uint16) string {
	return statusTextLabel(map[uint32]string{
		0:           "ok",
		1:           "read-only image (use --code)",
		2:           "address not readable on the console",
		3:           "zero length",
		4:           "the console's own link memory (refused)",
		pokeUnknown: "no reply (the write may or may not have been applied)",
	}, uint32(st))
}

// planPoke packs the pokes into datagrams of at most xlMaxEntries entries and xlMaxP request bytes.
func planPoke(reqs []PokeReq) ([][]int, error) {
	var out [][]int
	var cur []int
	used := 4
	for i, r := range reqs {
		if 8+len(r.Data) > xlMaxP-4 {
			return nil, fmt.Errorf("poke of %d bytes at %#x does not fit one datagram (max %d)", len(r.Data), r.Addr, xlMaxP-12)
		}
		if len(cur) >= xlMaxEntries || used+8+len(r.Data) > xlMaxP {
			out = append(out, cur)
			cur, used = nil, 4
		}
		cur = append(cur, i)
		used += 8 + len(r.Data)
	}
	if len(cur) > 0 {
		out = append(out, cur)
	}
	return out, nil
}

// pokeUnknown marks a poke whose datagram got no (usable) reply: it may or may not have been applied.
const pokeUnknown = 0xFFFF

// Poke writes every request; the returned slice has one status per request (0 ok). Each datagram
// is atomic as to parsing (the console parses all entries before it writes one) but several
// datagrams are not atomic together.
func (x *XL) Poke(reqs []PokeReq, deadline time.Time) ([]uint16, error) {
	plan, err := planPoke(reqs)
	if err != nil {
		return nil, err
	}
	out := make([]uint16, len(reqs))
	for i := range out {
		out[i] = pokeUnknown
	}
	for _, batch := range plan {
		b := make([]byte, 4)
		binary.LittleEndian.PutUint16(b, uint16(len(batch)))
		for _, i := range batch {
			h := make([]byte, 8)
			binary.LittleEndian.PutUint32(h, reqs[i].Addr)
			binary.LittleEndian.PutUint16(h[4:], uint16(len(reqs[i].Data)))
			b = append(append(b, h...), reqs[i].Data...)
		}
		_, p, err := x.callCheck("poke", b, deadline)
		if err != nil {
			return out, err
		}
		if len(p) < 8+2*len(batch) || int(le16(p, 4)) != len(batch) {
			return out, fmt.Errorf("poke reply has the wrong shape (%d bytes for %d entries)", len(p), len(batch))
		}
		for k, i := range batch {
			out[i] = le16(p, 8+2*k)
		}
	}
	return out, nil
}

func (x *XL) poke1(addr uint32, data []byte, what string, deadline time.Time) error {
	sts, err := x.Poke([]PokeReq{{addr, data}}, deadline)
	if err != nil {
		return err
	}
	if sts[0] != 0 {
		return fmt.Errorf("%s: %s", what, pokeStatusText(sts[0]))
	}
	return nil
}

// cpokeStatusText explains the status of the code poke.
func cpokeStatusText(st uint32) string {
	return statusTextLabel(map[uint32]string{
		0: "ok",
		1: "address is outside the code range",
		2: "address not readable on the console",
		3: "bad length (1 to 64 bytes)",
		4: "written, but the read-back differs",
		5: "the hook site of the xl link (refused)",
	}, st)
}

// Cpoke writes up to 64 bytes of code. Returns the console's status and the read-back.
func (x *XL) Cpoke(addr uint32, data []byte, deadline time.Time) (uint32, []byte, error) {
	b := make([]byte, 8, 8+len(data))
	binary.LittleEndian.PutUint32(b, addr)
	binary.LittleEndian.PutUint16(b[4:], uint16(len(data)))
	res, err := x.callNamed("cpoke", append(b, data...), deadline)
	if err != nil {
		return 0, nil, err
	}
	if len(res.Payload) < 8 {
		if _, err := check(res.Op, res); err != nil {
			return 0, nil, err
		}
		return 0, nil, fmt.Errorf("cpoke reply of %d bytes is too short", len(res.Payload))
	}
	st, n := le32(res.Payload, 0), int(le16(res.Payload, 4))
	if 8+n > len(res.Payload) {
		return st, nil, fmt.Errorf("cpoke reply is cut off")
	}
	return st, append([]byte(nil), res.Payload[8:8+n]...), nil
}

// Reboot asks for the game thread's cold boot (mode 0, the only mode the console takes).
func (x *XL) Reboot(deadline time.Time) error {
	_, _, err := x.callCheck("reboot", []byte{'B', 'O', 'O', 'T', 0, 0, 0, 0}, deadline)
	return err
}

// Launch status codes in the launch word of the status tail (xq.c xq_lstat): byte 0 = 0 none,
// 1 requested and the page is set, 0x54 the file is missing (no reboot), 0x55 no launch page.
const (
	xlLaunchWordOff = 272 // offset of the launch word in the status payload (after the xw and xq tails)
	xlLaunchNoFile  = 0x54
	xlLaunchNoPage  = 0x55
)

// LaunchFile asks the console to boot D:\NAME (test.xbe, dev.xbe or good.xbe) through its launch
// op. The op comes from the hello's op table: a console build without it says so by name.
// Wire format: payload = the file name, NUL terminated; reply status 0 = accepted, sent BEFORE the
// reboot. The game thread checks the file at the next Present: a refusal (0x54 missing, 0x55 no
// page) shows in the status tail, so a few status reads follow the accept, and a refusal fails at
// once instead of waiting out the boot timeout. A console that already went down is launching.
func (x *XL) LaunchFile(name string, deadline time.Time) error {
	if _, _, err := x.callCheck("launch", append([]byte(name), 0), deadline); err != nil {
		return err
	}
	for i := 0; i < 4; i++ {
		time.Sleep(60 * time.Millisecond)
		d := time.Now().Add(250 * time.Millisecond)
		if d.After(deadline) {
			d = deadline
		}
		_, p, err := x.callCheck("status", nil, d)
		if err != nil || len(p) < xlLaunchWordOff+4 {
			return nil // silent (rebooting) or an older tail
		}
		switch w := le32(p, xlLaunchWordOff) & 0xFF; w {
		case xlLaunchNoFile:
			return fmt.Errorf("the console refused the launch: D:\\%s does not open (status %#x); nothing rebooted", name, w)
		case xlLaunchNoPage:
			return fmt.Errorf("the console refused the launch: no launch page could be made (status %#x); nothing rebooted", w)
		case 1:
			return nil
		}
	}
	return nil
}
