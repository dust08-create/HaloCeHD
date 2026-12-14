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
//   PostToolUse (AskUserQuestion, main session): a picked "Grant #N: key +n" becomes a row of H7_STATE/grants.tsv, a picked
//   "valve key 8hex" a line of H7_STATE/owner.tsv; any other answer writes nothing.
//   SubagentStop: one row (time, ticket, role, model, input, output, agent) into H7_STATE/models.tsv, summed from the
//   agent's transcript (one usage per message id; input counts cache reads and writes).

func init() {
	register(&Cmd{
		Name:  "hook",
		Short: "Claude Code hook: record the owner's picked grants, log agent tokens (never blocks)",
		Usage: "h7 hook   (event JSON on stdin)",
		Help: `
Run by the Claude Code hooks (PostToolUse on Agent, SubagentStop), never by hand. Reads the event JSON from stdin.
Owner answer (AskUserQuestion, main session only): the label "Grant #N: key +n" appends "time N key n" to H7_STATE/grants.tsv,
"valve key 8hex" appends itself to H7_STATE/owner.tsv (the budget stage reads both). Other answers and subagent events: nothing.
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
	reTicket = regexp.MustCompile(`(?m)^\s*TICKET[^:\n]*:(?:[^\n#]*#|\s*)(\d+)`) // "#107 in o/r" or "107"
	reRole   = regexp.MustCompile(`(?m)^\s*ROLE:[ \t]*([A-Za-z-]+)`)
	reGrant  = regexp.MustCompile(`^Grant #(\d+): ([^\s*]+) \+(\d+)$`)
	reValve  = regexp.MustCompile(`^valve \S+ [0-9a-f]{8}$`)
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
		Response   struct{ Answers map[string]string } `json:"tool_response"` // AskUserQuestion: question text -> picked label
		AgentPath  string                              `json:"agent_transcript_path"`
		Transcript string                              `json:"transcript_path"`
		AgentID    string                              `json:"agent_id"`
	}
	if json.NewDecoder(io.LimitReader(r, 4<<20)).Decode(&ev) != nil {
		return
	}
	switch {
	case ev.Event == "PostToolUse" && ev.Tool == "AskUserQuestion" && ev.AgentID == "": // only the main session's owner answers count
		ownerAnswer(ev.Response.Answers, time.Now())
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

// ownerAnswer records the options the owner picked: "Grant #N: key +n" is a grant row, "valve key 8hex" an approval line.
func ownerAnswer(answers map[string]string, now time.Time) {
	for _, a := range answers {
		if m := reGrant.FindStringSubmatch(a); m != nil {
			appendState("grants.tsv", fmt.Sprintf("%s\t%s\t%s\t%s\n", now.Format("2006-01-02T15:04"), m[1], m[2], m[3]))
		} else if reValve.MatchString(a) {
			appendState("owner.tsv", a+"\n")
		}
	}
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
