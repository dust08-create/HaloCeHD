package main

import (
	"flag"
	"os"
)

func init() {
	register(&Cmd{
		Name:    "mcp",
		Short:   "serve the tools as an MCP server on stdin and stdout",
		Summary: "an MCP server on stdin/stdout: tools step, shot, press, hold, status, toggle, scene, map, menu return the picture with the result",
		Usage:   "xbx mcp [--ticket N]",
		Help: `
Speaks the Model Context Protocol (JSON-RPC 2.0, one message per line) on stdin and stdout, so an
agent can drive the console with tool calls: step, shot, press, hold, status, toggle, scene, map, menu.
A tool that acts returns a picture as an image content block in the same reply (one call = act + see).
The tools run the same commands as the CLI in this process (the seat is checked on every call) and
the PNGs are also kept in HaloCeHD/screenshots.

The seat: take it first (xbx --ticket N seat take). The server needs its own --ticket / XBX_TICKET (it refuses to start
without one, exit 2: no fallback to the seat holder) and names the ticket in every reply; release the seat when done.
Register it for an agent with the project's .mcp.json (command: toolchain/bin/xbx.exe, args: mcp; from a worktree
set XBX_EXE to the full path of xbx.exe, see docs/modules/tooling.md). Tool arguments are validated first:
buttons against data/pads.tsv, toggle and scene names, and nothing may start with "-".
A reply carries "ticket", and "boot_note" when the console restarted since xbx last looked; a crash is
an error reply saying crashed: true.
The tool descriptions carry the play card (xbx help play).

Exit codes: 0 stdin closed; 2 refused.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			return func(c *Ctx, _ []string) int {
				if c.Ticket == "" {
					return c.Refuse("no-ticket", "xbx mcp needs the ticket the console time is booked to: --ticket N or env XBX_TICKET=N (there is no fallback to the seat holder). Example: xbx --ticket 632 mcp", nil)
				}
				card, err := playCard()
				if err != nil {
					card = "(the play card could not be read: " + err.Error() + ")"
				}
				m := &mcpServer{c: c, tools: mcpTools(card), card: card, out: os.Stdout}
				m.serve(os.Stdin)
				return ExitOK
			}
		},
	})
}
