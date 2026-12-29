package main

import (
	"math/rand"
	"sync/atomic"
	"time"
)

// The PC client of the console's frame queue (src/dev/xl/xq.c, #631): ops queue, qstat, gblk and
// gdata. Every input and every picture is a queue entry stamped with the Present it applies at, so a
// script line and a live command are the same thing. The wire format is in the xq.c header; the
// numbers below are its.

const (
	qkPad = iota + 1
	qkShot
	qkScene
	qkMap
	qkFlush = 7
)
const (
	qfRel = 1 << iota
	qfMask
	qfRelease
	qfClearMask
)
const (
	shotHalf = iota
	shotTiny
	shotFull
	qeFull   = 0x50
	qeNoGrab = 0x51
)

type qEntry struct {
	Frame, ID uint32
	Kind, Fl  uint8
	A         uint16
	B         uint32
	D         xbs
}

var qIDSeq atomic.Uint32

func init() { qIDSeq.Store(rand.Uint32() & 0x3FFFFFFF) }

// nextQID is an entry id that is not reused by this process; the console never queues an id twice
// while it waits.
func nextQID() uint32 { return qIDSeq.Add(1) }

func encodeQueue(es []qEntry) xbs {
	p := append(le.AppendUint16(nil, uint16(len(es))), 0, 0)
	for _, e := range es {
		p = append(appendU32(p, e.Frame, e.ID), e.Kind, e.Fl)
		p = appendU32(le.AppendUint16(p, e.A), e.B)
		p = append(le.AppendUint16(p, uint16(len(e.D))), e.D...)
	}
	return p
}

// QueueAck is the reply of the queue op.
type QueueAck struct {
	Queued   uint32 `json:"queued"`
	Presents uint32 `json:"presents"`
	Depth    uint32 `json:"depth"`
}

// Queue puts up to 16 entries into the console's table. The console refuses a full table whole.
func (x *XL) Queue(es []qEntry, deadline xtm) (a QueueAck, err error) {
	defer catch(&err)
	if len(es) == 0 || len(es) > 16 {
		bail("queue: %d entries (1 to 16 per datagram)", len(es))
	}
	res := try(x.callNamed("queue", encodeQueue(es), deadline))
	if len(res.Payload) >= 4 && le32(res.Payload, 0) == qeFull {
		bail("the console's frame queue is full (64 entries waiting): wait, or flush it")
	}
	p := try(check(res.Op, res))
	if len(p) < 16 {
		bail("queue reply of %d bytes is too short", len(p))
	}
	return QueueAck{le32(p, 4), le32(p, 8), le32(p, 12)}, nil
}

// QRes is one entry's result.
type QRes struct {
	Serial, ID, St, Val, Frame uint32
}

// QInfo is the qstat reply: the queue and the last grab.
type QInfo struct {
	Presents, Depth, Act, Attr, Rn uint32
	GID, GState, GW, GH, GMode     uint32
	GBytes, GFrame, GTag           uint32
	GpuUS, CpuUS, TotUS            uint32
	Res                            []QRes
}

func parseQstat(p xbs) (*QInfo, error) {
	if len(p) < 72 {
		return nil, xef("qstat reply of %d bytes is too short (want 72)", len(p))
	}
	w := func(i int) uint32 { return le32(p, 4+4*i) }
	q := &QInfo{w(0), w(1), w(2), w(3), w(4), w(5), w(6), w(7), w(8), w(9), w(10), w(11), w(12), w(13), w(14), w(15), nil}
	for i, n := 0, int(w(16)); i < n && 92+20*i <= len(p); i++ {
		o := 72 + 20*i
		q.Res = append(q.Res, QRes{le32(p, o), le32(p, o+4), le32(p, o+8), le32(p, o+12), le32(p, o+16)})
	}
	return q, nil
}

// Qstat reads the queue state and the results after cursor (0 = the recent ones).
func (x *XL) Qstat(cursor uint32, deadline xtm) (*QInfo, error) {
	_, p, err := x.callCheck("qstat", appendU32(nil, cursor), deadline)
	if err != nil {
		return nil, err
	}
	return parseQstat(p)
}

// qWait is how a result wait polls: every poll ms, until the deadline.
type qWait struct {
	Poll xdur
}

// WaitResult polls qstat until the entry id has a result. The info of that poll comes back with it
// (the grab description is in it). errTimeout = the console never produced the result in time.
func (x *XL) WaitResult(id uint32, w qWait, deadline xtm) (QRes, *QInfo, error) {
	// The reply lists the results after the cursor, oldest first, and holds about 24 of them: with
	// cursor 0 the newest are cut off once more than 24 results exist (HW 12-08). After the first
	// poll the cursor is the console's result count minus a window, so the newest always come.
	cursor := uint32(0)
	for {
		q, err := x.Qstat(cursor, deadline)
		if err != nil {
			return QRes{}, nil, err
		}
		for _, r := range q.Res {
			if r.ID == id {
				return r, q, nil
			}
		}
		if q.Rn > 16 {
			cursor = q.Rn - 16
		}
		if !xnow().Before(deadline) {
			return QRes{}, q, xef("the console gave no result for entry %d before the deadline", id)
		}
		xslp(w.Poll)
	}
}

// qResultText explains a non-zero entry result.
func qResultText(kind uint8, st uint32) string {
	if s, ok := map[uint32]string{
		0:    "ok",
		0x60: "no front buffer or an unusable size",
		0x61: "the console is out of memory",
		0x62: "bad scene name (use A-Z a-z 0-9 _ -, 1 to 32 characters)",
		0x63: "the map did not load within the console's limit",
		0x64: "Halo did not take the core save/load request in time",
		0x65: "not in a game level (the menu map is up)",
		0x67: "bad port or pad",
		0x68: "the attract patch bytes are not what the RE says (nothing written)",
		0x69: "the front buffer is larger than 1280x720",
		0x70: "flushed before it ran",
	}[st]; ok {
		return s
	}
	if kind == qkScene {
		if s, ok := map[uint32]string{
			1: "scene file or core slot could not be opened (no such scene, or the disk refused)",
			2: "a core save or load is already in progress",
		}[st]; ok {
			return s
		}
	}
	return xsp("status %#x", st)
}

// ---- the grab

// grabCfg is the fetch's tunables (data/timings.tsv).
type grabCfg struct {
	Inflight int  // blocks asked for and not yet received
	Resend   xdur // ask again for a block that did not come in this time
	Total    xdur // give up after this long
	Run      int  // blocks per request datagram
}

// FetchGrab pulls grab gid (total bytes in blocks of bs) with op gblk and collects the gdata
// datagrams: asks in runs, at most Inflight blocks out, asks again for what is missing.
func (x *XL) FetchGrab(gid uint32, total, bs int, cfg grabCfg) (_r0 xbs, err error) {
	defer catch(&err)
	if bs <= 0 {
		bs = 1280
	}
	sink, closeSink := try2(x.openSink("gdata", "gblk", 4096))
	defer closeSink()
	dataOp, reqOp := sink.dataOp, sink.reqOp
	nb := (total + bs - 1) / bs
	buf := make(xbs, total)
	got := make([]bool, nb)
	asked := make([]xtm, nb)
	ngot := 0
	end := xnow().Add(cfg.Total)
	timer := time.NewTimer(time.Hour)
	defer timer.Stop()
	for ngot < nb {
		if xnow().After(end) {
			bail("picture fetch: %d of %d blocks after %v", ngot, nb, cfg.Total)
		}
		now := xnow()
		resendable := func(i int) bool { return !got[i] && (asked[i].IsZero() || now.Sub(asked[i]) >= cfg.Resend) }
		infl := 0
		for i := range nb {
			if !got[i] && !resendable(i) {
				infl++
			}
		}
		for infl < cfg.Inflight {
			first := -1
			for i := range nb {
				if resendable(i) {
					first = i
					break
				}
			}
			if first < 0 {
				break
			}
			cnt := 0
			for first+cnt < nb && cnt < cfg.Run && infl+cnt < cfg.Inflight && resendable(first+cnt) {
				asked[first+cnt] = now
				cnt++
			}
			x.sendRaw(reqOp, appendU32(nil, gid, uint32(first), uint32(uint16(cnt))))
			infl += cnt
		}
		// collect for a short slice, then look again
		timer.Reset(20 * xms)
		select {
		case p := <-sink.ch:
			timer.Stop()
			for {
				if err := x.takeBlock(p, dataOp, gid, bs, total, buf, got, &ngot); err != nil {
					return nil, err
				}
				select {
				case p = <-sink.ch:
					continue
				default:
				}
				break
			}
		case <-timer.C:
		case <-x.done:
			return nil, xef("closed")
		}
	}
	return buf, nil
}

func (x *XL) takeBlock(p bulkPkt, dataOp byte, gid uint32, bs, total int, buf xbs, got []bool, ngot *int) error {
	if p.op != dataOp {
		if len(p.p) >= 4 && le32(p.p, 0) != 0 { // a refused gblk
			if st := le32(p.p, 0); st == qeNoGrab {
				return xef("the console's picture was replaced by a newer one before it was fetched")
			}
			return xef("the console refused the picture fetch: status %#x", le32(p.p, 0))
		}
		return nil
	}
	if len(p.p) < 12 || le32(p.p, 0) != gid {
		return nil
	}
	b := int(le32(p.p, 4))
	if b < 0 || b >= len(got) || got[b] || len(p.p)-12 != min(bs, total-b*bs) {
		return nil
	}
	copy(buf[b*bs:], p.p[12:])
	got[b] = true
	*ngot++
	return nil
}
