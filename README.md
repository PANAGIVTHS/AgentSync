# agent

A Claude Code agent that lives in one Docker container on your machine. You give it tasks from the Claude Code web UI or app; it works on its own copy of your repos and commits on `agent/<task>` branches. You review and merge in VS Code, and push from your own account. The agent cannot push anywhere.

```text
Browser / app (claude.ai/code) ──Remote Control──▶ agent container
                                                   /work/<repo>   the agent's clone; task = branch agent/<task>
                                                   /vault         Obsidian memory, searched by keyword
                                                   /tools         programs it installs, kept across rebuilds
Your repo ──agent push (automatic after commits)──▶ read-only mirror ──▶ the agent's clone
Your repo ◀──agent pull (fetches agent/* only)──────────────────────── the agent's clone
```

## Install on a machine

Needs Linux (or macOS) with Docker Engine + Compose, git, and Python 3.9+. Your user must be able to run `docker` without sudo.

```bash
git clone --depth 1 <this repo> ~/.local/share/agent/src
~/.local/share/agent/src/install.sh
agent login
```

`install.sh` creates a small Python environment for the CLI (`~/.local/share/agent/venv`, with Rich for tables and coloured output). If that isn't possible, for example on Ubuntu without `python3-venv`, the CLI still works with plain output. It then puts `agent` on your PATH (`~/.local/bin`), installs tab completion for your shell, and runs `agent setup`, which:
- asks where to keep the agent's data the first time, listing each disk with its free space and suggesting the one with the most (`./install.sh --home /data/Agent` skips the question). The choice is saved in `~/.config/agent/config.json`;
- installs the agent's Claude config;
- creates the Obsidian vault;
- builds the image, pinning the Claude Code version it installed;
- starts the container.

`agent login` signs the container in to your Claude subscription, once per machine.

`--depth 1` keeps only the current version of this repo (a few hundred KB), not its history. Any clone works, though; a full one is fine if you develop the agent itself.

## Update

```bash
agent update --check     # what's new, and whether a newer Claude Code exists
agent update             # get it
agent update --claude    # also upgrade Claude Code inside the image
```

`agent update`:
- **Updates the install folder.** For a `--depth 1` clone it replaces the folder with the new version and deletes the old one, so only one version is ever kept. For a full clone it fast-forwards. It stops if you have local changes there.
- **Re-runs `install.sh`.** That refreshes the CLI's Python packages, the agent's Claude config and skills, and tab completion.
- **Rebuilds only what changed.** The image is rebuilt only when `container/` changed or you pass `--claude`, and the previous image is removed.

Your login, vault and shared repos are kept.

## Share a repo or a folder

```bash
agent share ~/Projects/fpga-cam          # dry run: shows exactly what it will do
agent share ~/Projects/fpga-cam --yes
agent attach                             # first time only: accept the folder trust prompt in window rc-fpga-cam
```

Sharing:
- **Creates a read-only mirror** of your branches. Only committed history goes in, never your working files.
- **Gives the agent its own clone** of that mirror.
- **Adds a fetch-only remote `agent`** to your repo.
- **Adds hooks** that send each commit to the mirror automatically.

The repo then shows up in claude.ai/code as `fpga-cam`.

**A plain folder works too.** If the folder isn't a git repo, `agent share` makes it one: local only, with no remote, so nothing goes to GitHub. It commits the folder's files as a first commit, leaving out caches and build output (`node_modules/`, `__pycache__/`, `.venv/`, …) and files over 50 MB. From then on it works like any shared repo: commit (in VS Code, or `git commit -am …`) and the agent gets your changes, or send uncommitted ones with `agent push --wip`. `agent unshare` leaves the folder as a git repo; delete its `.git` folder if you don't want that.

### Secrets

Some files the agent should never get: `.env` files, keys, credentials, private notes.

- **Found for you.** `agent share` looks for files that are secret by name (`.env`, `*.pem`, `*.key`, `id_rsa`, `credentials.json`, `secrets.yaml`, `.npmrc`, `.ssh/`, …) and keeps them out. Its dry run lists them, so you can check. `--no-detect` turns that off.
- **Your own choice.** `--secret PATH`, repeated as often as you like, keeps out any file or folder. Tab completes the paths.
- **Keys inside ordinary files.** The dry run also warns about files that *contain* something that looks like a key or token, such as `config.py` with an API key in it, so you can add them.
- **Changed later** with `agent secrets` (Tab completes paths):

  ```bash
  agent secrets                    # list them, and whether each is kept out
  agent secrets add .env private/  # keep these out
  agent secrets rm private/        # share it again
  ```

They're listed in your repo's private exclude file, `.git/info/exclude`. It works like `.gitignore`, but isn't part of the repo, so nothing changes in your files or on GitHub. Git then never commits them, so they never reach the agent, and `agent push --wip` leaves them out too.

**What's already committed can't be taken back.** Excluding a file stops it being committed from now on. If it was committed before, it's in your history, and the agent has that history. `agent share` and `agent secrets add` warn you when that's the case. For a file that's still tracked, `agent secrets add PATH --untrack` also stops tracking it; that's staged, for you to commit. If such a file holds a password or key, change it.

## Daily use

In the browser, open the repo and start a session. Just describe the work: the agent starts a task branch (`agent/<name>`) from your default branch by itself before its first change. The commands below are optional, for when you want to pick the name or the starting branch:

| Type | What happens |
|---|---|
| `/task uart-fix fix RX framing at 921600` | Branch `agent/uart-fix` from your default branch, then it works |
| `/task hls from feat/dsp pipeline the FIR` | Same, starting from your `feat/dsp` |
| `/status` | Task branches, what's ready for review |
| `/handoff` | Rebases onto your latest work, writes a short review summary, saves what it learned |

In your terminal, from inside your repo:

```bash
agent pull                 # fetch the agent's branches (as agent/<task>); your files are untouched
agent review uart-fix      # summary + commits, then VS Code with every change shown as staged
agent merge uart-fix       # the agent's changes appear in your repo as staged files
```

Then commit in VS Code (or `git commit`) and `git push`, from your account.

**It works like HermesSync's sync.** The agent only changes files; you take them into your repo as your own work:
- `agent merge` stages the agent's changes. It doesn't commit, and it doesn't bring the agent's commits into your history.
- You check them in VS Code, fix anything you like (a rename doesn't need another round with the agent), then commit.
- The commit message is pre-filled from the agent's commit titles, with any co-author lines removed. On GitHub it's a normal commit by you: no agent commits, no Claude co-author.
- Conflicts open in VS Code under **Merge Changes**.
- `git reset --merge` undoes the whole thing.

Options:
- `agent merge <task> --commit` stages and commits in one go, with the pre-filled message.
- `agent merge <task> --merge` does a real git merge instead, if you ever want the agent's own commits in your history.
- `agent pull <task> --overwrite` makes your files exactly match the agent's branch and stages the difference, whatever state your repo is in. Use it for uncommitted changes you don't care about, a merge that went wrong, or a task where the agent rewrote history, which `agent merge` can't handle. Your previous uncommitted work is saved first, and the command prints how to restore it; secret files like `.env` are never deleted.

**After you've taken a task.** Once you commit, the task shows as `merged` in `agent pull`. If you give the agent follow-up work on the same task:
- it continues from your latest commit, so nothing is offered twice;
- `agent pull` shows only what's new since your last merge, and `agent review` shows only that;
- `agent merge` takes only that.

**Editing the review copy.** You can also edit the copy that `agent review` opens. Your edits are never thrown away:
- `agent merge` brings them into your repo along with the agent's changes.
- Running `agent review` again carries them into the fresh copy.
- `agent review <task> --close` saves them as a patch and tells you where.

`agent push --wip` also sends everything you haven't committed: edits (staged or not) and new files. Files your `.gitignore` excludes, and secrets like `.env` or `*.key`, are left out. Your files and staging area stay as they are. The agent sees the snapshot as `desktop-wip/<branch>`; tell it to use it. Run it again after more edits. Other commands:
- `agent list` and `agent doctor` show what's shared and whether everything is healthy.
- `agent checkup` reports what the agent has been doing and anything risky (see [Checkup](#checkup)).
- `agent up`, `agent down` and `agent logs` start, stop and show the container.
- `agent shell` opens a shell inside it.
- `agent secrets` lists, adds or removes files the agent never gets (see [Secrets](#secrets)).
- `agent mount` lists, adds or removes folders from your PC the agent may read, such as a Vivado install (see [Lend a folder from your PC](#lend-a-folder-from-your-pc)).
- `agent board` shows what the agent is working on, waiting on you for, and has done (see [Board](#board)).
- `agent addon` lists, installs, updates or removes addons: extra commands such as `agent vivado` (see [Addons](#addons)).
- `agent unshare --project NAME` stops sharing a repo.

## Tab completion

`agent completion install` sets it up for your shell (`install.sh` does this for you). It adds one line to `~/.bashrc` or `~/.zshrc`; fish needs none. Then open a new terminal. Tab completes commands, options, your shared repos, and the agent's task names:
- Task names come straight from the agent's clone, so they complete before `agent pull`.
- They complete from any folder: your repo, the review copy, or anywhere if you share only one repo. Otherwise add `--project NAME`.
- When several things match, each is listed with a description: the task's last commit, or what a command does.
- zsh and fish also colour and group the list. In bash, the part you've typed is highlighted. Set `AGENT_COMPLETION_COLORS=0` to leave your readline colours alone.

`agent completion bash|zsh|fish` prints the script instead, if you'd rather install it yourself.

## Disk space

`agent storage` shows what takes space, and where:
- **The agent's data:** repos it works on, mirrors, review copies, its login, the vault and its tools, with free space on that disk.
- **Docker's data:** the agent image, old agent images, the build cache, and the container's own files. Docker keeps these in its own folder (usually `/var/lib/docker`, on your system disk) wherever the agent's data is.

Ways to free space:
- **Old images.** Each rebuild (re-running `./install.sh`) used to leave the previous image behind, about 1 GB each. Builds now remove it. `agent storage clean` removes any left from earlier builds. It only touches images built from this repo.
- **Build cache.** `agent storage clean --build-cache` also clears Docker's build cache. That cache belongs to all your Docker projects, so it asks first.
- **The agent's temporary files.** `agent storage clean --temp` deletes the archives in `tools/downloads` (already unpacked; the manifest keeps where each came from), and the pip, uv and npm caches in `tools/caches` and the agent's home. Installed tools aren't touched, and a cache only refills when a tool needs it. It shows what it will delete and asks first. `agent storage` shows how much there is.
- **Everything at once.** `agent storage clean --all` does `--temp` and `--build-cache` together.
- **Logs.** Container logs are capped at 30 MB.

Moving things to another disk:
- **The agent's data:** `agent storage move /data/Agent` stops the container, moves everything, updates your repos' `agent` remotes, and starts it again. If the old folder was `~/Agent`, it becomes a link to the new one.
- **Docker's data:** `agent storage docker-move /data/docker` prints the commands that move Docker's data folder. They need root, so you run them yourself.

`agent setup` and every build warn when Docker's disk is low, and `agent doctor` checks it too.

## Memory: the Obsidian vault

`~/Agent/vault` is a normal Obsidian vault: open that folder in Obsidian to browse it. The agent writes and maintains it itself with the `vault` tool:
- **Notes are short and tagged.** Each one is a short Markdown file. Its `tags` (Obsidian tags) are its search keywords.
- **Lookup by keyword.** `vault find <keywords>` ranks notes by tag, title and text matches, and returns one line per note. The agent reads only the notes it needs.
- **Automatic hints, cheaply.** A hook checks each prompt against note tags and titles, and lists up to 3 note paths, about 20 tokens each. It only uses notes for the repo you're in plus general ones, and only on real evidence: a specific tag like `verilator`, or several keywords. A common word like "tests" alone isn't enough. Otherwise it adds nothing.
- **Repo notes and general notes.** `projects/<repo>/` holds facts about one repo. `topics/` holds what's true everywhere (a tool, a language, a technique); `vault lint` suggests one when the same tag turns up in three repos' notes.
- **Kept clean as it's written.** When the agent saves a note, `vault` points out what doesn't belong in one, and the agent fixes it:
  - container setup, which belongs in `/tools` and its manifest;
  - results of a single run;
  - details about one session;
  - personal details;
  - notes that are too long.
- **Kept current.** The agent saves durable lessons at `/handoff` and fixes wrong notes when it finds them. `vault lint` also flags stale, unfindable or duplicate notes.
- **An index for Obsidian.** `Index.md` is rebuilt on every change: recently updated notes first, then every note by repo.
- **History.** Every change is committed to the vault's git history, so you can see or undo anything.

## Tools the agent installs

When a task needs a program the image doesn't have (a newer Verilator, `uv`, a JDK, Chromium's libraries), the agent installs it into `/tools`. That's `~/Agent/tools` on your PC: kept across restarts, rebuilds and updates, never shared into your repos, and never run by anything on your PC.

- **Ready in every shell.** `/tools/bin` is on PATH. Bash reads `/tools/env.sh` before every command, which sets `JAVA_HOME` from `jdks/current` and loads per-tool settings from `env.d/`. A new tool needs no Dockerfile or Compose change and works on the agent's next command.
- **Package managers land there too.** `pip install --user`, `npm install -g` and `uv tool install` install into `/tools`, and their caches live in `/tools/caches`.
- **Can't replace system commands.** `/tools/bin` comes after the system folders on PATH, so a downloaded program can't stand in for `git` or `python3`.
- **Rules the agent follows:** reuse before installing; official release pages over https only; verify the published checksum (`tools fetch <url> --sha256 …` refuses a mismatch); never `curl … | sh`; libraries for one program are used only by that program's launcher.
- **A manifest of everything.** `tools record` writes each install to `/tools/manifest.json`: version, source URL, checksum, size, and which repo needed it. `tools list` shows it. On a new PC the agent can reinstall from it, and `agent checkup` compares the folder with it.

The image itself has `pip` and `venv`. For something every session needs, add the Debian package to `container/packages.txt` instead and run `./install.sh`.

## Lend a folder from your PC

Some tools are too big, or need your login to install: Vivado is about 80 GB and its installer needs your AMD account. Instead of a copy, lend the agent your own install, read-only:

```
agent mount add /data/AMD/2025.2     # the folder that holds Vivado/ (and Vitis/, …)
agent mount                          # list them, and whether each is read-only in the container
agent mount rm /data/AMD/2025.2      # take it back
```

- **Same path inside.** It's mounted at the path it has on your PC, because installers write absolute paths into their settings scripts (`settings64.sh`). `$AGENT_HOST_MOUNTS` lists them for the agent.
- **Read-only.** The agent can run the tool but never change or delete your install. Tools like Vivado write only to the user's home (`~/.Xilinx`), the project folder and `/tmp`, all inside the container. `agent checkup` flags a lent folder that's writable or missing.
- **Applied right away.** `agent mount add` restarts the container if it's running (chats reconnect on their own). Lent folders are in `~/Agent/mounts.yaml`, made by `agent mount` and `agent setup`. A folder that's gone from your PC is left out instead of stopping the container from starting.
- **The agent wires it up.** It adds a launcher in `/tools/bin`, any missing libraries in `/tools/sysroot/<tool>`, and records it as `tools record vivado --source host:/data/AMD/2025.2/Vivado …`.
- **Refused:** `/`, your home folder or any folder holding it, hidden folders in your home (`~/.ssh` and the like), shared repos and folders inside them (their secrets would get past `agent secrets`), the agent's own folder, and paths that would hide the container's own (`/usr`, `/etc`, `/tools`, `/work`, …).
- **Hardware.** FPGA boards are reached over the network through `hw_server` (port 3121), on your PC or someone else's, not as USB devices in the container. The agent programs a board only when you ask it to in that chat.

## Board

`agent board` is a kanban board of the agent's work in the repo you're in (outside a repo: every repo).

```
agent board                         # Ideas · Working · Waiting for you · Review · Done (7 days)
agent board add "notify addon" --note "desktop notifications when a build finishes"
agent board rm 3                    # drop idea #3
agent board --watch                 # live; or --new-term for its own window
```

Then tell the agent "work on #1" or "take the next idea".

- **Ideas** are yours, or the agent's when you ask it to keep something for later.
- **Working:** the agent's unmerged branches without a handoff. ● means it's active right now, ○ means paused. Long tasks show a progress note like "3/5 opt stage".
- **Waiting for you:** the agent is blocked on you, with its question. It leaves this column once the agent commits again or carries on.
- **Review:** handed off, not merged yet, with the `agent review` command to run.
- **Done:** merged in the last 7 days.

Working, Review and Done come from branches, handoffs and merges, so they're always right. Only ideas, questions and progress notes are stored, in `~/Agent/handoffs/<repo>/board.json`. The agent writes them with its `board` command; `agent-task` moves cards on start and handoff by itself.

## Addons

Addons are extra commands for things you check often, like `agent vivado`. They run on your PC without Claude, so they cost no tokens. Official ones ship in `addons/`; others install from a git URL or a folder, after showing you their files. How to write one: [addons/README.md](addons/README.md).

```
agent addon install vivado
agent vivado                     # runs in the repo you're in: your copy and the agent's
agent vivado --watch             # live, until Ctrl-C
agent vivado --new-term          # live, in its own terminal window
agent vivado log --run impl_1    # the last lines of that run's log
agent addon install top
agent top --watch                # what the agent's container is doing to your PC, live
```

**`agent top`** shows your PC's and the container's CPU and RAM, then each open chat: which repo, what it's running right now (e.g. `Vivado vivado · implementation.tcl in area-builds/loadmux`), and its CPU and RAM including everything it started. Processes no chat owns any more, like a build left running in the background, get a row of their own. Below that come the busiest processes (`--mem` sorts by memory, `--all` lists every one), then each clone's branch and its last commit or checkout. It warns when two Vivado builds run at once, when your PC is low on memory, and when something big is running without a chat. It only reads `/proc`, the container's cgroup and the clones' `.git` files; it runs nothing in the container. CPU is measured over 0.8 s, like `top`.

**`agent vivado`** looks in your copy of the repo, the agent's, and the agent's scratch folders in `~/Agent/work` (e.g. copies it builds variants in). It shows each Vivado project's build as one block: overall progress and ETA, the main run in full, and one line per other run (a block design's out-of-context IP runs). Copies of runs a build tool archives in hidden folders, and its own sessions that only create projects, aren't counted. For each run it shows its steps (✓ link ✓ opt ▶ place · route · bitstream), the current phase, elapsed time, % done and an ETA, WNS/WHS once routing reports them, and error and warning counts. It reads what any Vivado run leaves on disk (`runme.log`, the step markers, `vivado.log`), so GUI, Tcl script, project and non-project runs all work. The first build of a project shows a rough `~%` and no ETA. Once one has finished, the ETA comes from how long the last builds of that project took, start to end, in any copy of the repo. Between runs (synthesis done, implementation not started yet) it says what usually comes next instead of calling the build finished. Runs that finished more than a day ago are hidden (`--all` shows them). A run on your PC whose Vivado has exited shows as stopped. One with no new output for 30 minutes is flagged.

## Checkup

`agent checkup` answers "has the agent done anything odd?". It only reads: nothing from the agent's folders is run, links are never followed, and it doesn't use Claude, so it costs nothing. By default it covers what happened since your last checkup (`--all` for everything).

| Section | What it checks |
|---|---|
| Its own settings | Its `settings.json`, `CLAUDE.md` and skills match what `agent setup` installed. Lists skills, plugins, hooks or MCP servers added since. Skills that Claude Code copies from your claude.ai account (`skills/synced/`) are only listed: each one's description goes into every chat, so turn off those you don't use in claude.ai. |
| Git safety | Pushing is still disabled, the commit hook still applies, remotes still point at the read-only mirror, and no agent commits on branches outside `agent/*`. A branch left behind after you rewrote your own history isn't flagged. |
| Commands it ran | Scans the saved chats for commands worth a look (only where a command starts, so a word in a file the agent was editing doesn't count): `sudo`, piping a download into a shell, setuid files, pushes, changing git safety settings, skipping hooks, deleting whole folders, editing its own settings, reaching for your PC or network, background processes. |
| Tools folder | Links pointing outside `/tools`, setuid files, files not in the manifest, installs without a checksum, changes to `env.sh`. |
| Secrets | Keys and tokens in the vault, handoffs and unmerged agent branches (shown masked). Also lists files in agent branches that your own tools act on by themselves: `.vscode/`, `.claude/`, `.github/workflows/`, `.envrc`, `.gitattributes` and similar. Look at those closely before merging. |
| Container right now | Folders lent from your PC that are writable or not mounted, processes besides the usual ones, and open network ports with the process that opened each. Ports open only inside the container (Claude Code's own, Docker's DNS on 127.0.0.11, a local dev server) aren't flagged. |
| Activity | Chats, commands, vault notes, handoffs, tools and agent commits in that period. |

✗ marks a problem and makes it exit with an error; ! marks something to look at. Changed settings, git safety settings and `env.sh` are put back by `agent setup --no-build` (it keeps a backup of what it replaces). For tool problems, ask the agent to run `tools check` and fix what it reports.

## Usage overhead

This setup is designed to cost about the same as using Claude Code normally:

| Added | Cost |
|---|---|
| `~/.claude/CLAUDE.md` | About 850 tokens, once per session, cached after |
| 4 skills | Only their one-line descriptions load until used |
| Push guard hook | 0 (a script; prints only when it blocks a push) |
| Vault hint hook | 0 unless a note strongly matches the prompt |
| Remote Control | 0 |

There are no background agents, no automatic tidy passes, and no hooks that make Claude take extra turns.

What keeps sessions cheap:
- **`quiet`.** Builds and test runs go through `quiet <cmd>`. It keeps the full log in `/tmp/agent-logs` and shows the agent only the status, the summary ("45 passed, 2 failed"), the first distinct errors with line numbers (Verilator `%Error`, `$fatal`, assertions, tracebacks, compiler errors) and the tail. A 50,000-line simulation log costs about 40 lines.
- **Explore first.** Broad searches go to a read-only search subagent. Only its conclusion enters the chat, not the files it read.
- **Notes per repo.** The first time the agent gets a repo's tests running, it saves how, so later sessions don't work it out again.
- **New chats for new work.** A long chat re-reads all of its history on every turn. After `/handoff`, start a new chat for unrelated work; the vault and the handoff carry the context.

## Safety model

**What prevents pushing.** These are structural, not instructions to the agent:
- The mirror is mounted read-only.
- The container has no git credentials.
- The agent's git config rewrites every push URL to an invalid one.

**Extra checks.** A Bash hook blocks `git push` early and saves a wasted turn. A git hook rejects commits outside `agent/*` branches.

**Your side.** On your side, git only ever **fetches** from the agent's clone. Nothing executes inside agent-controlled git folders, and the remote has push disabled. `agent review` strips terminal escape codes from text the agent wrote.

**What the agent can reach.** It has full access inside its container: its clones, the vault, its tools, and its own Claude settings, including your Claude login. The worst case is damage to its own copies, or someone using your subscription (`agent login` again replaces the token). Your repo and GitHub stay untouched. Folders you lend with `agent mount` it can read but not change. It can reach the internet and, like any program on your network, services on your PC or LAN that accept network connections.

**Downloads.** Everything it installs stays in `~/Agent/tools` as plain files. Nothing on your side runs them, and `agent storage` and `agent checkup` never follow links out of that folder. The container runs as your user, not root, so it can't create files that run as root.

**Checking up.** `agent checkup` shows whether any of the above was tampered with, and what the agent ran.

## Adding tools

The agent installs what it needs into `/tools` itself (see [Tools the agent installs](#tools-the-agent-installs)). To bake something into the image instead, add its Debian package to `container/packages.txt` and run `./install.sh`. A tool already installed on your PC, like Vivado, can be lent instead (see [Lend a folder from your PC](#lend-a-folder-from-your-pc)).

## Layout

```text
cli/agent.py              host CLI (Claude-themed Rich output when available, plain otherwise)
requirements.txt          Rich + rich-argparse for the CLI's venv
container/                Dockerfile, compose, packages.txt, gitconfig
container/bin/            in-container tools: agent-task, vault, tools, quiet, agent-guard, agent-supervisor
container/githooks/       pre-commit: commits only on agent/* branches
claude/                   CLAUDE.md, settings.json (hooks), skills: task, handoff, status, vault
vault-template/           starting vault
tools-template/           env.sh and README for the agent's /tools folder
addons/                   official addons (vivado) and how to write one
tests/                    python3 -m unittest discover -s tests
~/Agent/ (per machine)    .env, compose.yaml, mounts.yaml, addons.json, addons/, addon-data/, home/, work/, mirrors/, handoffs/, vault/, review/, tools/
```

## Tests

```bash
python3 -m unittest discover -s tests
```

They use throwaway repos and a temporary `AGENT_HOME`, and never touch `~/Agent` or your projects. The Rich output tests run only when Rich is installed for that Python, e.g. with `~/.local/share/agent/venv/bin/python -m unittest discover -s tests`. Docker and Remote Control aren't exercised by the tests; `agent doctor` checks them on a real machine.
