package main

import (
	"bytes"
	"encoding/binary"
	"hash/crc32"
	"net"
	"os"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestMain(m *testing.M) {
	os.Setenv("XBX_GC", "off")
	// #823: the verify window of toggle is a timeout the fake console either meets in 120 ms or never meets
	timingsOverride = map[string]string{"toggle_verify_ms": "500"}
	installProofGap = 60 * time.Millisecond
	framesPoll = 30 * time.Millisecond
	stuckEvery = 200 * time.Millisecond
	timingsOverride["deploy_hello_ms"] = "50"
	timingsOverride["menu_after_press_ms"] = "40" // the fake console moves on at once
	timingsOverride["ensure_menu_ms"] = "100"
	timingsOverride["menu_gap_frames"] = "10" // the fake console's carousel never slides
	os.Exit(m.Run())
}

// fakeXL is a console that speaks the xl wire format over loopback: the hello (with the op
// names and the bulk geometry), status, peek, poke, cpoke and reboot, and the bulk path of
// xw.c (ops 7 .. 13: jobs on an in-memory disk, the get block server, the put block sink with
// its gap bitmap, bundles with a crc check). It keeps the console's reply cache (32 slots per
// session keyed by seq&31, replies over 176 bytes and ops 8 and >= 10 not cached) and loses
// datagrams in both directions when told. The client under test is the real one.
type fakeXL struct {
	conn *net.UDPConn
	mu   sync.Mutex
	mem  []byte // base fakeBase
	sess map[uint32]*fakeSess

	execs, pokes, rx, sent, reboots atomic.Int64
	dropReq                         func(n int64) bool // drop request datagram number n
	dropRep                         func(n int64) bool // drop reply / data datagram number n
	tag                             string
	boot                            uint32
	presents                        uint32
	onPoke                          func(addr uint32, d []byte)
	down                            atomic.Bool // a rebooting console: silent

	// the disk and the worker
	files      map[string][]byte
	job        fakeJob
	putBlks    atomic.Int64 // put blocks stored
	corrupt    atomic.Bool  // flip a byte of the next put: the console's crc check must refuse it
	stallPut   func(blk int) bool
	onBoot     func(f *fakeXL, file string) // called at a reboot (file "") or launch request
	freeze     atomic.Bool                  // Presents stop advancing
	lstat      uint32                       // the launch word of the status tail
	helloProto uint16
	// extra answers ops the base fake does not know (the frame queue: queue_test.go)
	extra    func(f *fakeXL, op byte, session, seq uint32, q []byte, reply func(byte, []byte) []byte) ([][]byte, bool)
	mapName  string   // the map name of the status reply ("" = b30)
	extraOps []string // op names after the base ones (the frame queue)

	midRename  func(target string) bool         // true: cut between the two renames of the collision path
	oldGuard   bool                             // the console predates #793: a rename onto default.xbe is protected
	kernel     []byte                           // the bytes a peek of 0x80010000 answers (nil: unreadable)
	renameFail map[string]uint32                // lower-case rename target -> the job status the console fails it with
	afterJob   func(cmd uint32, names []string) // called under the lock when a small job (not put / get) has run
}

type fakeEnt struct {
	seq uint32
	d   []byte
}

type fakeSess struct{ c [32]fakeEnt }

type fakeJob struct {
	id, state, cmd, st, rdy, v0, v1 uint32
	res                             []byte
	// put
	total, nblk, rxc, comm int
	got                    map[int][]byte
	expect                 int
	// get
	stream []byte
	ack    int
}

const (
	fakeBase = 0x10000
	fakeBS   = 1280
	fakeRB   = 768
)

var fakeOps = []string{"hello", "status", "peek", "poke", "cpoke", "reboot", "job", "poll", "jobend", "getreq", "getdata", "putdata", "putsync", "launch"}

func newFakeXL(t *testing.T) *fakeXL {
	c, err := net.ListenUDP("udp4", &net.UDPAddr{IP: loop})
	if err != nil {
		t.Fatal(err)
	}
	f := &fakeXL{conn: c, mem: make([]byte, 0x1000), sess: map[uint32]*fakeSess{}, tag: "tfake", boot: 0xB007, files: map[string][]byte{}}
	go f.serve()
	t.Cleanup(func() { c.Close() })
	return f
}

func (f *fakeXL) addr() *net.UDPAddr { return f.conn.LocalAddr().(*net.UDPAddr) }

func (f *fakeXL) inMem(a uint32, l int) bool {
	return a >= fakeBase && int(a-fakeBase)+l <= len(f.mem) && l >= 0
}

func (f *fakeXL) emit(b []byte, to *net.UDPAddr) {
	sn := f.sent.Add(1)
	if f.dropRep != nil && f.dropRep(sn) {
		return
	}
	f.conn.WriteToUDP(b, to)
}

func (f *fakeXL) serve() {
	buf := make([]byte, 2048)
	for {
		n, from, err := f.conn.ReadFromUDP(buf)
		if err != nil {
			return
		}
		if f.down.Load() {
			continue
		}
		rn := f.rx.Add(1)
		if f.dropReq != nil && f.dropReq(rn) {
			continue
		}
		d := append([]byte(nil), buf[:n]...)
		if n < xlHdr || string(d[:4]) != "XLNK" {
			continue
		}
		op, session, seq := d[5], le32(d, 8), le32(d, 12)
		f.mu.Lock()
		reps := f.handle(op, session, seq, d[xlHdr:], from)
		f.mu.Unlock()
		for _, r := range reps {
			f.emit(r, from)
		}
	}
}

func put32(b []byte, v uint32) []byte { return binary.LittleEndian.AppendUint32(b, v) }
func put16(b []byte, v uint16) []byte { return binary.LittleEndian.AppendUint16(b, v) }

// protected mirrors xw.c xw_prot (wr false: rm / rename source, true: a write target).
func (f *fakeXL) protected(name string, wr bool) bool {
	l := strings.ToLower(name)
	first := strings.SplitN(l, "/", 2)[0]
	for _, d := range []string{"maps", "bink", "xdemos", "_resources", "default.xbe", "default.tbn", "fanart.jpg", "icon.png"} {
		if first == d {
			return true
		}
	}
	if !strings.Contains(l, "/") && strings.HasPrefix(l, "default") { // xw_prot: any root name starting with "default"
		return true
	}
	if !wr && !strings.Contains(l, "/") {
		for _, d := range []string{"dev.xbe", "good.xbe", "rescue.xbe", "halo_hd.ini", "ini.old"} {
			if l == d {
				return true
			}
		}
	}
	return false
}

// protectedRenameTarget is xw_prot mode 2 (#793): the target of a rename may be exactly default.xbe in the root.
func (f *fakeXL) protectedRenameTarget(name string) bool {
	if strings.EqualFold(name, "default.xbe") && !f.oldGuard {
		return false
	}
	return f.protected(name, true)
}

// handle runs one request and returns the datagrams to send (replies, or get data blocks).
func (f *fakeXL) handle(op byte, session, seq uint32, q []byte, from *net.UDPAddr) [][]byte {
	reply := func(o byte, p []byte) []byte {
		h := buildPkt(o, session, seq, p)
		binary.LittleEndian.PutUint16(h[6:], 1)
		return h
	}
	s := f.sess[session]
	if op == opHello {
		if s == nil {
			f.sess[session] = &fakeSess{}
			s = f.sess[session]
		}
	} else if s == nil {
		return [][]byte{reply(op, put32(nil, xlENoSess))}
	}
	nocache := op == 8 || op >= 10
	if !nocache {
		if e := &s.c[seq&31]; e.d != nil && e.seq == seq {
			return [][]byte{e.d}
		}
	}
	f.execs.Add(1)
	r := make([]byte, 4, 1400)
	switch op {
	case opHello:
		r = put32(r, f.boot)
		pv := uint16(1)
		if f.helloProto != 0 {
			pv = f.helloProto
		}
		r = put16(r, pv)
		r = put16(r, 1400)
		r = put32(r, 1400)
		r = append(r, q[:4]...)
		r = put32(r, 3)
		tag := make([]byte, 24)
		copy(tag, f.tag)
		r = append(r, tag...)
		ops := append(append([]string{}, fakeOps...), f.extraOps...)
		r = put16(r, uint16(len(ops)))
		for i, n := range ops {
			r = append(r, byte(i+1))
			r = append(r, n...)
			r = append(r, 0)
		}
		r = put16(r, 4)
		for _, v := range []uint32{fakeBase + 0x800, fakeBase + 0x900, 0, 0, 0, 0, 0, 0} {
			r = put32(r, v)
		}
		r = put16(r, fakeBS)
		r = put16(r, fakeRB)
	case 2: // status
		if !f.freeze.Load() {
			f.presents += 7
		}
		r = put32(r, f.presents)
		r = put32(r, 200)
		r = put32(r, 300)
		r = put32(r, 1)
		r = put32(r, f.boot)
		m := make([]byte, 32)
		if f.mapName != "" {
			copy(m, f.mapName)
		} else {
			copy(m, "b30")
		}
		r = append(r, m...)
		for i := uint32(0); i < 10; i++ {
			r = put32(r, 1000+i)
		}
		for len(r) < 272 {
			r = append(r, 0)
		}
		r = put32(r, f.lstat)
	case 3: // peek
		cnt := int(le16(q, 0))
		r = put16(r, uint16(cnt))
		r = put16(r, 0)
		for k := 0; k < cnt; k++ {
			a, l := le32(q, 4+8*k), int(le16(q, 8+8*k))
			if a == 0x80010000 && f.kernel != nil && l <= len(f.kernel) {
				r = put16(r, 0)
				r = put16(r, uint16(l))
				r = append(r, f.kernel[:l]...)
			} else if f.inMem(a, l) {
				r = put16(r, 0)
				r = put16(r, uint16(l))
				r = append(r, f.mem[a-fakeBase:int(a-fakeBase)+l]...)
			} else {
				r = put16(r, 1)
				r = put16(r, 0)
			}
		}
	case 4: // poke
		cnt := int(le16(q, 0))
		r = put16(r, uint16(cnt))
		r = put16(r, 0)
		o := 4
		for k := 0; k < cnt; k++ {
			a, l := le32(q, o), int(le16(q, o+4))
			d := q[o+8 : o+8+l]
			o += 8 + l
			st := uint16(0)
			switch {
			case l == 0:
				st = 3
			case a < fakeBase+0x900 && a+uint32(l) > fakeBase+0x800:
				st = 1
			case !f.inMem(a, l):
				st = 2
			default:
				copy(f.mem[a-fakeBase:], d)
				f.pokes.Add(1)
				if f.onPoke != nil {
					f.onPoke(a, d)
				}
			}
			r = put16(r, st)
		}
		for len(r)%4 != 0 {
			r = append(r, 0)
		}
	case 5: // cpoke
		a, l := le32(q, 0), int(le16(q, 4))
		st := uint32(0)
		if !f.inMem(a, l) {
			st = 2
		} else {
			copy(f.mem[a-fakeBase:], q[8:8+l])
		}
		r = r[:0]
		r = put32(r, st)
		r = put16(r, uint16(l))
		r = put16(r, 0)
		if st == 0 {
			r = append(r, f.mem[a-fakeBase:int(a-fakeBase)+l]...)
		}
	case 6: // reboot
		if string(q[:4]) != "BOOT" || (len(q) >= 8 && le32(q, 4) != 0) {
			r = put32(r[:0], xlEBad)
			break
		}
		f.reboots.Add(1)
		if f.onBoot != nil {
			go f.onBoot(f, "")
		}
	case 14: // launch NAME
		if name := strings.TrimRight(string(q), "\x00"); f.files[name] == nil {
			f.lstat = 0x54 // the file does not open: no reboot
		} else {
			f.lstat = 1
			f.reboots.Add(1)
			if f.onBoot != nil {
				go f.onBoot(f, name)
			}
		}
	case 7:
		r = f.opJob(q)
	case 8:
		r = f.opPoll(q)
	case 9:
		r = f.opJend(q)
	case 10:
		out, rep := f.opGetreq(q, session, seq)
		var all [][]byte
		for _, d := range out {
			all = append(all, d)
		}
		if rep != nil {
			all = append(all, reply(op, rep))
		}
		return all
	case 12:
		f.opPutdata(q)
		return nil
	case 13:
		r = f.opPutsync(q)
	default:
		if f.extra != nil {
			if out, ok := f.extra(f, op, session, seq, q, reply); ok {
				return out
			}
		}
		r = put32(nil, xlEOp)
	}
	rep := reply(op, r)
	if !nocache && len(rep) <= 176 {
		s.c[seq&31] = fakeEnt{seq, rep}
	}
	return [][]byte{rep}
}

func (f *fakeXL) jobHdr(id uint32) []byte {
	j := &f.job
	r := put32(nil, 0)
	r = put32(r, id)
	r = put32(r, j.state)
	r = put32(r, j.st)
	return put32(r, j.rdy)
}

func (f *fakeXL) opJob(q []byte) []byte {
	j := &f.job
	cmd, id, a0, a1 := uint32(le16(q, 0)), le32(q, 4), le32(q, 8), le32(q, 12)
	if j.id == id && j.state != 0 {
		return f.jobHdr(id)
	}
	if j.state == jobQueued || j.state == jobRunning {
		return put32(nil, stBusy)
	}
	*j = fakeJob{id: id, cmd: cmd, state: jobRunning}
	var names []string
	if len(q) > 16 {
		names = strings.Split(string(q[16:]), "\x00")
	}
	switch cmd {
	case jobPut:
		j.total, j.expect = int(a0), int(a1)
		j.nblk = (j.total + fakeBS - 1) / fakeBS
		j.got = map[int][]byte{}
		j.rdy = 1
	case jobGet:
		var st []byte
		for _, n := range names {
			d, ok := f.files[n]
			if !ok {
				j.state, j.st, j.v0 = jobFailed, 0xC0000034, 0
				return f.jobHdr(id)
			}
			st = append(st, bundleRec(n, d)...)
		}
		e := make([]byte, 16)
		copy(e, "XLBE")
		binary.LittleEndian.PutUint32(e[4:], uint32(len(names)))
		j.stream = append(st, e...)
		j.total, j.nblk = len(j.stream), (len(j.stream)+fakeBS-1)/fakeBS
		j.v0, j.v1, j.rdy = uint32(j.total), uint32(len(names)), 1
	default:
		f.runSmall(j, a0, a1, names)
	}
	return f.jobHdr(id)
}

func bundleRec(name string, d []byte) []byte {
	h := make([]byte, 16)
	copy(h, "XLBF")
	binary.LittleEndian.PutUint32(h[4:], uint32(len(d)))
	binary.LittleEndian.PutUint16(h[8:], uint16(len(name)))
	o := append(h, name...)
	for len(o)%4 != 0 {
		o = append(o, 0)
	}
	o = append(o, d...)
	for len(o)%4 != 0 {
		o = append(o, 0)
	}
	return put32(o, crc32.ChecksumIEEE(d))
}

func (f *fakeXL) runSmall(j *fakeJob, a0, a1 uint32, names []string) {
	if len(names) == 0 {
		names = []string{""}
	}
	fail := func(st uint32) { j.state, j.st = jobFailed, st }
	if f.afterJob != nil {
		defer f.afterJob(j.cmd, names)
	}
	j.state = jobDone
	switch j.cmd {
	case jobLs:
		dir := names[0]
		if dir == "." {
			dir = ""
		}
		prefix := dir
		if prefix != "" {
			prefix += "/"
		}
		seen := map[string]bool{}
		var ents []string
		for n := range f.files {
			if !strings.HasPrefix(n, prefix) {
				continue
			}
			rest := n[len(prefix):]
			if i := strings.IndexByte(rest, '/'); i >= 0 {
				rest = rest[:i] + "/"
			}
			if !seen[rest] {
				seen[rest] = true
				ents = append(ents, rest)
			}
		}
		if dir != "" && len(ents) == 0 {
			if _, isFile := f.files[dir]; isFile {
				fail(0xC0000103)
			} else {
				fail(0xC0000034)
			}
			return
		}
		sort.Strings(ents)
		cnt, more := 0, 0
		for i, e := range ents {
			if i < int(a0) {
				continue
			}
			name, attr, size := e, uint32(0x80), uint32(0)
			if strings.HasSuffix(e, "/") {
				name, attr = strings.TrimSuffix(e, "/"), 0x10
			} else {
				size = uint32(len(f.files[prefix+e]))
			}
			rec := put32(nil, size)
			rec = put32(rec, attr)
			rec = put32(rec, 0)
			rec = put32(rec, 0)
			rec = put32(rec, uint32(len(name)))
			rec = append(rec, name...)
			for len(rec)%4 != 0 {
				rec = append(rec, 0)
			}
			if len(j.res)+len(rec) > 1200 {
				more = 1
				break
			}
			j.res = append(j.res, rec...)
			cnt++
		}
		j.v0, j.v1 = uint32(cnt), uint32(more)
	case jobRm:
		if f.protected(names[0], false) {
			fail(stProt)
			return
		}
		if a0&1 == 0 {
			for k := range f.files { // a folder named without -d: the real console says FILE_IS_A_DIRECTORY
				if strings.HasPrefix(k, names[0]+"/") {
					fail(0xC00000BA)
					return
				}
			}
		}
		if _, ok := f.files[names[0]]; !ok && a0&1 == 0 {
			fail(0xC0000034)
			return
		}
		delete(f.files, names[0])
	case jobDf:
		free := uint64(1) << 30
		j.v0, j.v1 = uint32(free), uint32(free>>32)
		tot := uint64(8) << 30
		j.res = put32(put32(nil, uint32(tot)), uint32(tot>>32))
	case jobHash:
		d, ok := f.files[names[0]]
		if !ok {
			fail(0xC0000034)
			return
		}
		j.v0, j.v1 = crc32.ChecksumIEEE(d), uint32(len(d))
	case jobRename:
		if a0&1 != 0 { // a folder: every file below it moves
			var moved []string
			for k := range f.files {
				if strings.HasPrefix(k, names[0]+"/") {
					moved = append(moved, k)
				}
			}
			if len(moved) == 0 || f.protected(names[0], false) || f.protected(names[1], true) {
				fail(0xC0000034)
				return
			}
			for _, k := range moved {
				f.files[names[1]+k[len(names[0]):]] = f.files[k]
				delete(f.files, k)
			}
			return
		}
		d, ok := f.files[names[0]]
		if !ok {
			fail(0xC0000034)
			return
		}
		if f.protected(names[0], false) && !strings.EqualFold(names[0], "test.xbe") || f.protectedRenameTarget(names[1]) {
			fail(stProt)
			return
		}
		if st, ok := f.renameFail[strings.ToLower(names[1])]; ok { // the kernel / console refused the rename (in use, cut in the middle)
			if st == 0xC0F0004C { // xw_rename_over: the old file moved aside, the move back failed
				if old, had := f.files[names[1]]; had {
					f.files[names[1]+".old"] = old
					delete(f.files, names[1])
				}
			}
			fail(st)
			return
		}
		if old, had := f.files[names[1]]; had { // the kernel refuses to replace: xw_rename_over takes the collision path
			delete(f.files, names[1]+".old") // a stale <dst>.old goes first
			f.files[names[1]+".old"] = old   // the old file -> <dst>.old
			delete(f.files, names[1])
			if f.midRename != nil && f.midRename(names[1]) { // power or link cut between the two renames: dst is missing, the new file is still at its own name
				fail(0x48)
				return
			}
			f.files[names[1]] = d // the new file -> dst
			delete(f.files, names[0])
			delete(f.files, names[1]+".old") // done: the old copy goes
			return
		}
		f.files[names[1]] = d
		delete(f.files, names[0])
	case jobCopy:
		d, ok := f.files[names[0]]
		if !ok {
			fail(0xC0000034)
			return
		}
		if f.protected(names[1], true) {
			fail(stProt)
			return
		}
		f.files[names[1]] = append([]byte(nil), d...)
		j.v0, j.v1 = crc32.ChecksumIEEE(d), uint32(len(d))
	default:
		fail(0x4B)
	}
}

func (f *fakeXL) opPoll(q []byte) []byte {
	j := &f.job
	if j.id != le32(q, 0) || j.state == 0 {
		return put32(nil, stNoJob)
	}
	r := f.jobHdr(j.id)
	r = put32(r, j.v0)
	r = put32(r, j.v1)
	rl := 0
	if j.state >= jobDone {
		rl = len(j.res)
	}
	r = put32(r, uint32(rl))
	r = put32(r, uint32(j.rxc))
	r = put32(r, uint32(j.comm))
	r = put32(r, uint32(j.ack))
	r = put32(r, uint32(j.nblk))
	if rl > 0 {
		r = append(r, j.res...)
	}
	return r
}

func (f *fakeXL) opJend(q []byte) []byte {
	j := &f.job
	if j.id != le32(q, 0) || j.state == 0 {
		return put32(nil, stNoJob)
	}
	if j.state >= jobDone {
		j.state = 0
	} else {
		j.state, j.st = jobFailed, 0x48
	}
	return f.jobHdr(le32(q, 0))
}

// opGetreq: payload {job, first block, u16 count, u16 0, ack}: the blocks go out as op 11
// datagrams {job, block, tx drops} + the block; a block not produced gets one "not ready" reply.
func (f *fakeXL) opGetreq(q []byte, session, seq uint32) (data [][]byte, rep []byte) {
	j := &f.job
	id, first, cnt, ack := le32(q, 0), int(le32(q, 4)), int(le16(q, 8)), int(le32(q, 12))
	if j.id != id || j.cmd != jobGet || j.state != jobRunning {
		r := f.jobHdr(id)
		binary.LittleEndian.PutUint32(r, stNoJob)
		return nil, r
	}
	if ack > j.ack && ack <= j.nblk {
		j.ack = ack
		if ack >= j.nblk {
			j.state = jobDone
		}
	}
	for k := 0; k < cnt && first+k < j.nblk; k++ {
		b := first + k
		if b < j.ack {
			continue
		}
		hb := buildPkt(11, session, seq, put32(put32(put32(nil, id), uint32(b)), 0))
		binary.LittleEndian.PutUint16(hb[6:], 1)
		hb = append(hb, j.stream[b*fakeBS:min((b+1)*fakeBS, len(j.stream))]...)
		data = append(data, hb)
	}
	return data, nil
}

func (f *fakeXL) opPutdata(q []byte) {
	j := &f.job
	if len(q) < 8 || j.cmd != jobPut || j.state != jobRunning || j.id != le32(q, 0) {
		return
	}
	b := int(le32(q, 4))
	if b < j.comm || b >= j.comm+fakeRB || b >= j.nblk {
		return
	}
	if f.stallPut != nil && f.stallPut(b) {
		return
	}
	if _, dup := j.got[b]; dup {
		return
	}
	want := fakeBS
	if b == j.nblk-1 {
		want = j.total - b*fakeBS
	}
	if len(q)-8 != want {
		return
	}
	blk := append([]byte(nil), q[8:]...)
	if f.corrupt.Load() && b == j.nblk/2 {
		blk[len(blk)/2] ^= 0xFF
		f.corrupt.Store(false)
	}
	j.got[b] = blk
	f.putBlks.Add(1)
	for {
		if _, ok := j.got[j.rxc]; !ok {
			break
		}
		j.rxc++
	}
	j.comm = j.rxc // the worker consumes at once
	if j.rxc == j.nblk {
		f.finishPut(j)
	}
}

// finishPut parses the bundle: every record's crc must hold or nothing at all is written.
func (f *fakeXL) finishPut(j *fakeJob) {
	var st []byte
	for b := 0; b < j.nblk; b++ {
		st = append(st, j.got[b]...)
	}
	type rec struct {
		n string
		d []byte
	}
	var recs []rec
	p := 0
	for {
		if p+16 > len(st) {
			j.state, j.st = jobFailed, 0x47
			return
		}
		if string(st[p:p+4]) == "XLBE" {
			if int(le32(st, p+4)) != len(recs) {
				j.state, j.st = jobFailed, 0x47
				return
			}
			break
		}
		size, nl := int(le32(st, p+4)), int(le16(st, p+8))
		p += 16
		n := string(st[p : p+nl])
		p += (nl + 3) &^ 3
		d := st[p : p+size]
		p += (size + 3) &^ 3
		if le32(st, p) != crc32.ChecksumIEEE(d) {
			j.state, j.st = jobFailed, stCRC
			return
		}
		p += 4
		if f.protected(n, true) {
			j.state, j.st = jobFailed, stProt
			return
		}
		recs = append(recs, rec{n, d})
	}
	for _, r := range recs {
		f.files[r.n] = append([]byte(nil), r.d...)
	}
	j.v0, j.v1 = uint32(len(recs)), uint32(j.total)
	j.state = jobDone
}

func (f *fakeXL) opPutsync(q []byte) []byte {
	j := &f.job
	if j.id != le32(q, 0) || j.cmd != jobPut || j.state == 0 {
		return put32(nil, stNoJob)
	}
	r := f.jobHdr(j.id)
	r = put32(r, uint32(j.rxc))
	r = put32(r, uint32(j.comm))
	r = put32(r, uint32(j.nblk))
	r = put32(r, 0)
	bm := make([]byte, 32)
	for i := 0; i < 256; i++ {
		if _, ok := j.got[j.rxc+i]; ok {
			bm[i>>3] |= 1 << (uint(i) & 7)
		}
	}
	return append(r, bm...)
}

var _ = bytes.Equal

// protoHello makes the next hello announce another protocol version.
func (f *fakeXL) protoHello(v uint16) *fakeXL {
	f.helloProto = v
	return f
}
