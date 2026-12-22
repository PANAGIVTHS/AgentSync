# Addons

An addon adds a command to `agent`, like `agent vivado status`. It's a small program that runs on your PC. It doesn't use Claude, so it costs no tokens. Each addon here is an official one: `agent addon install <name>`.

## Using them

```
agent addon                          # installed addons, and official ones you could install
agent addon install vivado           # an official one
agent addon install https://github.com/you/agent-hello.git [--ref v1.2]   # or a git repo, or a folder
agent addon update vivado | all      # official: from your AgentSync copy; git: the newest commit (or --ref)
agent addon rm vivado
```

Installing anything that isn't official shows its files and asks first: an addon runs as you, with your files and network. Installed copies are in `~/Agent/addons/<name>`, and `~/Agent/addons.json` records where each came from and which commit.

Every addon command gets these options from `agent`:

| Option | |
|---|---|
| `--project NAME` | the shared repo to work on (default: the one you're in) |
| `--watch` | keep it on screen, redrawn every `--every SEC` (2 s), until Ctrl-C |
| `--new-term` | open it, live, in a new terminal window (`$TERMINAL`, else gnome-terminal, konsole, kitty, alacritty, wezterm, xfce4-terminal, tilix, xterm) |

They appear under **Addons** in `agent --help`, and Tab completes their commands and options.

## Writing one

A folder with an `addon.json` and a program:

```json
{
  "name": "hello",
  "version": "1.0.0",
  "description": "one line for agent --help",
  "run": ["hello.py"],
  "commands": {"greet": "print a greeting", "count": "count something"},
  "default": "greet",
  "options": [
    {"flag": "--loud", "help": "a switch"},
    {"flag": "--name", "value": "who", "help": "an option with a value"}
  ]
}
```

- **name:** lowercase letters, digits and `-`. It can't be a built-in command (`push`, `mount`, …).
- **run:** a program inside the folder and its arguments. A `.py` file runs with the same Python as `agent`, so the standard library is always there and `rich` usually is.
- **commands and options:** what `agent <name>` accepts. Anything else is refused before your program runs. Options can't be `--project`, `--watch`, `--every` or `--new-term`.
- **Plain files only:** links are refused.

The program gets the command, then the options the user gave, as arguments: `hello.py greet --name bo`. It runs in the user's current folder, with these environment variables:

| Variable | |
|---|---|
| `AGENT_PROJECT` | the shared repo's name (unset outside one) |
| `AGENT_PROJECT_DESKTOP` | your copy of it |
| `AGENT_PROJECT_AGENT` | the agent's copy (`~/Agent/work/<name>`) |
| `AGENT_SCRATCH` | the agent's other folders in `~/Agent/work` (scratch copies it builds in, not shared repos), `:`-separated |
| `AGENT_ADDON_DATA` | a folder to keep state in (`~/Agent/addon-data/<name>`), kept across updates |
| `AGENT_ADDON_DIR` | the addon's own folder |
| `AGENT_ADDON_COLUMNS` | terminal width |
| `AGENT_ADDON_COLOR` | `1` when colours will show (in `--watch`, output is captured, so check this rather than isatty) |
| `AGENT_ADDON_WATCH` | `1` when redrawn by `--watch` |
| `AGENT_HOME`, `AGENT_PYTHON` | the agent's folder, and the Python running `agent` |
| `AGENT_CONTAINER` | the container's name, for `docker inspect` |

For `--watch`, print one screenful and exit. `agent` runs the program again on every refresh.

**Reading the agent's files:** `AGENT_PROJECT_AGENT` and the rest of `~/Agent/work` are written by the agent. Treat them as untrusted, the way `agent checkup` does:
- never run anything from them, and don't follow links (`os.walk(..., followlinks=False)`, skip `is_symlink()`);
- remove control characters and escape sequences from any text you print;
- cap how much you read.
