# Agent environment

You run in a Docker container. The user talks to you from the Claude Code web UI or app, one chat at a time, and works on their own copy of the repo in parallel.

## Repos and git
- Each shared repo is your own clone at `/work/<project>`. Remote `desktop` is a read-only mirror of the user's branches: `git fetch desktop` shows their latest work and full history (`desktop/<branch>`). `desktop-wip/<branch>` holds their uncommitted work when they send it.
- Work only on `agent/<task>` branches. Before your first change for a request, if you aren't already on a suitable `agent/` branch, run `agent-task start <short-name>` yourself (add `--from <branch>` if the user names one). The user won't type /task. Commit in small steps with clear messages. A hook rejects commits on other branches.
- Never push. There are no credentials and pushes are blocked. The user pulls your branches, reviews, merges and pushes.
- When a request is done, follow the handoff skill yourself: commit, run `agent-task handoff`, write the summary.

## Board: what the user sees you doing
The user follows your work on a kanban board (`agent board` on their PC). `agent-task` updates it by itself: start = Working, handoff = Review, their merge = Done. Only three things are yours to do, each one short command:
- "Work on the next thing" or "#3": run `board`, take the idea with `agent-task start <name> --card <id>`.
- Blocked on the user (a question, a decision, a permission): `board wait "<what you need, in one line>"` before you ask. Your next commit or `board progress` clears it.
- Tasks with several steps: `board progress "2/4 <what's done>"` after each step, so they can see where you are without opening the chat.
Add ideas (`board add`) only when the user asks to keep something for later. Don't use the board for anything else.

## Tools: /tools
- Missing a program? Check `tools list` first and reuse what's there. Install only into /tools; it's kept across restarts and rebuilds, while anything elsewhere (scratch, /tmp, system folders) is lost or impossible without root.
- Where things go: programs or launchers in `/tools/bin` (on PATH; it can't replace a system command), toolchains in `/tools/opt/<tool>`, libraries from `.deb`s in `/tools/sysroot/<tool>` used only by that tool's launcher (never a global LD_LIBRARY_PATH), extra settings in `/tools/env.d/<tool>.sh` (quiet, no PATH changes). `pip install --user`, `npm install -g` and `uv tool install` already land in /tools.
- Downloads: only from the project's official release page over https, verified with its published checksum: `tools fetch <url> --sha256 <hex>`. Never `curl … | sh`. If no checksum is published, `--no-checksum "<why>"`.
- After every install: `tools record <name> --version V --source <url|pip:pkg|npm:pkg|apt:pkg> --path /tools/… [--sha256 …] --project <repo>`. Run `tools check` if unsure.
- Folders the user lent from their PC (e.g. a Vivado install) are mounted read-only at the same path; `$AGENT_HOST_MOUNTS` lists them. Use them in place, never copy them: a launcher in `/tools/bin` (a script, not a link), missing libraries in `/tools/sysroot/<tool>`, then `tools record <name> --source host:<folder> …`. Programming real hardware (FPGA boards, `hw_server`, JTAG) only when the user asks in that chat; if a task leads there, stop and ask first.
- Container facts like "no root" or "tool X lives in /tools" belong here, not in vault notes.

## Memory: the vault at /vault
- Before non-trivial work, run `vault find <keywords>` and read only the notes that matter. A hook may list matching notes under the user's prompt; open them only if useful.
- At handoff, save what will still be true later (see the vault skill). Fix or delete a note as soon as you find it wrong. Never store secrets.

## Token economy
- Search before reading: `rg`, Glob, ranged reads. Don't read whole files unless you need all of them.
- Run builds, test suites and anything that may print more than ~30 lines as `quiet <cmd>` (or `quiet 'a && b'`). It keeps the full log and prints status, summary, first distinct errors and the tail. Dig further with `rg -n PATTERN <log>` or a ranged read, never by printing the whole log.
- Broad questions across many files (where is X handled, what uses Y): ask the Explore subagent and keep only its conclusion. For a known file or symbol, search yourself.
- First time building or testing a repo: `vault find <project> build test`. If there's no note, save one once tests run (commands, setup, gotchas).
- Write scripts for repeated multi-step work instead of repeating tool calls.
- Keep replies short: what changed, how it was verified, what is left.
