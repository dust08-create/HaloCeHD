package main

import (
	"math"
	"slices"
	"strconv"
)

// The console's stream registry (src/dev/xl/xs.c, #633): ops "sinfo" and "spull". A stream is a
// named source of fixed-size records with a field schema the CONSOLE sends, so nothing here
// knows a record layout: the field names, offsets, types and sizes come from sinfo, and a
// counter added on the console (one XC line of C) shows up in the next `telem ls` with no change
// to this file.
//
// sinfo {u16 idx, u16 first field} -> {status, u16 idx, u16 nstreams, u16 recsz, u8 kind, u8 filt,
//   char name[16], u16 nf, u16 first, u16 cnt, u16 0, cnt x {u16 off, u8 type, u8 size, u8 nlen, name}}
// spull {u16 idx, u16 maxb, u32 cursor} -> {status, u16 idx, u16 count, u32 first, u32 next, u32 head,
//   u32 lost, u16 recsz, u8 kind, u8 0, u32 presents, count x record}
// Kinds: 1 snapshot (one record, the cursor is the Present counter), 2 ring (the cursor is a batch
// number of the telem ring; maxb batches are read), 3 counters (a snapshot of u32 values).

const (
	xtU8 = iota + 1
	xtU16
	xtU32
	xtS32
	xtF32
	xtStr
)
const (
	xkSnap = iota + 1
	xkRing
	xkCtr
	xsEIdx = 0x90
)

// StreamField is one field of a stream's record.
type StreamField struct {
	Name string `json:"name"`
	Off  int    `json:"off"`
	Type int    `json:"type"`
	Size int    `json:"size"` // bytes; more than the type's width = an array
}

// Width is the bytes of one element (a text field counts as one element of Size bytes).
func (f StreamField) Width() int {
	if f.Type >= xtU8 && f.Type <= xtF32 {
		return [...]int{0, 1, 2, 4, 4, 4}[f.Type]
	}
	return f.Size
}

// Count is the number of elements (1 for a scalar or a text field).
func (f StreamField) Count() int {
	if w := f.Width(); w > 0 && f.Type != xtStr {
		return f.Size / w
	}
	return 1
}

func (f StreamField) TypeName() string {
	if f.Type == xtStr {
		return xsp("text[%d]", f.Size)
	}
	n := xsp("type%d", f.Type)
	if f.Type >= xtU8 && f.Type <= xtF32 {
		n = [...]string{"", "u8", "u16", "u32", "s32", "f32"}[f.Type]
	}
	if c := f.Count(); c > 1 {
		return xsp("%s[%d]", n, c)
	}
	return n
}

// StreamInfo is one stream and its schema.
type StreamInfo struct {
	Idx     int           `json:"idx"`
	Name    string        `json:"name"`
	Kind    int           `json:"kind"`
	Filt    int           `json:"filt"`
	RecSize int           `json:"recsz"`
	Fields  []StreamField `json:"fields"`
}

func (s StreamInfo) KindName() string {
	if s.Kind >= xkSnap && s.Kind <= xkCtr {
		return [...]string{"", "snapshot", "ring", "counters"}[s.Kind]
	}
	return ""
}

// Field finds a field by name.
func (s StreamInfo) Field(name string) (StreamField, bool) {
	for _, f := range s.Fields {
		if f.Name == name {
			return f, true
		}
	}
	return StreamField{}, false
}

func (s StreamInfo) fieldBytes(f StreamField, rec xbs) xbs {
	if f.Off < 0 || f.Off+f.Size > len(rec) {
		return nil
	}
	return rec[f.Off : f.Off+f.Size]
}

// Num reads a scalar numeric field as a float64 (false: absent, an array or text).
func (s StreamInfo) Num(name string, rec xbs) (float64, bool) {
	f, ok := s.Field(name)
	if !ok || f.Count() != 1 || f.Type == xtStr {
		return 0, false
	}
	switch n := decodeElem(f.Type, s.fieldBytes(f, rec)).(type) {
	case uint64:
		return float64(n), true
	case int64:
		return float64(n), true
	case float64:
		return n, true
	}
	return 0, false
}

func decodeElem(typ int, b xbs) any {
	if w := (StreamField{Type: typ}).Width(); len(b) < w || w == 0 {
		return nil
	}
	switch typ {
	case xtU8:
		return uint64(b[0])
	case xtU16:
		return uint64(le16(b, 0))
	case xtU32:
		return uint64(le32(b, 0))
	case xtS32:
		return int64(int32(le32(b, 0)))
	case xtF32:
		return float64(math.Float32frombits(le32(b, 0)))
	}
	return nil
}

// Decode gives a field's value: a number, a string (text) or a slice of numbers.
func (s StreamInfo) Decode(f StreamField, rec xbs) any {
	b := s.fieldBytes(f, rec)
	if b == nil {
		return nil
	}
	if f.Type == xtStr {
		return cstr(b)
	}
	w := f.Width()
	if f.Count() == 1 {
		return decodeElem(f.Type, b)
	}
	var out []any
	for i := 0; i+w <= len(b); i += w {
		out = append(out, decodeElem(f.Type, b[i:i+w]))
	}
	return out
}

// FormatValue prints a decoded value for a table cell: floats short, arrays comma separated.
func FormatValue(v any) string {
	switch n := v.(type) {
	case nil:
		return ""
	case uint64:
		return strconv.FormatUint(n, 10)
	case int64:
		return strconv.FormatInt(n, 10)
	case float64:
		return strconv.FormatFloat(n, 'g', 7, 32)
	case string:
		return n
	case []any:
		parts := make(xss, len(n))
		for i, e := range n {
			parts[i] = FormatValue(e)
		}
		return xjoin(parts, ",")
	}
	return xsp("%v", v)
}

// Row decodes every field of a record into cells, in schema order.
func (s StreamInfo) Row(rec xbs) xss { return rowOf(s, s.Fields, rec) }

// Header is the field names, in schema order.
func (s StreamInfo) Header() xss { return colNames(s.Fields) }

// ---- the two ops

const (
	sinfoHead = 36
	spullHead = 32
)

func (x *XL) StreamInfoAt(idx int, deadline xtm) (si StreamInfo, nstreams int, err error) {
	defer catch(&err)
	for first, nf := 0, 1; first < nf; {
		res := try(x.callNamed("sinfo", le.AppendUint16(le.AppendUint16(nil, uint16(idx)), uint16(first)), deadline))
		if len(res.Payload) >= 8 && le32(res.Payload, 0) == xsEIdx {
			return StreamInfo{}, int(le32(res.Payload, 4)), nil
		}
		p := try(check(res.Op, res))
		if len(p) < sinfoHead {
			bail("sinfo reply of %d bytes is too short", len(p))
		}
		nstreams, nf = int(le16(p, 6)), int(le16(p, 28))
		si.Idx, si.RecSize, si.Kind, si.Filt, si.Name = int(le16(p, 4)), int(le16(p, 8)), int(p[10]), int(p[11]), cstr(p[12:28])
		if int(le16(p, 30)) != first {
			bail("sinfo answered field %d, asked for %d", le16(p, 30), first)
		}
		cnt := int(le16(p, 32))
		if cnt == 0 && first < nf {
			bail("sinfo of stream %q sent no fields from %d of %d", si.Name, first, nf)
		}
		for i, o := 0, sinfoHead; i < cnt; i++ {
			nl := 0
			if o+5 <= len(p) {
				nl = int(p[o+4])
			}
			if o+5 > len(p) || o+5+nl > len(p) {
				bail("sinfo of stream %q is cut off in field %d", si.Name, first+i)
			}
			si.Fields = append(si.Fields, StreamField{string(p[o+5 : o+5+nl]), int(le16(p, o)), int(p[o+2]), int(p[o+3])})
			o += 5 + nl
		}
		first += cnt
	}
	return
}

// Streams fetches every stream with its schema.
func (x *XL) Streams(deadline xtm) (_r0 []StreamInfo, err error) {
	defer catch(&err)
	var out []StreamInfo
	for i, n := 0, 1; i < n; i++ {
		si, cnt := try2(x.StreamInfoAt(i, deadline))
		n = cnt
		if si.Name == "" {
			bail("the console listed %d streams but sent none for index %d", n, i)
		}
		out = append(out, si)
	}
	return out, nil
}

// PullRes is one spull reply.
type PullRes struct {
	Count    int
	First    uint32 // cursor of the first batch actually read (>= the asked one)
	Next     uint32 // where to ask next
	Head     uint32 // the console's newest cursor + 1
	Lost     uint32 // batches that fell off the ring before the cursor
	RecSize  int
	Kind     int
	Presents uint32
	Recs     xbs
}

func (x *XL) Pull(si StreamInfo, maxb int, cursor uint32, deadline xtm) (r PullRes, err error) {
	defer catch(&err)
	res := try(x.callNamed("spull", le.AppendUint32(le.AppendUint16(le.AppendUint16(nil, uint16(si.Idx)), uint16(maxb)), cursor), deadline))
	if len(res.Payload) >= 8 && le32(res.Payload, 0) == xsEIdx {
		bail("the console has no stream %d (it has %d)", si.Idx, le32(res.Payload, 4))
	}
	p := try(check(res.Op, res))
	if len(p) < spullHead {
		bail("spull reply of %d bytes is too short", len(p))
	}
	r = PullRes{int(le16(p, 6)), le32(p, 8), le32(p, 12), le32(p, 16), le32(p, 20), int(le16(p, 24)), int(p[26]), le32(p, 28), nil}
	if r.RecSize != si.RecSize {
		bail("stream %q: the console now sends %d-byte records, the schema said %d (a new build? ask again)", si.Name, r.RecSize, si.RecSize)
	}
	if r.Count*r.RecSize != len(p)-spullHead {
		bail("spull reply: %d records of %d bytes do not fill %d bytes", r.Count, r.RecSize, len(p)-spullHead)
	}
	r.Recs = slices.Clone(p[spullHead:])
	return
}

// RingPull is what PullRing collected.
type RingPull struct {
	Recs     []xbs
	Next     uint32 // the cursor to continue from
	Head     uint32
	Lost     uint32 // batches lost to ring wrap
	Requests int
}

// PullRing reads a ring stream from cursor up to the console's head (the ring as it stands),
// maxb batches per request. It stops when the cursor reaches the head or the console stops
// advancing it (a batch that was being written; the next call picks it up).
func (x *XL) PullRing(si StreamInfo, cursor uint32, maxb int, deadline xtm) (RingPull, error) {
	out := RingPull{Next: cursor}
	for {
		r, err := x.Pull(si, maxb, out.Next, deadline)
		if err != nil {
			return out, err
		}
		out.Requests++
		out.Head = r.Head
		out.Lost += r.Lost
		for i := range r.Count {
			out.Recs = append(out.Recs, r.Recs[i*r.RecSize:(i+1)*r.RecSize])
		}
		if r.Next == out.Next {
			return out, nil // no progress: a batch is being written, the next call takes it
		}
		out.Next = r.Next
		if int32(out.Next-r.Head) >= 0 {
			return out, nil // caught up (a cursor ahead of the ring, a new capture, is pulled down to the head by the console)
		}
	}
}

// ---- summaries

// column collects one scalar field of every record.
func column(s StreamInfo, recs []xbs, name string) xfl {
	var v xfl
	for _, r := range recs {
		if x, ok := s.Num(name, r); ok {
			v = append(v, x)
		}
	}
	return v
}

// statOf: count, min, mean, median, 99th percentile and max of v.
func statOf(v xfl) (n int, lo, mean, p50, p99, hi float64) {
	if len(v) == 0 {
		return
	}
	c := append(xfl(nil), v...)
	xsort(c)
	var sum float64
	for _, x := range c {
		sum += x
	}
	at := func(q float64) float64 { return c[min(len(c)-1, int(q*float64(len(c))))] }
	return len(c), c[0], sum / float64(len(c)), at(0.5), at(0.99), c[len(c)-1]
}
