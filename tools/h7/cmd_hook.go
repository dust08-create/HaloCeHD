package main

import (
	"bufio"
	"cmp"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

// hook: the harness-side half of the efficiency loop (#876). Claude Code runs `h7 hook` for two events and it never blocks:
// every failure is swallowed and the exit code is 0 (a broken hook must not lock the PM).
//   PostToolUse (Agent): the BUDGET line of the first author launch of a ticket is frozen into H7_STATE/grants.tsv.
//   SubagentStop: one row (time, ticket, role, model, input, output, agent) into H7_STATE/models.tsv, summed from the
//   agent's transcript (one usage per message id; input counts cache reads and writes).

func init() {
	register(&Cmd{
		Name:  "hook",
		Short: "Claude Code hook: freeze an author's feature budget, log agent tokens (never blocks)",
		Usage: "h7 hook   (event JSON on stdin)",
		Help: `
Run by the Claude Code hooks (PostToolUse on Agent, SubagentStop), never by hand. Reads the event JSON from stdin.
Author launch: the brief's "BUDGET: key=+n, key=+n" line (or "BUDGET: none") is frozen once per ticket: a row
"time ticket key n" per key in H7_STATE/grants.tsv (the budget stage reads it); a second launch never changes it.
A background launch is frozen at launch; a foreground one only when it returns. Launches made by subagents are ignored.
Agent end: appends "time ticket role model input output agent" to H7_STATE/models.tsv.
Always exits 0 and prints nothing.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			return func(c *Ctx, pos []string) int {
				defer func() { recover() }()
				hookEvent(os.Stdin)
				return ExitPass
			}
		},
	})
}

var (
	reBudget = regexp.MustCompile(`(?m)^\s*BUDGET:[ \t]*(.*)$`)
	reTicket = regexp.MustCompile(`(?m)^\s*TICKET[^:\n]*:(?:[^\n#]*#|\s*)(\d+)`) // "#107 in o/r" or "107"
	reRole   = regexp.MustCompile(`(?m)^\s*ROLE:[ \t]*([A-Za-z-]+)`)
	reGrant  = regexp.MustCompile(`^\s*([^\s=*]+)\s*=\s*\+?(\d+)\s*$`)
)

func briefTicket(prompt string) string {
	if m := reTicket.FindStringSubmatch(prompt); m != nil {
		return m[1]
	}
	return ""
}

func hookEvent(r io.Reader) {
	var ev struct {
		Event      string                  `json:"hook_event_name"`
		Tool       string                  `json:"tool_name"`
		ToolInput  struct{ Prompt string } `json:"tool_input"`
		AgentPath  string                  `json:"agent_transcript_path"`
		Transcript string                  `json:"transcript_path"`
		AgentID    string                  `json:"agent_id"`
	}
	if json.NewDecoder(io.LimitReader(r, 4<<20)).Decode(&ev) != nil {
		return
	}
	switch {
	case ev.Event == "PostToolUse" && ev.Tool == "Agent" && ev.AgentID == "": // a subagent's own launch is not the PM's
		freezeBudget(ev.ToolInput.Prompt, time.Now())
	case ev.Event == "SubagentStop":
		p := ev.AgentPath
		if p == "" && ev.Transcript != "" && ev.AgentID != "" {
			p = filepath.Join(strings.TrimSuffix(ev.Transcript, ".jsonl"), "subagents", "agent-"+ev.AgentID+".jsonl")
		}
		if row := tokenRow(p, ev.AgentID, time.Now()); row != "" {
			appendState("models.tsv", row)
		}
	}
}

// freezeBudget writes the grants of an author launch once per ticket (PostToolUse: the launch was not refused). frozen.tsv
// holds the tickets already decided, also those with "BUDGET: none".
func freezeBudget(prompt string, now time.Time) {
	role, b, t := reRole.FindStringSubmatch(prompt), reBudget.FindStringSubmatch(prompt), briefTicket(prompt)
	if role == nil || !strings.HasPrefix(strings.ToLower(role[1]), "author") || b == nil || t == "" {
		return
	}
	if old, _ := os.ReadFile(filepath.Join(stateDir(), "frozen.tsv")); strings.Contains("\n"+string(old), "\n"+t+"\n") {
		return
	}
	ts := now.Format("2006-01-02T15:04")
	var rows strings.Builder
	list, _, _ := strings.Cut(b[1], "(") // a trailing "(comment)" is not part of the grants
	for _, g := range strings.Split(list, ",") {
		if m := reGrant.FindStringSubmatch(g); m != nil {
			fmt.Fprintf(&rows, "%s\t%s\t%s\t%s\n", ts, t, m[1], m[2])
		}
	}
	appendState("grants.tsv", rows.String())
	appendState("frozen.tsv", t+"\n")
}

// tokenRow sums an agent transcript (jsonl): the last usage of each assistant message id, ticket and role from the first prompt.
func tokenRow(path, agent string, now time.Time) string {
	f, err := os.Open(path)
	if err != nil {
		return ""
	}
	defer f.Close()
	type use struct{ in, out int64 }
	byID := map[string]use{}
	var model, prompt string
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 1<<20), 64<<20)
	for sc.Scan() {
		var l struct {
			Type    string
			Message struct {
				ID, Model string
				Content   json.RawMessage
				Usage     struct {
					Input  int64 `json:"input_tokens"`
					Create int64 `json:"cache_creation_input_tokens"`
					Read   int64 `json:"cache_read_input_tokens"`
					Output int64 `json:"output_tokens"`
				}
			}
		}
		if json.Unmarshal(sc.Bytes(), &l) != nil {
			continue
		}
		switch l.Type {
		case "user":
			if prompt == "" {
				json.Unmarshal(l.Message.Content, &prompt) // a string; anything else leaves ticket and role "-"
			}
		case "assistant":
			u := l.Message.Usage
			byID[l.Message.ID] = use{u.Input + u.Create + u.Read, u.Output}
			if l.Message.Model != "" {
				model = l.Message.Model
			}
		}
	}
	if len(byID) == 0 {
		return ""
	}
	var in, out int64
	for _, u := range byID {
		in, out = in+u.in, out+u.out
	}
	role, t := "-", cmp.Or(briefTicket(prompt), "-")
	if m := reRole.FindStringSubmatch(prompt); m != nil {
		role = strings.ToLower(m[1])
	}
	return fmt.Sprintf("%s\t%s\t%s\t%s\t%d\t%d\t%s\n", now.Format("2006-01-02T15:04"), t, role, model, in, out, agent)
}
