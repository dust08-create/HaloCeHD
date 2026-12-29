package main

import (
	"bufio"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// titleOnlyRtl are the Xbox kernel's Rtl* string, memory and formatting functions: exports for titles only; the kernel implements them in
// kernel/src/runtime/ and OXOS's own code uses the kernel's C library (strlen, memcpy, snprintf, ...: kernel/src/runtime/c_library.h) instead.
var titleOnlyRtl = strings.Fields(`RtlCopyMemory RtlZeroMemory RtlMoveMemory RtlFillMemory RtlFillMemoryUlong RtlCompareMemory RtlCompareMemoryUlong RtlSnprintf RtlSprintf
RtlVsnprintf RtlVsprintf RtlInitAnsiString RtlInitUnicodeString RtlEqualString RtlCompareString RtlEqualUnicodeString RtlCompareUnicodeString RtlUpperChar
RtlLowerChar RtlCopyString RtlUpperString RtlCharToInteger RtlIntegerToChar RtlAppendStringToString RtlFreeAnsiString`)

// checkCLibraryUse fails when OXOS's own code uses a title-only Rtl* function. Checked: kernel/src (but runtime/, which implements them), kernel/modules,
// shared, the SDK (sdk/src, sdk/examples) and the test extensions (tests/extensions). Port of tools/check_c_library_use.py.
func checkCLibraryUse(root string) error {
	re := regexp.MustCompile(`\b(` + strings.Join(titleOnlyRtl, "|") + `)\s*\(`)
	var found []string
	scan := func(dir string, accept func(rel string) bool) {
		filepath.WalkDir(filepath.Join(root, dir), func(path string, d fs.DirEntry, err error) error {
			if err != nil || d.IsDir() {
				return nil
			}
			rel, _ := filepath.Rel(root, path)
			rel = filepath.ToSlash(rel)
			if !accept(rel) {
				return nil
			}
			f, err := os.Open(path)
			if err != nil {
				return nil
			}
			defer f.Close()
			sc := bufio.NewScanner(f)
			sc.Buffer(make([]byte, 1<<20), 1<<20)
			for n := 1; sc.Scan(); n++ {
				line := sc.Text()
				code, _, _ := strings.Cut(line, "//")
				if re.MatchString(code) && !strings.HasPrefix(strings.TrimLeft(code, " \t"), "XBAPI") {
					found = append(found, fmt.Sprintf("%s:%d: %s", rel, n, strings.TrimSpace(line)))
				}
			}
			return nil
		})
	}
	ext := func(rel string, exts ...string) bool {
		for _, e := range exts {
			if strings.HasSuffix(rel, e) {
				return true
			}
		}
		return false
	}
	scan("kernel/src", func(r string) bool { return !strings.HasPrefix(r, "kernel/src/runtime/") && ext(r, ".cpp", ".h") })
	scan("kernel/modules", func(r string) bool { return ext(r, ".cpp", ".h") && strings.Count(r, "/") == 2 })
	scan("kernel/modules/mm_v2", func(r string) bool { return ext(r, ".c", ".h") })
	scan("shared", func(r string) bool { return ext(r, ".cpp", ".h") })
	scan("sdk/src", func(r string) bool { return ext(r, ".cpp") && strings.Count(r, "/") == 2 })
	scan("sdk/examples", func(r string) bool { return ext(r, ".cpp") })
	scan("tests/extensions", func(r string) bool { return strings.Count(r, "/") == 2 && strings.Contains(filepath.Base(r), ".c") })
	if len(found) > 0 {
		return fmt.Errorf("OXOS's own code uses a title-only Rtl* function; use the C library (kernel/src/runtime/c_library.h):\n  %s", strings.Join(found, "\n  "))
	}
	return nil
}
