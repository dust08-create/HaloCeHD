package main

import (
	"encoding/binary"
	"errors"
	"fmt"
	"math"
	"sort"
	"strconv"
	"strings"
	"time"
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
	xtU8  = 1
	xtU16 = 2
	xtU32 = 3
	xtS32 = 4
	xtF32 = 5
	xtStr = 6

	xkSnap = 1
	xkRing = 2
	xkCtr  = 3

	xsEIdx = 0x90 // no such stream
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
	switch f.Type {
	case xtU8:
		return 1
	case xtU16:
		return 2
	case xtU32, xtS32, xtF32:
		return 4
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
	n := map[int]string{xtU8: "u8", xtU16: "u16", xtU32: "u32", xtS32: "s32", xtF32: "f32", xtStr: "text"}[f.Type]
	if n == "" {
		n = fmt.Sprintf("type%d", f.Type)
	}
	if f.Type == xtStr {
		return fmt.Sprintf("text[%d]", f.Size)
	}
	if c := f.Count(); c > 1 {
		return fmt.Sprintf("%s[%d]", n, c)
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
	return map[int]string{xkSnap: "snapshot", xkRing: "ring", xkCtr: "counters"}[s.Kind]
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

func (s StreamInfo) fieldBytes(f StreamField, rec []byte) []byte {
	if f.Off < 0 || f.Off+f.Size > len(rec) {
		return nil
	}
	return rec[f.Off : f.Off+f.Size]
}

// Num reads a scalar numeric field as a float64 (false: absent, an array or text).
func (s StreamInfo) Num(name string, rec []byte) (float64, bool) {
	f, ok := s.Field(name)
	if !ok || f.Count() != 1 || f.Type == xtStr {
		return 0, false
	}
	v := decodeElem(f.Type, s.fieldBytes(f, rec))
	switch n := v.(type) {
	case uint64:
		return float64(n), true
	case int64:
		return float64(n), true
	case float64:
		return n, true
	}
	return 0, false
}

func decodeElem(typ int, b []byte) any {
	switch typ {
	case xtU8:
		if len(b) >= 1 {
			return uint64(b[0])
		}
	case xtU16:
		if len(b) >= 2 {
			return uint64(binary.LittleEndian.Uint16(b))
		}
	case xtU32:
		if len(b) >= 4 {
			return uint64(binary.LittleEndian.Uint32(b))
		}
	case xtS32:
		if len(b) >= 4 {
			return int64(int32(binary.LittleEndian.Uint32(b)))
		}
	case xtF32:
		if len(b) >= 4 {
			return float64(math.Float32frombits(binary.LittleEndian.Uint32(b)))
		}
	}
	return nil
}

// Decode gives a field's value: a number, a string (text) or a slice of numbers.
func (s StreamInfo) Decode(f StreamField, rec []byte) any {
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
		parts := make([]string, len(n))
		for i, e := range n {
			parts[i] = FormatValue(e)
		}
		return strings.Join(parts, ",")
	}
	return fmt.Sprint(v)
}

// Row decodes every field of a record into cells, in schema order.
func (s StreamInfo) Row(rec []byte) []string {
	out := make([]string, len(s.Fields))
	for i, f := range s.Fields {
		out[i] = FormatValue(s.Decode(f, rec))
	}
	return out
}

// Header is the field names, in schema order.
func (s StreamInfo) Header() []string {
	out := make([]string, len(s.Fields))
	for i, f := range s.Fields {
		out[i] = f.Name
	}
	return out
}

// ---- the two ops

const (
	sinfoHead = 36
	spullHead = 32
)

// StreamInfoAt fetches stream idx with its whole schema (long schemas come in pieces) and the
// number of streams the console has. An index past the end is (zero, n, nil).
func (x *XL) StreamInfoAt(idx int, deadline time.Time) (StreamInfo, int, error) {
	var si StreamInfo
	nstreams := 0
	first, nf := 0, 1
	for first < nf {
		pl := binary.LittleEndian.AppendUint16(nil, uint16(idx))
		pl = binary.LittleEndian.AppendUint16(pl, uint16(first))
		res, err := x.callNamed("sinfo", pl, deadline)
		if err != nil {
			return si, 0, err
		}
		if len(res.Payload) >= 8 && le32(res.Payload, 0) == xsEIdx {
			return StreamInfo{}, int(le32(res.Payload, 4)), nil
		}
		p, err := check(res.Op, res)
		if err != nil {
			return si, 0, err
		}
		if len(p) < sinfoHead {
			return si, 0, fmt.Errorf("sinfo reply of %d bytes is too short", len(p))
		}
		nstreams = int(le16(p, 6))
		si.Idx, si.RecSize, si.Kind, si.Filt, si.Name = int(le16(p, 4)), int(le16(p, 8)), int(p[10]), int(p[11]), cstr(p[12:28])
		nf = int(le16(p, 28))
		if int(le16(p, 30)) != first {
			return si, 0, fmt.Errorf("sinfo answered field %d, asked for %d", le16(p, 30), first)
		}
		cnt := int(le16(p, 32))
		if cnt == 0 && first < nf {
			return si, 0, fmt.Errorf("sinfo of stream %q sent no fields from %d of %d", si.Name, first, nf)
		}
		o := sinfoHead
		for i := 0; i < cnt; i++ {
			if o+5 > len(p) || o+5+int(p[o+4]) > len(p) {
				return si, 0, fmt.Errorf("sinfo of stream %q is cut off in field %d", si.Name, first+i)
			}
			si.Fields = append(si.Fields, StreamField{Off: int(le16(p, o)), Type: int(p[o+2]), Size: int(p[o+3]), Name: string(p[o+5 : o+5+int(p[o+4])])})
			o += 5 + int(p[o+4])
		}
		first += cnt
	}
	return si, nstreams, nil
}

// Streams fetches every stream with its schema.
func (x *XL) Streams(deadline time.Time) ([]StreamInfo, error) {
	var out []StreamInfo
	for i, n := 0, 1; i < n; i++ {
		si, cnt, err := x.StreamInfoAt(i, deadline)
		if err != nil {
			return nil, err
		}
		n = cnt
		if si.Name == "" {
			return nil, fmt.Errorf("the console listed %d streams but sent none for index %d", n, i)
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
	Recs     []byte
}

// Pull reads up to maxb batches of stream si from cursor (a snapshot ignores both).
func (x *XL) Pull(si StreamInfo, maxb int, cursor uint32, deadline time.Time) (PullRes, error) {
	var r PullRes
	pl := binary.LittleEndian.AppendUint16(nil, uint16(si.Idx))
	pl = binary.LittleEndian.AppendUint16(pl, uint16(maxb))
	pl = binary.LittleEndian.AppendUint32(pl, cursor)
	res, err := x.callNamed("spull", pl, deadline)
	if err != nil {
		return r, err
	}
	if len(res.Payload) >= 8 && le32(res.Payload, 0) == xsEIdx {
		return r, fmt.Errorf("the console has no stream %d (it has %d)", si.Idx, le32(res.Payload, 4))
	}
	p, err := check(res.Op, res)
	if err != nil {
		return r, err
	}
	if len(p) < spullHead {
		return r, fmt.Errorf("spull reply of %d bytes is too short", len(p))
	}
	r = PullRes{Count: int(le16(p, 6)), First: le32(p, 8), Next: le32(p, 12), Head: le32(p, 16), Lost: le32(p, 20), RecSize: int(le16(p, 24)), Kind: int(p[26]), Presents: le32(p, 28)}
	if r.RecSize != si.RecSize {
		return r, fmt.Errorf("stream %q: the console now sends %d-byte records, the schema said %d (a new build? ask again)", si.Name, r.RecSize, si.RecSize)
	}
	if r.Count*r.RecSize != len(p)-spullHead {
		return r, fmt.Errorf("spull reply: %d records of %d bytes do not fill %d bytes", r.Count, r.RecSize, len(p)-spullHead)
	}
	r.Recs = append([]byte(nil), p[spullHead:]...)
	return r, nil
}

// RingPull is what PullRing collected.
type RingPull struct {
	Recs     [][]byte
	Next     uint32 // the cursor to continue from
	Head     uint32
	Lost     uint32 // batches lost to ring wrap
	Requests int
}

// ErrNoProgress: the console kept answering the same cursor with nothing.
var errNoProgress = errors.New("the console made no progress on the cursor")

// PullRing reads a ring stream from cursor up to the console's head (the ring as it stands),
// maxb batches per request. It stops when the cursor reaches the head or the console stops
// advancing it (a batch that was being written; the next call picks it up).
func (x *XL) PullRing(si StreamInfo, cursor uint32, maxb int, deadline time.Time) (RingPull, error) {
	out := RingPull{Next: cursor}
	for {
		r, err := x.Pull(si, maxb, out.Next, deadline)
		if err != nil {
			return out, err
		}
		out.Requests++
		out.Head = r.Head
		out.Lost += r.Lost
		for i := 0; i < r.Count; i++ {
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
func column(s StreamInfo, recs [][]byte, name string) []float64 {
	var v []float64
	for _, r := range recs {
		if x, ok := s.Num(name, r); ok {
			v = append(v, x)
		}
	}
	return v
}

// statOf: count, min, mean, median, 99th percentile and max of v.
func statOf(v []float64) (n int, min, mean, p50, p99, max float64) {
	if len(v) == 0 {
		return
	}
	c := append([]float64(nil), v...)
	sort.Float64s(c)
	var sum float64
	for _, x := range c {
		sum += x
	}
	at := func(q float64) float64 { return c[int(math.Min(float64(len(c)-1), math.Floor(q*float64(len(c)))))] }
	return len(c), c[0], sum / float64(len(c)), at(0.5), at(0.99), c[len(c)-1]
}
