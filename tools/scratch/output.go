package main

import (
	"bytes"
	"fmt"
	"io"
	"unicode/utf8"
)

// Output cap (D-proc-238 point 6): at most 200 lines and 20 KB are shown. Longer output shows the first and the last
// part (100 lines and 10 KB each) with a line between that says what was left out; the full text is always in the file.
const (
	capLines = 200
	capBytes = 20 << 10
	fileCap  = 16 << 20 // the file keeps at most this much
)

// limitWriter writes to w until fileCap bytes, then drops the rest and remembers that. Whatever the file holds, the
// last capBytes of everything written stay in memory (tail), so the end of a very long output is never lost.
type limitWriter struct {
	w       io.Writer
	n       int
	dropped int64
	tail    []byte
}

func (l *limitWriter) Write(p []byte) (int, error) {
	room := fileCap - l.n
	if room > len(p) {
		room = len(p)
	}
	if room > 0 {
		if _, err := l.w.Write(p[:room]); err != nil {
			return 0, err
		}
		l.n += room
	}
	l.dropped += int64(len(p) - room)
	if len(p) >= capBytes {
		l.tail = append(l.tail[:0], p[len(p)-capBytes:]...)
	} else {
		l.tail = append(l.tail, p...)
		if len(l.tail) > 2*capBytes {
			l.tail = append(l.tail[:0], l.tail[len(l.tail)-capBytes:]...)
		}
	}
	return len(p), nil
}

// Tail is the last capBytes bytes written (fewer if less was written).
func (l *limitWriter) Tail() []byte {
	if len(l.tail) > capBytes {
		return l.tail[len(l.tail)-capBytes:]
	}
	return l.tail
}

func countLines(b []byte) int {
	n := bytes.Count(b, []byte{'\n'})
	if len(b) > 0 && b[len(b)-1] != '\n' {
		n++
	}
	return n
}

// headEnd is the end of the head to show: whole lines up to 100 lines and 10 KB (one long first line is cut).
func headEnd(b []byte) int {
	half := capBytes / 2
	h, hl := 0, 0
	for hl < capLines/2 {
		i := bytes.IndexByte(b[h:], '\n')
		if i < 0 || h+i+1 > half {
			break
		}
		h += i + 1
		hl++
	}
	if hl == 0 {
		h = cutRune(b, min(half, len(b)), false)
	}
	return h
}

// tailStart is the start of the tail to show: whole lines from the end up to 100 lines and 10 KB.
func tailStart(b []byte) int {
	half := capBytes / 2
	t, tl := len(b), 0
	for tl < capLines/2 {
		end := t
		if end > 0 && b[end-1] == '\n' {
			end--
		}
		i := bytes.LastIndexByte(b[:end], '\n') + 1
		if len(b)-i > half {
			break
		}
		t = i
		tl++
		if t == 0 {
			break
		}
	}
	if tl == 0 {
		t = cutRune(b, len(b)-half, true)
	}
	return t
}

// headTail returns the text to show for the full output b and the path where all of it is.
func headTail(b []byte, path string) []byte {
	if countLines(b) <= capLines && len(b) <= capBytes {
		return b
	}
	h := headEnd(b)
	t := max(tailStart(b), h)
	var out bytes.Buffer
	out.Write(b[:h])
	if h > 0 && b[h-1] != '\n' {
		out.WriteByte('\n')
	}
	fmt.Fprintf(&out, "[... %d lines, %d bytes left out; full text: %s ...]\n", countLines(b[h:t]), t-h, path)
	out.Write(b[t:])
	return out.Bytes()
}

// headTailCut is headTail for output that went past the file cap: file holds the first fileCap bytes, tail the last
// capBytes of everything, dropped the bytes in between that nobody kept. The end (an error after long output) is shown.
func headTailCut(file, tail []byte, dropped int64, path string) []byte {
	h := headEnd(file)
	t := tailStart(tail)
	var out bytes.Buffer
	out.Write(file[:h])
	if h > 0 && file[h-1] != '\n' {
		out.WriteByte('\n')
	}
	fmt.Fprintf(&out, "[... %d bytes left out; the file keeps only the first %d MB: %s ...]\n",
		int64(len(file)-h)+dropped-int64(len(tail)-t), fileCap>>20, path)
	out.Write(tail[t:])
	return out.Bytes()
}

// cutRune moves a byte offset to a rune start: forward when fwd, else backward.
func cutRune(b []byte, i int, fwd bool) int {
	if i < 0 {
		return 0
	}
	if i > len(b) {
		return len(b)
	}
	for i > 0 && i < len(b) && !utf8.RuneStart(b[i]) {
		if fwd {
			i++
		} else {
			i--
		}
	}
	return i
}
