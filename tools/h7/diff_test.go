package main

import (
	"reflect"
	"testing"
)

func TestParseNameStatus(t *testing.T) {
	t.Parallel()
	tests := []struct {
		name string
		in   string
		want []Change
		bad  bool
	}{
		{"empty", "", nil, false},
		{"one", "M\x00a/b.c\x00", []Change{{'M', "a/b.c", ""}}, false},
		{"mixed", "A\x00x.py\x00D\x00y.c\x00M\x00z.md\x00", []Change{{'A', "x.py", ""}, {'D', "y.c", ""}, {'M', "z.md", ""}}, false},
		{"rename", "R100\x00old.c\x00new.c\x00M\x00k\x00", []Change{{'R', "new.c", "old.c"}, {'M', "k", ""}}, false},
		{"copy", "C75\x00a\x00b\x00", []Change{{'C', "b", "a"}}, false},
		{"truncated", "M\x00", nil, true},
		{"truncated rename", "R100\x00old\x00", nil, true},
	}
	for _, tc := range tests {
		got, err := parseNameStatus([]byte(tc.in))
		if (err != nil) != tc.bad {
			t.Fatalf("%s: err %v, bad %v", tc.name, err, tc.bad)
		}
		if !tc.bad && !reflect.DeepEqual(got, tc.want) {
			t.Errorf("%s: got %v want %v", tc.name, got, tc.want)
		}
	}
}

func TestMatchGlob(t *testing.T) {
	t.Parallel()
	tests := []struct {
		pat, path string
		want      bool
	}{
		{"**/*.py", "a.py", true},
		{"**/*.py", "tools/x/a.py", true},
		{"**/*.py", "tools/x/a.pyc", false},
		{"**/*.py", "a.py/b.txt", false},
		{"tools/**/*.sh", "tools/a.sh", true},
		{"tools/**/*.sh", "tools/pm/a.sh", true},
		{"tools/**/*.sh", "tests/a.sh", false},
		{"tools/**/*.sh", "xtools/a.sh", false},
		{"tools/hooks/**", "tools/hooks/pre-push", true},
		{"tools/hooks/**", "tools/hooks/sub/x", true},
		{"tools/hooks/**", "tools/hooks", true},
		{"tools/hooks/**", "tools/other/x", false},
		{"src/*.c", "src/a.c", true},
		{"src/*.c", "src/dev/a.c", false},
		{"**", "anything/at/all", true},
		{"a/**/b/**/c", "a/b/c", true},
		{"a/**/b/**/c", "a/x/y/b/z/c", true},
		{"a/**/b/**/c", "a/x/y/c", false},
		{"[", "[", false}, // a bad pattern matches nothing
	}
	for _, tc := range tests {
		if got := matchGlob(tc.pat, tc.path); got != tc.want {
			t.Errorf("matchGlob(%q, %q) = %v, want %v", tc.pat, tc.path, got, tc.want)
		}
	}
}

func TestSelect(t *testing.T) {
	t.Parallel()
	cs := []*Check{
		{ID: "always", Always: true, AlwaysWhy: "commits"},
		{ID: "py", Inputs: []string{"**/*.py"}},
		{ID: "sh", Inputs: []string{"tools/**/*.sh", "tools/hooks/**"}},
	}
	run := func(ds []Decision) string {
		s := ""
		for _, d := range ds {
			if d.Run {
				s += d.Check.ID + " "
			}
		}
		return s
	}
	tests := []struct {
		name    string
		changes []Change
		named   []string
		all     bool
		want    string
		reasons map[string]string
	}{
		{"nothing changed", nil, nil, false, "always ", map[string]string{"always": "always runs: commits", "py": "no changed path matches **/*.py"}},
		{"py added", []Change{{'A', "x/a.py", ""}}, nil, false, "always py ", map[string]string{"py": "changed: x/a.py matches **/*.py"}},
		{"py deleted does not select", []Change{{'D', "a.py", ""}}, nil, false, "always ", nil},
		{"hook changed", []Change{{'M', "tools/hooks/pre-push", ""}}, nil, false, "always sh ", map[string]string{"sh": "changed: tools/hooks/pre-push matches tools/hooks/**"}},
		{"renamed to a script", []Change{{'R', "tools/b.sh", "a.txt"}}, nil, false, "always sh ", nil},
		{"all", nil, nil, true, "always py sh ", map[string]string{"py": "--all"}},
		{"named only", []Change{{'A', "a.py", ""}}, []string{"sh"}, false, "sh ", map[string]string{"sh": "named on the command line", "py": "not named", "always": "not named"}},
		{"unmatched name runs nothing", nil, []string{"zzz"}, false, "", nil},
	}
	for _, tc := range tests {
		ds := Select(cs, tc.changes, tc.named, tc.all)
		if got := run(ds); got != tc.want {
			t.Errorf("%s: ran %q, want %q", tc.name, got, tc.want)
		}
		for _, d := range ds {
			if want, ok := tc.reasons[d.Check.ID]; ok && d.Because != want {
				t.Errorf("%s: %s because %q, want %q", tc.name, d.Check.ID, d.Because, want)
			}
		}
	}
}
