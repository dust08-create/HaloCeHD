package main

import (
	"strings"
	"testing"
)

func TestGoTestTargets(t *testing.T) {
	t.Parallel()
	ch := func(p ...string) []Change {
		var o []Change
		for _, x := range p {
			o = append(o, Change{Status: 'M', Path: x})
		}
		return o
	}
	cases := []struct {
		name    string
		changes []Change
		whole   bool
		want    string
	}{
		{"none", ch("docs/x.md", "src/a.c"), false, ""},
		{"a C header the host tests compile", ch("src/sv_path.h"), false, "./tools/hosttest"},
		{"two packages", ch("tools/xbx/a.go", "tools/h7/b_test.go", "tools/h7/c.go"), false, "./tools/h7 ./tools/xbx"},
		{"merge runs the module", ch("tools/xbx/a.go"), true, "./tools/..."},
		{"go.mod is everything", ch("go.mod"), false, "./tools/..."},
		{"testdata is no package", ch("tools/h7/testdata/x.go"), false, ""},
		{"outside tools is not gated", ch("other/a.go"), false, ""},
		{"rename names both", []Change{{Status: 'R', Path: "tools/b/a.go", Old: "tools/a/a.go"}}, false, "./tools/a ./tools/b"},
	}
	for _, c := range cases {
		if got := strings.Join(goTestTargets(c.changes, c.whole), " "); got != c.want {
			t.Errorf("%s: %q, want %q", c.name, got, c.want)
		}
	}
}
