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

// limitWriter writes to w until fileCap bytes, then drops the rest and remembers that.
type limitWriter struct {
	w       io.Writer
	n       int
	dropped int64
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
	return len(p), nil
}

func countLines(b []byte) int {
	n := bytes.Count(b, []byte{'\n'})
	if len(b) > 0 && b[len(b)-1] != '\n' {
		n++
	}
	return n
}

// headTail returns the text to show for the full output b and the path where all of it is.
func headTail(b []byte, path string) []byte {
	lines := countLines(b)
	if lines <= capLines && len(b) <= capBytes {
		return b
	}
	half := capBytes / 2
	// head: whole lines up to 100 lines and 10 KB
	h, hl := 0, 0
	for hl < capLines/2 {
		i := bytes.IndexByte(b[h:], '\n')
		if i < 0 || h+i+1 > half {
			break
		}
		h += i + 1
		hl++
	}
	if hl == 0 { // one long first line
		h = cutRune(b, half, false)
	}
	// tail: whole lines from the end, up to 100 lines and 10 KB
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
	if t < h {
		t = h
	}
	var out bytes.Buffer
	out.Write(b[:h])
	if h > 0 && b[h-1] != '\n' {
		out.WriteByte('\n')
	}
	fmt.Fprintf(&out, "[... %d lines, %d bytes left out; full text: %s ...]\n", countLines(b[h:t]), t-h, path)
	out.Write(b[t:])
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
