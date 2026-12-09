package main

import (
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"sync/atomic"
	"time"
)

// The bulk path of the xl link (console side: src/dev/xl/xw.c, #629): ops job, poll, jobend,
// getreq / getdata and putdata / putsync, carrying jobs of the console's worker thread (ls, rm,
// df, hash, copy, rename, mkdir, put, get). Ops are found by name in the hello's op table.
//
// A job is submitted with an id the PC picks (unique, jobID below), polled until its state is 3
// (done) or 4 (failed, status in St). One job runs at a time. put and get move one stream (a
// bundle, see bundle.go) in blocks of the hello's block size; block b is stream bytes
// [b*bs, +bs). The console sizes files with FileNetworkOpenInformation (class 34), not class 5.

// The console's job commands (enum in xw.c).
const (
	jobLs     = 1
	jobRm     = 2
	jobDf     = 3
	jobHash   = 4
	jobCopy   = 5
	jobRename = 6
	jobPut    = 7
	jobGet    = 8
	jobMkdir  = 9
)

// Job states.
const (
	jobQueued  = 1
	jobRunning = 2
	jobDone    = 3
	jobFailed  = 4
)

// Console statuses of the bulk path (DPC replies 0x30-0x33, job results 0x40-0x4B).
const (
	stBusy     = 0x30
	stNoJob    = 0x31
	stNotReady = 0x32
	stNoWorker = 0x33
	stCRC      = 0x43
	stProt     = 0x46
)

var stNames = map[uint32]string{
	0x30: "busy (a job is running)", 0x31: "no such job", 0x32: "not ready", 0x33: "no worker thread (the console could not start it)",
	0x40: "no space (the disk keeps 64 MiB free)", 0x41: "folder full (700 entries)", 0x42: "bad name", 0x43: "crc mismatch (nothing was written)",
	0x44: "stalled 60 s", 0x45: "core save/load busy", 0x46: "protected name", 0x47: "bad stream", 0x48: "aborted", 0x49: "read error",
	0x4A: "write error", 0x4B: "bad command",
	0xC0000034: "file not found", 0xC000003A: "path not found", 0xC0000103: "not a folder", 0xC0000035: "name collision", 0xC0000101: "folder not empty",
	0xC0000022: "access denied", 0xC0000043: "file in use",
}

func stText(s uint32) string {
	if n, ok := stNames[s]; ok {
		return fmt.Sprintf("%s (%#x)", n, s)
	}
	return fmt.Sprintf("status %#x", s)
}

// JobError is a job the console ran and failed.
type JobError struct {
	Status uint32
	V0, V1 uint32
	Data   []byte
}

func (e *JobError) Error() string { return "the console failed the job: " + stText(e.Status) }

// notFound: the file or its folder is not there.
func (e *JobError) notFound() bool { return e.Status == 0xC0000034 || e.Status == 0xC000003A }

// jobSeq makes job ids unique across back-to-back commands: the console replays the stored result
// for a repeated id, so each process starts from the millisecond clock and counts up from there.
var jobSeq atomic.Uint32

func jobID() uint32 {
	for {
		v := jobSeq.Load()
		if v == 0 {
			jobSeq.CompareAndSwap(0, uint32(time.Now().UnixMilli()))
			continue
		}
		if n := v + 1; n != 0 && jobSeq.CompareAndSwap(v, n) {
			return n
		}
	}
}

// bulkCfg is data/timings.tsv for the bulk path.
type bulkCfg struct {
	PollEvery  time.Duration // between job polls
	BusyEvery  time.Duration // between submits while the job slot is busy
	Inflight   int           // at most this many get blocks asked for and not yet received (the console's transmit pool is 128 frames)
	Refill     int           // ask for more when fewer than this are outstanding
	ReqBlocks  int           // blocks per get request
	WinInit    int           // window (blocks per round): start, grow, floor, ceiling
	WinStep    int
	WinMin     int
	WinMax     int
	ShrinkPct  int           // a lossy round shrinks the window to this percent
	Round      time.Duration // a get round waits this long for the first data
	Quiet      time.Duration // and this long after each data block
	NotReady   time.Duration // pause when the console has not produced the blocks yet
	SyncWait   time.Duration // one put sync gives up after this (counted as a lossy round)
	IdleSleep  time.Duration // pause of a put round with nothing to send
	Stall      time.Duration // no progress for this long ends a transfer
	RamPiece   int           // ram capture: bytes per peek datagram
	RamInfl    int           // ram capture: peeks in flight
	MaxReqName int           // longest job request (names) the console takes
}

func loadBulkCfg(t Timings) (bulkCfg, error) {
	var c bulkCfg
	var err error
	ms := func(k string, d *time.Duration) {
		if err == nil {
			*d, err = t.Millis(k)
		}
	}
	in := func(k string, d *int) {
		if err == nil {
			*d, err = t.Int(k)
		}
	}
	ms("job_poll_ms", &c.PollEvery)
	ms("job_busy_ms", &c.BusyEvery)
	in("bulk_inflight", &c.Inflight)
	in("bulk_refill", &c.Refill)
	in("bulk_req_blocks", &c.ReqBlocks)
	in("bulk_win_init", &c.WinInit)
	in("bulk_win_step", &c.WinStep)
	in("bulk_win_min", &c.WinMin)
	in("bulk_win_max", &c.WinMax)
	in("bulk_shrink_pct", &c.ShrinkPct)
	ms("bulk_round_ms", &c.Round)
	ms("bulk_quiet_ms", &c.Quiet)
	ms("bulk_notready_ms", &c.NotReady)
	ms("bulk_sync_ms", &c.SyncWait)
	ms("bulk_idle_ms", &c.IdleSleep)
	if err == nil {
		c.Stall, err = t.Seconds("bulk_stall_s")
	}
	in("ram_piece", &c.RamPiece)
	in("ram_inflight", &c.RamInfl)
	in("job_req_max", &c.MaxReqName)
	return c, err
}

// ---- the get data sink

type bulkPkt struct {
	op byte
	p  []byte // payload after the header
	at time.Time
}

// bulkSink takes the datagrams of a get that are not replies to a pending command: the data
// blocks (op getdata) and the "not ready" answer of a getreq. It is installed for one transfer.
type bulkSink struct {
	dataOp, reqOp byte
	ch            chan bulkPkt
}

func (s *bulkSink) put(p bulkPkt) {
	select {
	case s.ch <- p:
	default: // full: a lost datagram, the round resends it
	}
}

// ---- jobs

// JobRes is a job's poll reply.
type JobRes struct {
	ID, State, St, Rdy, V0, V1 uint32
	Rxc, Comm, Ack, Prod       uint32 // the put / get cursors
	Data                       []byte // the result bytes of a finished job (listing, df)
}

// Submit sends a job and returns when the console has queued it. A busy job slot is retried
// (every BusyEvery) until the deadline: one job runs at a time.
func (x *XL) Submit(id uint32, cmd uint16, a0, a1 uint32, names []string, cfg bulkCfg, deadline time.Time) error {
	body := make([]byte, 16)
	binary.LittleEndian.PutUint16(body, cmd)
	binary.LittleEndian.PutUint32(body[4:], id)
	binary.LittleEndian.PutUint32(body[8:], a0)
	binary.LittleEndian.PutUint32(body[12:], a1)
	for i, n := range names {
		if i > 0 {
			body = append(body, 0)
		}
		body = append(body, n...)
	}
	if len(body)-16 > cfg.MaxReqName {
		return fmt.Errorf("the job request carries %d bytes of names, over the console's %d", len(body)-16, cfg.MaxReqName)
	}
	sawBusy := false
	for {
		res, err := x.callNamed("job", body, deadline)
		if err != nil {
			if sawBusy && errors.Is(err, errTimeout) {
				return errBusySlot
			}
			return err
		}
		st := uint32(0)
		if len(res.Payload) >= 4 {
			st = le32(res.Payload, 0)
		}
		switch st {
		case 0:
			return nil
		case stBusy:
			sawBusy = true
			if !time.Now().Add(cfg.BusyEvery).Before(deadline) {
				return errBusySlot
			}
			time.Sleep(cfg.BusyEvery)
		default:
			return fmt.Errorf("submit: %s", stText(st))
		}
	}
}

// Poll reads the state of job id.
func (x *XL) Poll(id uint32, deadline time.Time) (*JobRes, error) {
	res, err := x.callNamed("poll", binary.LittleEndian.AppendUint32(nil, id), deadline)
	if err != nil {
		return nil, err
	}
	p, err := check(res.Op, res)
	if err != nil {
		return nil, err
	}
	if len(p) < 48 {
		return nil, fmt.Errorf("poll reply of %d bytes is too short", len(p))
	}
	r := &JobRes{ID: id, State: le32(p, 8), St: le32(p, 12), Rdy: le32(p, 16), V0: le32(p, 20), V1: le32(p, 24),
		Rxc: le32(p, 32), Comm: le32(p, 36), Ack: le32(p, 40), Prod: le32(p, 44)}
	if rl := int(le32(p, 28)); rl > 0 && 48+rl <= len(p) {
		r.Data = append([]byte(nil), p[48:48+rl]...)
	}
	return r, nil
}

// xlStatusIs: err is a console status reply with this code.
func xlStatusIs(err error, code uint32) bool {
	var xe *xlError
	return errors.As(err, &xe) && xe.Code == code
}

// WaitJob polls until the job is done or failed, or (wantRdy) the console says the stream is
// ready. A failed job comes back as the result and a *JobError.
func (x *XL) WaitJob(id uint32, wantRdy bool, cfg bulkCfg, deadline time.Time) (*JobRes, error) {
	for {
		r, err := x.Poll(id, deadline)
		if err != nil {
			return nil, err
		}
		if r.State == jobFailed {
			return r, &JobError{Status: r.St, V0: r.V0, V1: r.V1, Data: r.Data}
		}
		if r.State == jobDone || (wantRdy && r.Rdy == 1) {
			return r, nil
		}
		if !time.Now().Add(cfg.PollEvery).Before(deadline) {
			return nil, errTimeout
		}
		time.Sleep(cfg.PollEvery)
	}
}

// RunJob submits a small job (ls, rm, df, hash, copy, rename, mkdir) under a fresh id and waits for it.
func (x *XL) RunJob(cmd uint16, a0, a1 uint32, names []string, cfg bulkCfg, deadline time.Time) (*JobRes, error) {
	id := jobID()
	if err := x.Submit(id, cmd, a0, a1, names, cfg, deadline); err != nil {
		return nil, err
	}
	return x.WaitJob(id, false, cfg, deadline)
}

// JobEnd aborts a running job (a .tmp file is deleted) or frees a finished one. Best effort.
func (x *XL) JobEnd(id uint32, deadline time.Time) {
	x.callNamed("jobend", binary.LittleEndian.AppendUint32(nil, id), deadline)
}

// ---- transfer statistics

type xferStats struct {
	Bytes                          int64
	Dur                            time.Duration
	Sent, Resent                   int // blocks
	Rounds, Lossy, Short, NotReady int
	WMin, WMax, WEnd               int
	RTTMin, RTTMax, RTTSum         time.Duration
	RTTN                           int
}

func (s *xferStats) rtt(d time.Duration) {
	if s.RTTN == 0 || d < s.RTTMin {
		s.RTTMin = d
	}
	if d > s.RTTMax {
		s.RTTMax = d
	}
	s.RTTSum += d
	s.RTTN++
}

func (s *xferStats) win(w int) {
	if s.WMin == 0 || w < s.WMin {
		s.WMin = w
	}
	if w > s.WMax {
		s.WMax = w
	}
	s.WEnd = w
}

func (s *xferStats) MBps() float64 {
	if s.Dur <= 0 {
		return 0
	}
	return float64(s.Bytes) / s.Dur.Seconds() / 1e6
}

func (s *xferStats) ResentPct() float64 {
	if s.Sent == 0 {
		return 0
	}
	return 100 * float64(s.Resent) / float64(s.Sent)
}

func (s *xferStats) String() string {
	avg := time.Duration(0)
	if s.RTTN > 0 {
		avg = s.RTTSum / time.Duration(s.RTTN)
	}
	return fmt.Sprintf("%d B in %.2f s = %.2f MB/s; %.1f%% of blocks re-sent; rtt min/avg/max %v/%v/%v; window %d..%d; rounds %d (lossy %d, console tx short %d, not ready %d)",
		s.Bytes, s.Dur.Seconds(), s.MBps(), s.ResentPct(), s.RTTMin.Round(time.Microsecond), avg.Round(time.Microsecond), s.RTTMax.Round(time.Microsecond),
		s.WMin, s.WMax, s.Rounds, s.Lossy, s.Short, s.NotReady)
}

func (s *xferStats) json() map[string]any {
	avg := time.Duration(0)
	if s.RTTN > 0 {
		avg = s.RTTSum / time.Duration(s.RTTN)
	}
	return map[string]any{"bytes": s.Bytes, "seconds": s.Dur.Seconds(), "mb_per_s": s.MBps(), "resent_pct": s.ResentPct(), "blocks": s.Sent, "resent_blocks": s.Resent,
		"rtt_min_ms": ms(s.RTTMin), "rtt_avg_ms": ms(avg), "rtt_max_ms": ms(s.RTTMax), "rounds": s.Rounds, "lossy_rounds": s.Lossy, "tx_short_rounds": s.Short,
		"not_ready": s.NotReady, "window_min": s.WMin, "window_max": s.WMax}
}

func (c bulkCfg) nextWin(w int, lossy bool) int {
	if lossy {
		if w = w * c.ShrinkPct / 100; w < c.WinMin {
			w = c.WinMin
		}
		return w
	}
	if w += c.WinStep; w > c.WinMax {
		w = c.WinMax
	}
	return w
}

// sendRaw sends one datagram that is not a command with a reply to wait for (a put block, a get
// request): a fresh sequence, no pending entry, no resend of its own.
func (x *XL) sendRaw(op byte, payload []byte) {
	x.send(buildPkt(op, x.session, x.seq.Add(1), payload), 0, false)
}

// ---- get

// getStream pulls the console's get stream of job id (total bytes, block size bs) in rounds of
// W blocks: ask for the blocks of the window in ranges, never more than cfg.Inflight outstanding
// (the console's transmit pool holds 128 frames: a burst of 128+ overran it), resend what is
// missing, grow the window by WinStep after a clean round, shrink it after a lossy one (Wi-Fi loss
// is not congestion) and not at all after a console transmit shortfall. consume gets the stream
// bytes strictly in order.
func (x *XL) getStream(id uint32, total, bs int, cfg bulkCfg, consume func([]byte) error, st *xferStats, deadline time.Time) error {
	dataOp, err := x.op("getdata")
	if err != nil {
		return err
	}
	reqOp, err := x.op("getreq")
	if err != nil {
		return err
	}
	sink := &bulkSink{dataOp: dataOp, reqOp: reqOp, ch: make(chan bulkPkt, 8192)}
	x.sink.Store(sink)
	defer x.sink.Store(nil)
	nblk := (total + bs - 1) / bs
	blocks := make([][]byte, cfg.WinMax)
	W, ack := cfg.WinInit, 0
	lastProg := time.Now()
	var txd uint32
	timer := time.NewTimer(time.Hour)
	defer timer.Stop()
	askAck := func(first, cnt int) {
		pl := make([]byte, 16)
		binary.LittleEndian.PutUint32(pl, id)
		binary.LittleEndian.PutUint32(pl[4:], uint32(first))
		binary.LittleEndian.PutUint16(pl[8:], uint16(cnt))
		binary.LittleEndian.PutUint32(pl[12:], uint32(ack))
		x.sendRaw(reqOp, pl)
	}
	for ack < nblk {
		end := min(ack+W, nblk)
		for i := range blocks[:end-ack] {
			blocks[i] = nil
		}
		st.win(W)
		st.Rounds++
		lossy, short := false, false
		for attempt := 0; ; attempt++ {
			var miss []int
			for b := ack; b < end; b++ {
				if blocks[b-ack] == nil {
					miss = append(miss, b)
				}
			}
			if len(miss) == 0 {
				break
			}
			if time.Since(lastProg) > cfg.Stall {
				return fmt.Errorf("get stalled at block %d of %d: no progress for %v: %w", ack, nblk, cfg.Stall, errTimeout)
			}
			if !deadline.IsZero() && time.Now().After(deadline) {
				return errTimeout
			}
			tReq, txdBefore := time.Now(), txd
			next, inflight := 0, 0
			sendMore := func() {
				for next < len(miss) && inflight < cfg.Inflight {
					j := next + 1
					for j < len(miss) && miss[j] == miss[j-1]+1 && j-next < cfg.ReqBlocks && inflight+j-next < cfg.Inflight {
						j++
					}
					askAck(miss[next], j-next)
					inflight += j - next
					next = j
				}
			}
			sendMore()
			if attempt == 0 {
				st.Sent += len(miss)
			} else {
				st.Resent += len(miss)
			}
			got, first, notrdy := 0, true, false
			var prod uint32
			dl := time.Now().Add(cfg.Round)
		recv:
			for got < len(miss) {
				var p bulkPkt
				select {
				case p = <-sink.ch:
				default:
					rem := time.Until(dl)
					if rem <= 0 {
						break recv
					}
					timer.Reset(rem)
					select {
					case p = <-sink.ch:
						if !timer.Stop() {
							select {
							case <-timer.C:
							default:
							}
						}
					case <-timer.C:
						break recv
					case <-x.done:
						return net.ErrClosed
					}
				}
				switch {
				case p.op == dataOp && len(p.p) >= 12 && le32(p.p, 0) == id:
					b := int(le32(p.p, 4))
					txd = le32(p.p, 8)
					if b < 0 || b >= nblk || len(p.p)-12 != min(bs, total-b*bs) {
						continue
					}
					if first {
						st.rtt(p.at.Sub(tReq))
						first = false
					}
					if b >= ack && b < end && blocks[b-ack] == nil {
						blocks[b-ack] = p.p[12:]
						got++
						inflight--
						if inflight <= cfg.Refill {
							sendMore()
						}
						lastProg = time.Now()
					}
					dl = time.Now().Add(cfg.Quiet)
				case p.op == reqOp && len(p.p) >= 4:
					switch s := le32(p.p, 0); {
					case s == stNoJob:
						return fmt.Errorf("get: the console has no such job any more (it ended or timed out)")
					case s == stNotReady && len(p.p) >= 24:
						notrdy = true
						prod = le32(p.p, 8)
						txd = le32(p.p, 16)
						if le32(p.p, 20) != 0 {
							short = true
						}
						if d := time.Now().Add(20 * time.Millisecond); d.Before(dl) {
							dl = d
						}
					}
				}
			}
			still, stillAny := 0, 0
			for _, b := range miss {
				if blocks[b-ack] == nil {
					stillAny++
					if !(notrdy && uint32(b) >= prod) {
						still++
					}
				}
			}
			if stillAny == 0 {
				break
			}
			if notrdy && still == 0 { // the worker has not produced those blocks yet: wait, it is not a loss
				st.NotReady++
				time.Sleep(cfg.NotReady)
				continue
			}
			if txd != txdBefore || short {
				short = true // the console's own transmit pool ran dry: not path loss
			} else {
				lossy = true
			}
		}
		for _, b := range blocks[:end-ack] {
			if err := consume(b); err != nil {
				return err
			}
		}
		ack = end
		if short {
			st.Short++
		}
		if lossy {
			st.Lossy++
		}
		if !short {
			W = cfg.nextWin(W, lossy)
		}
	}
	for i := 0; i < 3; i++ { // the final ack lets the worker finish and close its files
		askAck(0, 0)
		time.Sleep(5 * time.Millisecond)
	}
	return nil
}

// ---- put

// putStream sends the stream src (total bytes) to the console's put job id, in rounds: send the
// blocks of the window that the console does not hold, then one sync says how far it got (rxc, the
// contiguous prefix, comm, what the worker consumed, and a 256-block gap bitmap from rxc). A lost
// block is therefore resent by the next round and a duplicate is ignored by the console. ring is
// the console's ring size in blocks. A resumed job starts from the console's own cursors.
func (x *XL) putStream(id uint32, src io.ReaderAt, total, bs, ring int, cfg bulkCfg, st *xferStats, deadline time.Time) error {
	dataOp, err := x.op("putdata")
	if err != nil {
		return err
	}
	syncOp, err := x.op("putsync")
	if err != nil {
		return err
	}
	nblk := (total + bs - 1) / bs
	have := make([]bool, nblk)
	rxc, comm, W := 0, 0, cfg.WinInit
	lastProg := time.Now()
	buf := make([]byte, 8+bs)
	sync := func() (*xlResult, []byte, error) {
		d := time.Now().Add(cfg.SyncWait)
		if !deadline.IsZero() && deadline.Before(d) {
			d = deadline
		}
		res, err := x.Call(syncOp, binary.LittleEndian.AppendUint32(nil, id), d)
		if err != nil {
			return nil, nil, err
		}
		p, err := check(res.Op, res)
		if err != nil {
			return nil, nil, err
		}
		if len(p) < 68 {
			return nil, nil, fmt.Errorf("put sync reply of %d bytes is too short", len(p))
		}
		return &res, p, nil
	}
	absorb := func(p []byte) error {
		if le32(p, 8) == jobFailed {
			return &JobError{Status: le32(p, 12)}
		}
		nrx, ncomm := int(le32(p, 20)), int(le32(p, 24))
		if nrx > rxc || ncomm > comm {
			lastProg = time.Now()
		}
		for b := 0; b < nrx && b < nblk; b++ {
			have[b] = true
		}
		for i := 0; i < 256; i++ {
			if b := nrx + i; b < nblk {
				have[b] = p[36+i/8]>>(uint(i)&7)&1 != 0
			}
		}
		rxc, comm = nrx, ncomm
		return nil
	}
	if _, p, err := sync(); err == nil { // a resumed job: where the console is
		if err := absorb(p); err != nil {
			return err
		}
	} else if !errors.Is(err, errTimeout) {
		return err
	}
	for rxc < nblk {
		limit := min(nblk, rxc+W, comm+ring)
		var toSend []int
		for b := rxc; b < limit; b++ {
			if !have[b] {
				toSend = append(toSend, b)
			}
		}
		st.win(W)
		st.Rounds++
		for _, b := range toSend {
			lo, hi := b*bs, min((b+1)*bs, total)
			binary.LittleEndian.PutUint32(buf, id)
			binary.LittleEndian.PutUint32(buf[4:], uint32(b))
			if _, err := src.ReadAt(buf[8:8+hi-lo], int64(lo)); err != nil && !(errors.Is(err, io.EOF) && hi-lo > 0) {
				return fmt.Errorf("reading block %d of the stream: %w", b, err)
			}
			x.sendRaw(dataOp, buf[:8+hi-lo])
		}
		st.Sent += len(toSend)
		if faultAbort > 0 && st.Sent >= faultAbort {
			return errFault
		}
		t0 := time.Now()
		_, p, err := sync()
		if err != nil {
			if !errors.Is(err, errTimeout) {
				return err
			}
			st.Lossy++
			W = cfg.nextWin(W, true)
			if time.Since(lastProg) > cfg.Stall {
				return fmt.Errorf("put stalled at block %d of %d: no progress for %v: %w", rxc, nblk, cfg.Stall, errTimeout)
			}
			if !deadline.IsZero() && time.Now().After(deadline) {
				return errTimeout
			}
			continue
		}
		st.rtt(time.Since(t0))
		if err := absorb(p); err != nil {
			return err
		}
		miss := 0
		for _, b := range toSend {
			if !have[b] {
				miss++
			}
		}
		if len(toSend) == 0 {
			time.Sleep(cfg.IdleSleep) // the ring is full: the worker is writing
		}
		if miss > 0 {
			st.Lossy++
			st.Resent += miss
			W = cfg.nextWin(W, true)
		} else {
			W = cfg.nextWin(W, false)
		}
		if time.Since(lastProg) > cfg.Stall {
			return fmt.Errorf("put stalled at block %d of %d: no progress for %v: %w", rxc, nblk, cfg.Stall, errTimeout)
		}
	}
	return nil
}

var errBusySlot = errors.New("the console's job slot stayed busy: an earlier transfer is still running (it ends after 60 s without progress; xbx put --resume continues a put)")
