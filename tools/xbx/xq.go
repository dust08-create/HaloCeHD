package main

import (
	"encoding/binary"
	"errors"
	"fmt"
	"math/rand"
	"sync/atomic"
	"time"
)

// The PC client of the console's frame queue (src/dev/xl/xq.c, #631): ops queue, qstat, gblk and
// gdata. Every input and every picture is a queue entry stamped with the Present it applies at, so a
// script line and a live command are the same thing. The wire format is in the xq.c header; the
// numbers below are its.

// Entry kinds.
const (
	qkPad = 1 + iota
	qkShot
	qkScene
	qkMap
	qkPoke
	qkAttract
	qkFlush
)

// Entry flags.
const (
	qfRel     = 1 // frame is relative to the console's Present counter now
	qfMask    = 2 // PAD: also set the port's fake-pad mask bit (the console has no real pad)
	qfRelease = 4 // PAD: release the port now
	qfClear   = 8 // PAD with qfRelease: also clear the mask bit
)

// Shot sizes (the entry's a field).
const (
	shotHalf = 0 // 640x360 at 720p
	shotTiny = 1 // 320x180
	shotFull = 2
)

// Console status words of the queue ops.
const (
	qeFull   = 0x50
	qeNoGrab = 0x51
	qeTxShrt = 0x52
	qeBad    = xlEBad
)

type qEntry struct {
	Frame, ID uint32
	Kind, Fl  uint8
	A         uint16
	B         uint32
	D         []byte
}

var qIDSeq atomic.Uint32

func init() { qIDSeq.Store(rand.Uint32() & 0x3FFFFFFF) }

// nextQID is an entry id that is not reused by this process; the console never queues an id twice
// while it waits.
func nextQID() uint32 { return qIDSeq.Add(1) }

func encodeQueue(es []qEntry) []byte {
	p := make([]byte, 4, 4+len(es)*(18+8))
	binary.LittleEndian.PutUint16(p, uint16(len(es)))
	for _, e := range es {
		h := make([]byte, 18)
		binary.LittleEndian.PutUint32(h, e.Frame)
		binary.LittleEndian.PutUint32(h[4:], e.ID)
		h[8], h[9] = e.Kind, e.Fl
		binary.LittleEndian.PutUint16(h[10:], e.A)
		binary.LittleEndian.PutUint32(h[12:], e.B)
		binary.LittleEndian.PutUint16(h[16:], uint16(len(e.D)))
		p = append(p, h...)
		p = append(p, e.D...)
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
func (x *XL) Queue(es []qEntry, deadline time.Time) (QueueAck, error) {
	var a QueueAck
	if len(es) == 0 || len(es) > 16 {
		return a, fmt.Errorf("queue: %d entries (1 to 16 per datagram)", len(es))
	}
	res, err := x.callNamed("queue", encodeQueue(es), deadline)
	if err != nil {
		return a, err
	}
	if len(res.Payload) >= 4 && le32(res.Payload, 0) == qeFull {
		return a, errors.New("the console's frame queue is full (64 entries waiting): wait, or flush it")
	}
	p, err := check(res.Op, res)
	if err != nil {
		return a, err
	}
	if len(p) < 16 {
		return a, fmt.Errorf("queue reply of %d bytes is too short", len(p))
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

func parseQstat(p []byte) (*QInfo, error) {
	if len(p) < 72 {
		return nil, fmt.Errorf("qstat reply of %d bytes is too short (want 72)", len(p))
	}
	q := &QInfo{Presents: le32(p, 4), Depth: le32(p, 8), Act: le32(p, 12), Attr: le32(p, 16), Rn: le32(p, 20),
		GID: le32(p, 24), GState: le32(p, 28), GW: le32(p, 32), GH: le32(p, 36), GMode: le32(p, 40),
		GBytes: le32(p, 44), GFrame: le32(p, 48), GTag: le32(p, 52), GpuUS: le32(p, 56), CpuUS: le32(p, 60), TotUS: le32(p, 64)}
	n := int(le32(p, 68))
	for i := 0; i < n && 72+20*i+20 <= len(p); i++ {
		o := 72 + 20*i
		q.Res = append(q.Res, QRes{le32(p, o), le32(p, o+4), le32(p, o+8), le32(p, o+12), le32(p, o+16)})
	}
	return q, nil
}

// Qstat reads the queue state and the results after cursor (0 = the recent ones).
func (x *XL) Qstat(cursor uint32, deadline time.Time) (*QInfo, error) {
	res, err := x.callNamed("qstat", binary.LittleEndian.AppendUint32(nil, cursor), deadline)
	if err != nil {
		return nil, err
	}
	p, err := check(res.Op, res)
	if err != nil {
		return nil, err
	}
	return parseQstat(p)
}

// qWait is how a result wait polls: every poll ms, until the deadline.
type qWait struct {
	Poll time.Duration
}

// WaitResult polls qstat until the entry id has a result. The info of that poll comes back with it
// (the grab description is in it). errTimeout = the console never produced the result in time.
func (x *XL) WaitResult(id uint32, w qWait, deadline time.Time) (QRes, *QInfo, error) {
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
		if !time.Now().Before(deadline) {
			return QRes{}, q, fmt.Errorf("the console gave no result for entry %d before the deadline", id)
		}
		time.Sleep(w.Poll)
	}
}

// qResultText explains a non-zero entry result.
func qResultText(kind uint8, st uint32) string {
	switch st {
	case 0:
		return "ok"
	case 0x60:
		return "no front buffer or an unusable size"
	case 0x61:
		return "the console is out of memory"
	case 0x62:
		return "bad scene name (use A-Z a-z 0-9 _ -, 1 to 32 characters)"
	case 0x63:
		return "the map did not load within the console's limit"
	case 0x64:
		return "Halo did not take the core save/load request in time"
	case 0x65:
		return "not in a game level (the menu map is up)"
	case 0x67:
		return "bad port or pad"
	case 0x68:
		return "the attract patch bytes are not what the RE says (nothing written)"
	case 0x69:
		return "the front buffer is larger than 1280x720"
	case 0x70:
		return "flushed before it ran"
	}
	if kind == qkScene {
		switch st {
		case 1:
			return "scene file or core slot could not be opened (no such scene, or the disk refused)"
		case 2:
			return "a core save or load is already in progress"
		}
	}
	return fmt.Sprintf("status %#x", st)
}

// ---- the grab

// grabCfg is the fetch's tunables (data/timings.tsv).
type grabCfg struct {
	Inflight int           // blocks asked for and not yet received
	Resend   time.Duration // ask again for a block that did not come in this time
	Total    time.Duration // give up after this long
	Run      int           // blocks per request datagram
}

// FetchGrab pulls grab gid (total bytes in blocks of bs) with op gblk and collects the gdata
// datagrams: asks in runs, at most Inflight blocks out, asks again for what is missing.
func (x *XL) FetchGrab(gid uint32, total, bs int, cfg grabCfg) ([]byte, error) {
	if bs <= 0 {
		bs = 1280
	}
	dataOp, err := x.op("gdata")
	if err != nil {
		return nil, err
	}
	reqOp, err := x.op("gblk")
	if err != nil {
		return nil, err
	}
	sink := &bulkSink{dataOp: dataOp, reqOp: reqOp, ch: make(chan bulkPkt, 4096)}
	x.sink.Store(sink)
	defer x.sink.Store(nil)
	nb := (total + bs - 1) / bs
	buf := make([]byte, total)
	got := make([]bool, nb)
	asked := make([]time.Time, nb)
	ngot := 0
	end := time.Now().Add(cfg.Total)
	timer := time.NewTimer(time.Hour)
	defer timer.Stop()
	for ngot < nb {
		if time.Now().After(end) {
			return nil, fmt.Errorf("picture fetch: %d of %d blocks after %v", ngot, nb, cfg.Total)
		}
		now := time.Now()
		infl := 0
		for i := 0; i < nb; i++ {
			if !got[i] && !asked[i].IsZero() && now.Sub(asked[i]) < cfg.Resend {
				infl++
			}
		}
		for infl < cfg.Inflight {
			first := -1
			for i := 0; i < nb; i++ {
				if !got[i] && (asked[i].IsZero() || now.Sub(asked[i]) >= cfg.Resend) {
					first = i
					break
				}
			}
			if first < 0 {
				break
			}
			cnt := 0
			for first+cnt < nb && cnt < cfg.Run && infl+cnt < cfg.Inflight && !got[first+cnt] && (asked[first+cnt].IsZero() || now.Sub(asked[first+cnt]) >= cfg.Resend) {
				asked[first+cnt] = now
				cnt++
			}
			pl := make([]byte, 12)
			binary.LittleEndian.PutUint32(pl, gid)
			binary.LittleEndian.PutUint32(pl[4:], uint32(first))
			binary.LittleEndian.PutUint16(pl[8:], uint16(cnt))
			x.sendRaw(reqOp, pl)
			infl += cnt
		}
		// collect for a short slice, then look again
		timer.Reset(20 * time.Millisecond)
		select {
		case p := <-sink.ch:
			if !timer.Stop() {
				select {
				case <-timer.C:
				default:
				}
			}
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
			return nil, errors.New("closed")
		}
	}
	return buf, nil
}

func (x *XL) takeBlock(p bulkPkt, dataOp byte, gid uint32, bs, total int, buf []byte, got []bool, ngot *int) error {
	if p.op != dataOp {
		if len(p.p) >= 4 && le32(p.p, 0) != 0 { // a refused gblk
			if st := le32(p.p, 0); st == qeNoGrab {
				return errors.New("the console's picture was replaced by a newer one before it was fetched")
			}
			return fmt.Errorf("the console refused the picture fetch: status %#x", le32(p.p, 0))
		}
		return nil
	}
	if len(p.p) < 12 || le32(p.p, 0) != gid {
		return nil
	}
	b := int(le32(p.p, 4))
	if b < 0 || b >= len(got) || got[b] {
		return nil
	}
	l := len(p.p) - 12
	if want := min(bs, total-b*bs); l != want {
		return nil
	}
	copy(buf[b*bs:], p.p[12:])
	got[b] = true
	*ngot++
	return nil
}
