package main

import (
	"flag"
	"os"
)

func init() {
	register(&Cmd{
		Name:    "mcp",
		Summary: "an MCP server on stdin/stdout: tools step, shot, press, hold, status, toggle, scene, map, menu return the picture with the result",
		Usage:   "xbx mcp [--ticket N]",
		Help: `
Speaks the Model Context Protocol (JSON-RPC 2.0, one message per line) on stdin and stdout, so an
agent can drive the console with tool calls: step, shot, press, hold, status, toggle, scene, map, menu.
A tool that acts returns a picture as an image content block in the same reply (one call = act + see).
The tools run the same commands as the CLI in this process (the seat is checked on every call) and
the PNGs are also kept in HaloCeHD/screenshots.

The seat: take it first (xbx --ticket N seat take). The server uses its own --ticket / XBX_TICKET, and
without one the ticket of whoever holds the seat when a tool is called; release the seat when done.
Register it for an agent with the project's .mcp.json (command: toolchain/bin/xbx.exe, args: mcp).
The tool descriptions carry the play card (xbx help play).

Exit codes: 0 stdin closed; 2 refused.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			return func(c *Ctx, _ []string) int {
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
