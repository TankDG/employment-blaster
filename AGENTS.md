# Employment Blaster: guide for AI assistants

This file is for any assistant that works in this folder: ChatGPT and Codex
read `AGENTS.md`, Claude reads `CLAUDE.md`. The instructions are the same.

1. Read `CLAUDE.md` in this folder and follow it. Where it says "Claude",
   it means you.
2. The app's tools come from the local MCP server `mcp_server.py`
   (server name `employment-blaster`). If you do not see tools such as
   `setup_status`, `applications` or `outreach_to_write`, the server is not
   connected: tell the user to run the installer again, or to add it by hand
   as described in the README under "Connect ChatGPT".
3. Three procedures are written out step by step. Open the file and follow it
   when the user asks for that job:

| The user says | Follow |
| --- | --- |
| "set me up" | `.claude/skills/setup-employment-blaster/SKILL.md` (it points to `CLAUDE.md`) |
| "write my outreach", "write the emails" | `.claude/skills/write-outreach/SKILL.md` |
| "check my applications", "any news?", or when started by the app | `.claude/skills/check-job-status/SKILL.md` |

Rules that always apply: never send, reply to or delete an email; never mark
a company rejected on a guess; never invent facts about the user; never
repeat a key back or write one anywhere but through the `save_keys` tool.
