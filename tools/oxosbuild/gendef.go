package main

import (
	"fmt"
	"os"
	"os/exec"
	"sort"
	"strconv"
	"strings"
)

// genDef writes the kernel's NONAME ordinal .def file from the export table (kernel/exports.txt). Port of tools/gen_def.py.
//
// One row per ordinal: ordinal, name, calling convention, argument bytes, kind, and for an export whose name is not the kernel's own symbol, the kernel
// function it is (a C++ name such as xk::io::OpenFile, resolved with llvm-nm against the kernel's objects: none, or more than one, stops the build). A
// name without "::" is used as it is. Kinds: func, data (exported with DATA), debug (left out of the retail kernel).
// isWatchdogOrdinal reports whether an export ordinal belongs exclusively to the dev/playtest watchdog/crash kernel (H720_WATCHDOG=1).
func isWatchdogOrdinal(ord int) bool {
	switch ord {
	case 448, 449, 450, 451:
		return true
	}
	return false
}

func genDef(table, out, nm string, objects []string) error {
	return genDefWithWatchdog(table, out, nm, objects, true)
}

// genDefWithWatchdog writes the NONAME ordinal .def file, omitting watchdog-only ordinals 448..451 when watchdog is false.
func genDefWithWatchdog(table, out, nm string, objects []string, watchdog bool) error {
	text, err := os.ReadFile(table)
	if err != nil {
		return err
	}
	var cpp map[string][]string
	lines := []string{"LIBRARY oxoskrnl.exe", "EXPORTS"}
	count := 0
	rows := strings.Split(strings.ReplaceAll(string(text), "\r\n", "\n"), "\n")
	for n, line := range rows {
		if n == 0 {
			continue // header row
		}
		f := strings.Fields(line)
		if len(f) == 0 {
			continue
		}
		at := fmt.Sprintf("%s:%d", table, n+1)
		if len(f) < 5 {
			return fmt.Errorf("%s: %d columns, not 5 or 6 (ordinal, name, convention, argument bytes or -, kind, [kernel function])", at, len(f))
		}
		ordinal, name, kind := f[0], f[1], f[4]
		symbol := name
		if len(f) > 5 {
			symbol = f[5]
		}
		if kind != "func" && kind != "data" && kind != "debug" {
			return fmt.Errorf("%s: unknown kind %q (one of func, data, debug)", at, kind)
		}
		if kind == "debug" {
			continue
		}
		ord, err := strconv.Atoi(ordinal)
		if err != nil {
			return fmt.Errorf("%s: ordinal %q", at, ordinal)
		}
		if !watchdog && isWatchdogOrdinal(ord) {
			continue
		}
		if strings.Contains(symbol, "::") {
			if nm == "" {
				return fmt.Errorf("%s: %s is a kernel function: give -nm and the kernel's objects", at, symbol)
			}
			if cpp == nil {
				if cpp, err = kernelSymbols(nm, objects); err != nil {
					return err
				}
			}
			found := append([]string(nil), cpp[symbol]...)
			sort.Strings(found)
			if len(found) != 1 {
				if len(found) == 0 {
					return fmt.Errorf("%s: %s: no kernel function of that name", at, symbol)
				}
				return fmt.Errorf("%s: %s: %d kernel functions of that name (an overload): %s", at, symbol, len(found), strings.Join(found, ", "))
			}
			symbol = found[0]
		}
		data := ""
		if kind == "data" {
			data = " DATA"
		}
		lines = append(lines, fmt.Sprintf("    %-40s @%d NONAME%s", symbol, ord, data))
		count++
	}
	if err := os.WriteFile(out, []byte(strings.Join(lines, "\n")+"\n"), 0o644); err != nil {
		return err
	}
	fmt.Printf("%s: %d exports\n", out, count)
	return nil
}

// qualifiedName is the C++ name an MSVC-mangled symbol defines ("?OpenFile@io@xk@@YAJ..." -> "xk::io::OpenFile"), or "" for anything else (C names,
// templates, constructors and other special names).
func qualifiedName(symbol string) string {
	if !strings.HasPrefix(symbol, "?") || strings.HasPrefix(symbol, "??") {
		return ""
	}
	var parts []string
	for _, part := range strings.Split(symbol[1:], "@") {
		if part == "" {
			if len(parts) == 0 {
				return ""
			}
			for i, j := 0, len(parts)-1; i < j; i, j = i+1, j-1 {
				parts[i], parts[j] = parts[j], parts[i]
			}
			return strings.Join(parts, "::")
		}
		c := part[0]
		if !(c == '_' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z') {
			return "" // a template (?$), an anonymous namespace (?A0x...) or a back reference
		}
		parts = append(parts, part)
	}
	return ""
}

// kernelSymbols maps a C++ name to the symbols the kernel's objects define for it.
func kernelSymbols(nm string, objects []string) (map[string][]string, error) {
	args := append([]string{"--defined-only", "--extern-only", "--just-symbol-name"}, objects...)
	out, err := exec.Command(nm, args...).Output()
	if err != nil {
		return nil, fmt.Errorf("%s failed: %w", nm, err)
	}
	names := map[string][]string{}
	seen := map[string]bool{}
	for _, line := range strings.Split(string(out), "\n") {
		sym := strings.TrimSpace(line)
		if n := qualifiedName(sym); n != "" && !seen[n+"\x00"+sym] {
			seen[n+"\x00"+sym] = true
			names[n] = append(names[n], sym)
		}
	}
	return names, nil
}
