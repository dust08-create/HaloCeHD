package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strings"
)

// pm-guard: Antigravity PreToolUse hook (#931). Reads PreToolUse JSON on stdin and prints
// {"decision":"allow"} or {"decision":"deny","reason":"..."} on stdout.

func init() {
	register(&Cmd{
		Name:  "pm-guard",
		Short: "Antigravity PreToolUse hook: enforce PM model, worktree, console and board rules",
		Usage: "h7 pm-guard   (PreToolUse JSON on stdin)",
		Help: `
Run by Antigravity PreToolUse hooks (.agents/hooks.json). Reads JSON (modelName, toolCall.name, toolCall.args) on stdin
and prints {"decision":"allow"} or {"decision":"deny","reason":"..."} on stdout.
Denies:
  - Claude/Anthropic models on Antigravity quota (modelName or swarm/invoke_subagent model arg)
  - edit_file/write_file targeting HaloCeHD/src/, HaloCeHD/oxos/, HaloCeHD/loader/, or HaloCeHD/tools/
  - run_command invoking xbx writes, writing to EEPROM or Xbox drive C, or running gh issue edit 58 with >30 lines or >3000 chars.
Always exits 0.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			return func(c *Ctx, pos []string) int {
				dec := evalPMGuard(os.Stdin)
				b, _ := json.Marshal(dec)
				fmt.Fprintln(c.Out, string(b))
				return ExitPass
			}
		},
	})
}

type pmGuardDecision struct {
	Decision string `json:"decision"`
	Reason   string `json:"reason,omitempty"`
}

type pmGuardInput struct {
	ModelName string `json:"modelName"`
	Cwd       string `json:"cwd"`
	ToolCall  struct {
		Name string         `json:"name"`
		Args map[string]any `json:"args"`
	} `json:"toolCall"`
}

var (
	reXbxWrites    = regexp.MustCompile(`(?i)\bxbx(?:\.exe)?\b[^\r\n;|&]*\bwrites\b`)
	reEEPROMWrite  = regexp.MustCompile(`(?i)(\b(write|flash|overwrite|wipe|put|set)\b[^\r\n;|&]*\beeprom\b|\beeprom\b[^\r\n;|&]*\b(write|flash|overwrite|wipe|put|set)\b)`)
	reDriveCWrite  = regexp.MustCompile(`(?i)(\b(write|flash|overwrite|wipe|format|put|upload)\b[^\r\n;|&]*\bdrive\s*c\b|\bdrive\s*c\b[^\r\n;|&]*\b(write|flash|overwrite|wipe|format|put|upload)\b|\bxbx(?:\.exe)?\b[^\r\n;|&]*\b(write|put|upload|rm|del)\b[^\r\n;|&]*(\bpartition\s*2\b|\\\?\?\\c:))`)
	reGHIssueEdit  = regexp.MustCompile(`(?i)\bgh(?:\.exe)?\s+issue\s+edit\s+58\b`)
	reGHBodyFile   = regexp.MustCompile(`(?i)(?:--body-file|-F)(?:=|\s+)(?:"([^"]+)"|'([^']+)'|(\S+))`)
	reGHBodyFlag   = regexp.MustCompile(`(?i)(?:--body|-b)(?:=|\s+)`)
	protectedRoots = []string{"halocehd/src/", "halocehd/oxos/", "halocehd/loader/", "halocehd/tools/"}
)

func evalPMGuard(r io.Reader) pmGuardDecision {
	var in pmGuardInput
	if json.NewDecoder(io.LimitReader(r, 4<<20)).Decode(&in) != nil {
		return pmGuardDecision{Decision: "allow"}
	}
	if reason := checkPMGuard(in); reason != "" {
		return pmGuardDecision{Decision: "deny", Reason: reason}
	}
	return pmGuardDecision{Decision: "allow"}
}

func checkPMGuard(in pmGuardInput) string {
	if isClaudeModel(in.ModelName) {
		return "owner rule: never spend Antigravity quota on Claude/Anthropic models"
	}
	tool := strings.ToLower(in.ToolCall.Name)
	switch tool {
	case "swarm", "invoke_subagent":
		if isClaudeModel(argString(in.ToolCall.Args, "model")) {
			return "owner rule: never spend Antigravity quota on Claude/Anthropic models"
		}
	case "edit_file", "write_file":
		if isProtectedProductPath(argString(in.ToolCall.Args, "path", "targetfile", "file_path")) {
			return "PM must not edit product code in HaloCeHD directly; delegate authoring to a worktree wt/<ticket>"
		}
	case "run_command":
		cmd := argString(in.ToolCall.Args, "commandline", "command", "cmd")
		if reXbxWrites.MatchString(cmd) {
			return "forbidden console command: never raise disk write level with xbx writes"
		}
		if reEEPROMWrite.MatchString(cmd) || reDriveCWrite.MatchString(cmd) {
			return "forbidden console command: never write to EEPROM or Xbox drive C"
		}
		if reGHIssueEdit.MatchString(cmd) {
			if body, ok := ghIssue58Body(cmd, in.Cwd); ok {
				trimmed := strings.TrimRight(body, "\n")
				lines := 0
				if trimmed != "" {
					lines = strings.Count(trimmed, "\n") + 1
				}
				if lines > 30 || len(body) > 3000 {
					return fmt.Sprintf("board #58 body exceeds limit (%d lines, %d chars; max 30 lines and 3000 chars)", lines, len(body))
				}
			}
		}
	}
	return ""
}

func isClaudeModel(s string) bool {
	low := strings.ToLower(s)
	return strings.Contains(low, "claude") || strings.Contains(low, "anthropic")
}

func argString(args map[string]any, keys ...string) string {
	for k, v := range args {
		lk := strings.ToLower(k)
		for _, want := range keys {
			if lk == want {
				if s, ok := v.(string); ok {
					return s
				}
			}
		}
	}
	return ""
}

func isProtectedProductPath(p string) bool {
	if p == "" {
		return false
	}
	norm := path.Clean(strings.ToLower(strings.ReplaceAll(p, "\\", "/")))
	for _, root := range protectedRoots {
		if strings.HasPrefix(norm, root) || strings.Contains(norm, "/"+root) {
			return true
		}
	}
	return false
}

// ghIssue58Body extracts the body string passed to `gh issue edit 58` via --body/-b or --body-file/-F.
func ghIssue58Body(cmd, cwd string) (string, bool) {
	if m := reGHBodyFile.FindStringSubmatch(cmd); m != nil {
		p := m[1]
		if p == "" {
			p = m[2]
		}
		if p == "" {
			p = m[3]
		}
		if cwd != "" && !filepath.IsAbs(p) {
			p = filepath.Join(cwd, p)
		}
		if b, err := os.ReadFile(p); err == nil {
			return strings.ReplaceAll(string(b), "\r\n", "\n"), true
		}
		return "", false
	}
	loc := reGHBodyFlag.FindStringIndex(cmd)
	if loc == nil {
		return "", false
	}
	rest := cmd[loc[1]:]
	if rest == "" {
		return "", false
	}
	switch rest[0] {
	case '"':
		return parseQuoted(rest[1:], '"'), true
	case '\'':
		return parseQuoted(rest[1:], '\''), true
	default:
		if i := strings.IndexAny(rest, " \t\r\n"); i >= 0 {
			return rest[:i], true
		}
		return rest, true
	}
}

func parseQuoted(s string, q byte) string {
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if q == '"' && s[i] == '\\' && i+1 < len(s) {
			switch s[i+1] {
			case 'n':
				b.WriteByte('\n')
				i++
				continue
			case 'r':
				i++
				continue
			case '"', '\\':
				b.WriteByte(s[i+1])
				i++
				continue
			}
		}
		if s[i] == q {
			break
		}
		b.WriteByte(s[i])
	}
	return strings.ReplaceAll(b.String(), "\r\n", "\n")
}
