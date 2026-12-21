#!/usr/bin/env python3
"""Vivado run status for `agent vivado` (standard library only; no Claude, no tokens).

Works from what every Vivado run leaves on disk, whether it was started from the GUI, a Tcl
script, project mode or non-project mode:
  - project runs (<project>.runs/<run>/): runme.log, the step markers .<step>.begin.rst /
    .end.rst / .error.rst, and the run script's `start_step` list (the plan);
  - any other Vivado log (vivado.log from the GUI or a non-project script).
% done comes from how long each step took the last time this run finished (saved in
AGENT_ADDON_DATA), or rough step weights before that. The agent's folders are read only:
links are never followed, and text from logs is printed without control characters.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import socket
import sys
import time
from pathlib import Path

PRUNE = {"node_modules", "venv", "__pycache__"}  # and every hidden folder (.git, .Xil, tools' own archives)
PRUNE_SUFFIX = (".cache", ".gen", ".hw", ".ip_user_files", ".sim", ".srcs")
MAX_ENTRIES = 200_000      # stop walking a huge tree after this many files and folders
MAX_READ = 16 * 1024 ** 2  # read at most the last 16 MB of a log
RECENT = 24 * 3600         # finished runs older than this are hidden unless --all
QUIET = 30 * 60            # a running log with no output for this long is flagged
SETTLE = 10 * 60           # a build counts as finished once it's been quiet this long (the next run may follow)

# The commands that make up a flow, in order, with rough shares of the time they take.
WEIGHTS = {"synth_design": 1.0, "link_design": 0.05, "opt_design": 0.07, "power_opt_design": 0.05,
           "place_design": 0.33, "post_place_power_opt_design": 0.03, "phys_opt_design": 0.08,
           "route_design": 0.32, "post_route_phys_opt_design": 0.05, "write_bitstream": 0.10,
           "write_device_image": 0.10}
STEP_OF_RUN = {"init_design": "link_design"}  # project-run step name -> the command it runs

CMD = re.compile(r"Command: (\w+)")
DONE = re.compile(r"(\w+) completed successfully")
FAILED = re.compile(r"ERROR: \[Common 17-39\] '(\w+)' failed|(\w+) failed\b")
ELAPSED = re.compile(r"Time \(s\): cpu = [^;]*; elapsed = (\d+):(\d+):(\d+(?:\.\d+)?)")
PHASE = re.compile(r"Phase (\d+(?:\.\d+)*) (.+?)(\s*\| Checksum.*)?$")
SYNTH_STAGE = re.compile(r"(Start|Finished) (.+?)(?:\s*:\s*Time \(s\).*)?\s*$")
TIMING = re.compile(r"Timing Summary \| WNS=(\S+)\s*\| TNS=(\S+)\s*\| WHS=(\S+)")
SESSION = re.compile(r"Start of session at: (.+)$")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


# ---------------------------------------------------------------- output

COLOR = os.environ.get("AGENT_ADDON_COLOR") == "1" or (sys.stdout.isatty() and "NO_COLOR" not in os.environ)
STYLES = {"head": "1;38;2;217;119;87", "ok": "1;38;2;78;186;101", "warn": "1;38;2;255;193;7",
          "bad": "1;38;2;255;107;128", "muted": "38;2;153;153;153", "bar": "38;2;217;119;87",
          "path": "38;2;177;185;249", "bold": "1"}


def c(text: str, style: str) -> str:
    return f"\x1b[{STYLES[style]}m{text}\x1b[0m" if COLOR and text else text


def clean(text: str) -> str:
    """Log text, safe to print: no escape sequences or control characters."""
    return CONTROL.sub("", ANSI.sub("", text))


def width() -> int:
    try:
        return max(40, min(120, int(os.environ.get("AGENT_ADDON_COLUMNS", "")) - 2))
    except ValueError:
        return 80


def visible(text: str) -> int:
    return len(ANSI.sub("", text))


def fit(text: str, n: int) -> str:
    return text if len(text) <= n else text[:max(1, n - 1)] + "…"


def duration(sec: float) -> str:
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def ago(sec: float) -> str:
    sec = max(0, sec)
    for unit, n in (("d", 86400), ("h", 3600), ("min", 60)):
        if sec >= n:
            return f"{int(sec // n)} {unit} ago"
    return "just now"


# ---------------------------------------------------------------- finding runs

def safe_file(p: Path) -> bool:
    try:
        return p.is_file() and not p.is_symlink()
    except OSError:
        return False


def find(root: Path) -> tuple[list[Path], list[Path]]:
    """(project run folders, other Vivado logs) under root. Never follows links."""
    runs, logs, seen = [], [], 0
    for top, dirs, files in os.walk(root, followlinks=False):
        seen += len(dirs) + len(files)
        if seen > MAX_ENTRIES:
            break
        here = Path(top)
        dirs[:] = [d for d in dirs if d not in PRUNE and not d.startswith(".") and not d.endswith(PRUNE_SUFFIX)
                   and not (here / d).is_symlink()]
        if "runme.log" in files or ".vivado.begin.rst" in files:
            runs.append(here)
            dirs[:] = []  # a run folder holds nothing else of interest
            continue
        for f in files:
            if f.endswith(".log") and ".backup." not in f and safe_file(here / f) and vivado_log(here / f):
                logs.append(here / f)
    return runs, logs


def vivado_log(p: Path) -> bool:
    try:
        with p.open("rb") as fh:
            head = fh.read(2048)
    except OSError:
        return False
    return b"Vivado v" in head and b"Start of session" in head


def read_log(p: Path) -> list[str]:
    if not safe_file(p):
        return []
    try:
        with p.open("rb") as fh:
            size = fh.seek(0, 2)
            head = b""
            if size > MAX_READ:
                fh.seek(0)
                head = fh.read(4096)  # keeps "Start of session"
                fh.seek(size - MAX_READ)
            else:
                fh.seek(0)
            data = head + fh.read()
    except OSError:
        return []
    return data.decode("utf-8", "replace").splitlines()


def mtime(p: Path) -> float | None:
    try:
        return p.lstat().st_mtime
    except OSError:
        return None


# ---------------------------------------------------------------- reading a log

class Step:
    @property
    def phase(self) -> str:
        """The innermost phase still open, e.g. "Phase 2.3 Update Timing"."""
        if not self.phases:
            return ""
        stages = [k for k in self.phases if k.startswith("~")]  # synthesis: the last one started
        if stages:
            return self.phases[max(stages, key=lambda k: int(k[1:]))]
        num = max(self.phases, key=lambda k: (k.count("."), [int(x) for x in k.split(".")]))
        return f"Phase {num} {self.phases[num]}"

    def __init__(self, name: str):
        self.name, self.state, self.elapsed = name, "todo", 0.0
        self.phases: dict[str, str] = {}  # open phases: number -> name
        self.began: float | None = None
        self.ended: float | None = None


def parse(lines: list[str]) -> dict:
    """What a Vivado log says: steps (in order), the current phase, timing, message counts."""
    steps: dict[str, Step] = {}
    order: list[str] = []
    cur: Step | None = None
    info = {"errors": 0, "critical": 0, "warnings": 0, "timing": None, "session": None, "exited": False,
            "failed": None, "last_cmd": "", "launches_runs": False}
    for raw in lines:
        line = raw.rstrip()
        if line.startswith("ERROR:"):
            info["errors"] += 1
        elif line.startswith("CRITICAL WARNING:"):
            info["critical"] += 1
        elif line.startswith("WARNING:"):
            info["warnings"] += 1
        if line.startswith(("launch_runs ", "wait_on_run", "# launch_runs ", "# wait_on_run")):
            info["launches_runs"] = True
        m = CMD.match(line)
        if m:
            info["last_cmd"] = m.group(1)
            if m.group(1) in WEIGHTS:
                name = m.group(1)
                if name == "power_opt_design" and "place_design" in steps:
                    name = "post_place_power_opt_design"
                if name == "phys_opt_design" and "route_design" in steps:
                    name = "post_route_phys_opt_design"
                if name in steps and steps[name].state != "todo":  # a second flow in the same log
                    steps.clear(), order.clear()
                    info.update(errors=0, critical=0, warnings=0, timing=None, failed=None)
                cur = steps.setdefault(name, Step(name))
                if name not in order:
                    order.append(name)
                cur.state, cur.elapsed, cur.phases = "running", 0.0, {}
            continue
        if cur is None:
            m = SESSION.search(line)
            if m and info["session"] is None:
                info["session"] = m.group(1).strip()
            continue
        m = DONE.match(line)
        if m and m.group(1) in (cur.name, cur.name.replace("post_place_", "").replace("post_route_", "")):
            cur.state, cur.phases = "done", {}
            continue
        m = FAILED.search(line)
        if m and (m.group(1) or m.group(2)) in (cur.name, cur.name.replace("post_place_", "").replace("post_route_", "")):
            cur.state = info["failed"] = "failed"
            continue
        m = ELAPSED.search(line)
        if m:
            cur.elapsed = max(cur.elapsed, int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)))
        m = PHASE.match(line)
        if m and cur.state == "running":
            num = m.group(1)
            if m.group(3):  # "| Checksum": this phase and the ones inside it are over
                cur.phases = {k: v for k, v in cur.phases.items() if k != num and not k.startswith(num + ".")}
            else:
                cur.phases[num] = m.group(2)
            continue
        m = SYNTH_STAGE.match(line)
        if m and cur.state == "running" and cur.name == "synth_design":
            stage = m.group(2).strip().lower()
            if m.group(1) == "Start":
                cur.phases[f"~{max([int(k[1:]) for k in cur.phases] + [0]) + 1}"] = m.group(2).strip()
            else:
                cur.phases = {k: v for k, v in cur.phases.items() if v.lower() != stage}
            continue
        m = TIMING.search(line)
        if m:
            info["timing"] = m.groups()
        if "Exiting Vivado" in line:
            info["exited"] = True
    if info["exited"] and cur and cur.state == "running":
        cur.state = "failed" if info["errors"] else "done"
    info["steps"] = [steps[n] for n in order]
    return info


# ---------------------------------------------------------------- one run

class Run:
    def __init__(self, where: str, root: Path, path: Path, is_run: bool):
        """root: the folder paths are shown relative to."""
        self.where, self.root, self.path, self.is_run = where, root, path, is_run
        self.log = path / "runme.log" if is_run else path
        self.rel = str(path.relative_to(root)) if path != root else path.name
        self.ended: float | None = None
        self.name = path.name if is_run else path.stem
        self.updated = max(filter(None, [mtime(self.log), mtime(path / ".vivado.begin.rst") if is_run else None,
                                         mtime(path / ".vivado.end.rst") if is_run else None]), default=0.0)
        self.state, self.note = "unknown", ""
        self.steps: list[Step] = []
        self.info: dict = {}
        self.started: float | None = None

    @property
    def key(self) -> str:
        """Runs of the same project share history, whichever copy of the repo they're in."""
        if self.is_run:
            return f"{self.path.parent.name.removesuffix('.runs')}/{self.name}"
        return f"{os.environ.get('AGENT_PROJECT') or self.root}:{self.rel}"

    def plan(self) -> list[str]:
        """The steps a project run will go through, from its run script."""
        if not self.is_run:
            return []
        for script in sorted(self.path.glob("*.tcl")):
            if not safe_file(script):
                continue
            try:
                text = script.read_text(errors="replace")
            except OSError:
                continue
            found = [STEP_OF_RUN.get(s, s) for s in re.findall(r"^\s*start_step (\w+)", text, re.M)]
            if found:
                return [s for s in found if s in WEIGHTS]
            if re.search(r"^\s*synth_design\b", text, re.M):
                return ["synth_design"]
        return []

    def marker(self, step: str, kind: str) -> float | None:
        if not self.is_run:
            return None
        run_step = next((k for k, v in STEP_OF_RUN.items() if v == step), step)
        return mtime(self.path / f".{run_step}.{kind}.rst")

    def load(self) -> None:
        self.info = info = parse(read_log(self.log))
        steps = {s.name: s for s in info["steps"]}
        order = self.plan()
        for name in order:
            steps.setdefault(name, Step(name))
        self.steps = [steps[n] for n in order] + [s for n, s in steps.items() if n not in order]
        for s in self.steps:  # project runs: the markers' times are exact
            b, e, err = self.marker(s.name, "begin"), self.marker(s.name, "end"), self.marker(s.name, "error")
            s.began, s.ended = b, e or err
            if err and s.state != "done":
                s.state = "failed"
            elif e and s.state in ("todo", "running"):
                s.state = "done"
            elif b and not s.ended and s.state == "todo":
                s.state = "running"
            if b and s.ended:
                s.elapsed = max(s.elapsed, s.ended - b)
        now = time.time()
        begin = self.path / ".vivado.begin.rst" if self.is_run else None
        self.started = mtime(begin) if begin else None
        if self.is_run and self.steps and self.started and self.steps[0].began is None:
            first, last = self.steps[0], self.steps[-1]  # synthesis runs have no step markers: use the run's
            first.began = self.started
            run_end = mtime(self.path / ".vivado.end.rst") or mtime(self.path / ".vivado.error.rst")
            if run_end and last.ended is None and last.state in ("done", "failed"):
                last.ended = run_end
            for s in (first, last):
                if s.began and s.ended:
                    s.elapsed = max(s.elapsed, s.ended - s.began)
        if self.is_run:
            end, error = mtime(self.path / ".vivado.end.rst"), mtime(self.path / ".vivado.error.rst")
            self.ended = end or error
            if error or any(s.state == "failed" for s in self.steps):
                self.state = "failed"
            elif end:
                self.state = "done"
            elif self.started:
                self.state = "running"
            elif list(self.path.glob(".*.queue.rst")):
                self.state = "queued"
            elif not self.steps or all(s.state == "todo" for s in self.steps):
                self.state = "not started"
            else:
                self.state = "stopped"
            if self.state == "running" and not process_alive(begin):
                self.state, self.note = "stopped", "Vivado isn't running any more"
        else:
            if info["failed"]:
                self.state = "failed"
            elif info["exited"]:
                self.state = "done"
            elif any(s.state == "running" for s in self.steps):
                self.state = "running"
            else:
                self.state = "open"  # a GUI or Tcl session that's between commands
        if self.state == "running" and self.steps and not any(s.state in ("running", "failed") for s in self.steps):
            nxt = next((s for s in self.steps if s.state == "todo"), None)
            if nxt:
                nxt.state = "running"
                nxt.began = nxt.began or self.started
        if self.state == "running" and now - self.updated > QUIET:
            self.note = f"no new output for {duration(now - self.updated)}"
        running = next((s for s in self.steps if s.state == "running"), None)
        if running and self.state in ("running", "open"):
            if running.began:
                running.elapsed = max(running.elapsed, now - running.began)
        elif running:
            running.state = "failed" if self.state == "failed" else "stopped"


def process_alive(begin: Path | None) -> bool:
    """Whether the Vivado named in .vivado.begin.rst still runs. Only knowable on the same machine."""
    if begin is None or not safe_file(begin):
        return True
    try:
        text = begin.read_text(errors="replace")[:4096]
    except OSError:
        return True
    host, pid = re.search(r'Host="([^"]*)"', text), re.search(r'Pid="(\d+)"', text)
    if not host or not pid or host.group(1) != socket.gethostname():
        return True  # another machine (the agent's container): can't tell, assume it is
    return Path(f"/proc/{pid.group(1)}").exists()


# ---------------------------------------------------------------- history and estimates

def history_file() -> Path | None:
    d = os.environ.get("AGENT_ADDON_DATA")
    return Path(d) / "history.json" if d else None


def load_history() -> dict:
    f = history_file()
    try:
        return json.loads(f.read_text()) if f else {}
    except (OSError, ValueError):
        return {}


def remember(history: dict, runs: list[Run]) -> None:
    """Saves each finished run's step times; estimates for the next run of it come from these."""
    for r in runs:
        if r.state != "done" or not r.steps:
            continue
        old = history.get(r.key, {})
        if old.get("finished") == r.updated:
            continue
        steps = dict(old.get("steps", {}))
        for s in r.steps:
            if s.state == "done" and s.elapsed > 0:
                prev = steps.get(s.name)
                steps[s.name] = round(s.elapsed if prev is None else 0.5 * prev + 0.5 * s.elapsed, 1)
        history[r.key] = {"steps": steps, "finished": r.updated}


def save_history(history: dict) -> None:
    f = history_file()
    if not f:
        return
    text = json.dumps(history, indent=2, sort_keys=True) + "\n"
    try:
        if f.exists() and f.read_text() == text:
            return
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(text)
        os.replace(tmp, f)
    except OSError:
        pass


def estimate(r: Run, history: dict) -> tuple[float, float | None, bool]:
    """(fraction done, seconds left or None, whether it's from history)."""
    steps = [s for s in r.steps if s.name in WEIGHTS]
    if not steps:
        return 0.0, None, False
    known = history.get(r.key, {}).get("steps", {})
    use_history = all(s.name in known for s in steps)
    total = done = left = 0.0
    for s in steps:
        if use_history:
            expect = max(known[s.name], 1.0)
        else:
            expect = WEIGHTS[s.name]
        total += expect
        if s.state == "done":
            done += expect
        elif s.state == "running":
            if use_history:
                frac = min(s.elapsed / expect, 0.95)
            else:  # no history: creeps toward 90% of the step as minutes pass
                frac = 0.9 * (1 - math.exp(-s.elapsed / 300))
            done += expect * frac
            left += max(expect - s.elapsed, 0.05 * expect) if use_history else 0
        else:
            left += expect if use_history else 0
    return (done / total if total else 0.0), (left if use_history else None), use_history


# ---------------------------------------------------------------- showing it

STATE = {"running": ("● running", "warn"), "done": ("✓ done", "ok"), "failed": ("✗ failed", "bad"),
         "stopped": ("■ stopped", "bad"), "queued": ("… queued", "muted"), "open": ("○ session open", "muted"),
         "not started": ("· not started", "muted"), "unknown": ("? unknown", "muted")}
MARK = {"done": ("✓", "ok"), "running": ("▶", "warn"), "failed": ("✗", "bad"), "stopped": ("■", "bad"),
        "todo": ("·", "muted")}


def short(step: str) -> str:
    return {"synth_design": "synth", "link_design": "link", "write_bitstream": "bitstream",
            "write_device_image": "device image", "post_place_power_opt_design": "power_opt",
            "post_route_phys_opt_design": "phys_opt (post-route)"}.get(step, step.removesuffix("_design"))


def bar(frac: float, n: int) -> str:
    full = int(round(frac * n))
    return c("█" * full, "bar") + c("░" * (n - full), "muted")


def fit_middle(text: str, n: int) -> str:
    """Shortens a path in the middle, keeping its start and its end (the part that names it)."""
    if len(text) <= n:
        return text
    keep = max(4, n - 1)
    return text[:keep // 3] + "…" + text[-(keep - keep // 3):]


def facts(r: Run) -> str:
    i, out = r.info, []
    if i.get("timing"):
        wns, tns, whs = (clean(x) for x in i["timing"])
        bad_t = wns.startswith("-") or whs.startswith("-")
        out.append(c(f"WNS {wns} ns", "bad" if bad_t else "ok") + (c(f"  WHS {whs}", "muted") if whs != "N/A" else ""))
    out.append(c(f"{i.get('errors', 0)} error{'s' * (i.get('errors', 0) != 1)}", "bad" if i.get("errors") else "muted"))
    out.append(c(f"{i.get('critical', 0)} critical warning{'s' * (i.get('critical', 0) != 1)}",
                 "warn" if i.get("critical") else "muted"))
    out.append(c(f"{i.get('warnings', 0)} warning{'s' * (i.get('warnings', 0) != 1)}", "muted"))
    return "  ·  ".join(out)


def headline(left: str, right: str, w: int) -> str:
    return left + " " * max(1, w - visible(left) - visible(right)) + right


def show(r: Run, history: dict, w: int, indent: str = "", label: str | None = None,
         progress: bool = True) -> list[str]:
    """A run in full: state, progress, steps, current phase, timing and messages."""
    now = time.time()
    state, style = STATE[r.state]
    if label is None:
        where = c(r.where, "muted") + "  " if r.where else ""
        label = where + c(fit_middle(clean(r.rel), w - 16 - len(r.where)), "path")
    out = [indent + headline(label, c(state, style), w - len(indent))]
    pad = indent + "  "
    frac, eta, from_history = estimate(r, history)
    total = sum(s.elapsed for s in r.steps if s.state != "todo")
    if not progress:
        pass
    elif r.state in ("running", "open") and any(s.state == "running" for s in r.steps):
        pct = f"{'' if from_history else '~'}{int(frac * 100)}%"
        tail = f"  elapsed {duration(total)}" + (f"  ETA ~{duration(eta)}" if eta is not None
                                                 else "  (ETA after this run finishes once)")
        out.append(pad + bar(frac, max(10, min(40, w - 44))) + "  " + c(pct, "bold") + c(tail, "muted"))
    elif r.state in ("done", "failed", "stopped"):
        out.append(pad + c(f"{ago(now - r.updated)}, took {duration(total)}" if total else ago(now - r.updated),
                           "muted"))
    if r.steps:
        out.append(pad + "  ".join(c(MARK[s.state][0], MARK[s.state][1]) + " " + short(s.name) for s in r.steps))
    cur = next((s for s in r.steps if s.state == "running"), None)
    if cur and r.state in ("running", "open"):
        detail = short(cur.name) + (f" · {clean(cur.phase)}" if cur.phase else "") + f"  ({duration(cur.elapsed)})"
        out.append(pad + fit(detail, w - len(pad)))
    out.append(pad + facts(r))
    known = history.get(r.key, {}).get("steps", {})
    if cur and r.state == "running" and cur.name in known and cur.elapsed > 1.25 * known[cur.name] + 30:
        out.append(pad + c(f"{short(cur.name)} is taking longer than last time ({duration(known[cur.name])})", "warn"))
    if r.note:
        out.append(pad + c(r.note, "warn"))
    return out


# ---------------------------------------------------------------- a project's runs, together

class Group:
    """The runs of one Vivado project (one <project>.runs folder), or one loose log."""

    def __init__(self, runs: list[Run]):
        self.runs = runs
        self.waiting: list[str] = []  # runs that came next last time, not started yet
        first = runs[0]
        self.where, self.root = first.where, first.root
        self.rel = str(Path(first.rel).parent) if first.is_run else first.rel

    @property
    def key(self) -> str:
        first = self.runs[0]
        return first.path.parent.name.removesuffix(".runs") if first.is_run else first.key

    def count(self, *states: str) -> list[Run]:
        return [r for r in self.runs if r.state in states]

    @property
    def active(self) -> bool:
        return bool(self.count("running", "queued") or self.waiting)

    def past_builds(self, history: dict) -> list[dict]:
        """Earlier full builds of this project that had at least the runs this one has."""
        names = {r.name for r in self.runs}
        return [p for p in history.get("flows", {}).get(self.key, []) if names <= set(p.get("runs", []))]

    def expect(self, history: dict) -> None:
        """Between runs (synthesis done, implementation not launched yet) a build looks finished."""
        _, end = self.span()
        if self.count("running", "queued") or not end or time.time() - end > SETTLE:
            return
        past = self.past_builds(history)
        if past and all(r.state == "done" for r in self.runs):
            self.waiting = sorted(set(past[-1]["runs"]) - {r.name for r in self.runs})

    @property
    def updated(self) -> float:
        return max(r.updated for r in self.runs)

    def main(self) -> Run:
        """The run to show in full: the biggest one running, else one that failed, else the biggest."""
        def size(r: Run):
            return (len(r.steps), r.updated)
        for states in (("running",), ("failed", "stopped")):
            found = self.count(*states)
            if found:
                return max(found, key=size)
        return max(self.runs, key=size)

    def span(self) -> tuple[float | None, float | None]:
        starts = [r.started for r in self.runs if r.started]
        ends = [r.ended for r in self.runs if r.ended]
        return (min(starts) if starts else None), (max(ends) if ends else None)


def remember_groups(history: dict, groups: list[Group]) -> None:
    """Saves how long each finished build took, start to end, with which runs (they run in parallel)."""
    flows = history.setdefault("flows", {})
    for g in groups:
        if len(g.runs) < 2 or g.active or not all(r.state == "done" for r in g.runs):
            continue
        start, end = g.span()
        if not start or not end or end <= start or time.time() - end < SETTLE:
            continue
        past = flows.setdefault(g.key, [])
        if any(p.get("finished") == end for p in past):
            continue
        past.append({"runs": sorted(r.name for r in g.runs), "wall": round(end - start, 1), "finished": end})
        del past[:-5]


def group_estimate(g: Group, history: dict) -> tuple[float, float | None, float | None]:
    """(fraction done, seconds left or None, how long the last full build took or None)."""
    now = time.time()
    start, _ = g.span()
    past = g.past_builds(history)
    if start and past:
        wall = sum(p["wall"] for p in past[-3:]) / len(past[-3:])
        took = now - start
        return min(took / wall, 0.99), max(wall - took, 0.0), wall
    # No history: each run's share, implementation runs counting triple.
    total = done = 0.0
    for r in g.runs:
        weight = 3.0 if len(r.steps) > 1 else 1.0
        total += weight
        if r.state == "done":
            done += weight
        elif r.state == "running":
            done += weight * estimate(r, history)[0]
    return (done / total if total else 0.0), None, None


def run_line(r: Run, w: int) -> str:
    mark = c(*MARK.get(r.state, ("·", "muted")))
    cur = next((s for s in r.steps if s.state == "running"), None)
    if r.state == "running" and cur:
        what = short(cur.name) + (f" · {clean(cur.phase)}" if cur.phase else "")
        right = duration(cur.elapsed)
    elif r.state in ("failed", "stopped"):
        bad = next((s for s in r.steps if s.state in ("failed", "stopped")), None)
        what = f"{r.state} in {short(bad.name)}" if bad else r.state
        right = ago(time.time() - r.updated)
    else:
        what, right = r.state, ""
    col = max(16, w // 3)
    name = fit(clean(r.name), col)
    left = f"    {mark} {name.ljust(col)}  " + c(fit(what, max(8, w - col - 18)), "muted")
    return headline(left, c(right, "muted"), w)


def show_group(g: Group, history: dict, w: int) -> list[str]:
    if len(g.runs) == 1:
        return show(g.runs[0], history, w)
    now = time.time()
    where = c(g.where, "muted") + "  " if g.where else ""
    counts = [(len(g.count(st)), st, style) for st, style in (
        ("running", "warn"), ("failed", "bad"), ("stopped", "bad"), ("queued", "muted"), ("done", "ok"))]
    summary = "  ".join(c(f"{n} {label}", style) for n, label, style in counts if n)
    if g.waiting:
        summary = c(f"next: {', '.join(g.waiting)}", "warn") + "  " + summary
    out = [headline(where + c(fit_middle(clean(g.rel), max(20, w - visible(summary) - len(g.where) - 4)), "path"),
                    summary, w)]
    start, end = g.span()
    if g.active:
        frac, eta, wall = group_estimate(g, history)
        pct = f"{'' if wall else '~'}{int(frac * 100)}%"
        tail = f"  elapsed {duration(now - start)}" if start else ""
        if wall:
            tail += f"  ETA ~{duration(eta)}" if eta else f"  longer than last time ({duration(wall)})"
        else:
            tail += "  (ETA after one full build)"
        out.append("  " + bar(frac, max(10, min(40, w - 44))) + "  " + c(pct, "bold") + c(tail, "muted"))
    elif start and end:
        out.append("  " + c(f"{ago(now - end)}, took {duration(end - start)} start to end", "muted"))
    main = g.main()
    out += show(main, history, w, indent="  ", label=c(clean(main.name), "bold"), progress=not g.active)
    for st in ("running", "failed", "stopped"):
        out += [run_line(r, w) for r in sorted(g.count(st), key=lambda r: r.name) if r is not main]
    for st, mark in (("queued", MARK["todo"]), ("not started", MARK["todo"]), ("done", MARK["done"])):
        runs = sorted((r for r in g.count(st) if r is not main), key=lambda r: -r.updated)
        if runs:
            names = fit(", ".join(clean(r.name) for r in runs), max(10, w - 18))
            out.append(f"    {c(*mark)} {len(runs)} {st}: " + c(names, "muted"))
    return out


# ---------------------------------------------------------------- commands

def roots(a) -> list[tuple[str, Path, Path]]:
    """(label, folder to search, folder that paths are shown relative to)."""
    if a.dir:
        d = Path(a.dir).expanduser().resolve()
        return [("", d, d)]
    desktop, agent = os.environ.get("AGENT_PROJECT_DESKTOP"), os.environ.get("AGENT_PROJECT_AGENT")
    if desktop or agent:
        found = [(w, Path(p), Path(p)) for w, p in (("desktop", desktop), ("agent", agent)) if p and Path(p).is_dir()]
        # The agent also builds in scratch copies next to its clones (e.g. ~/Agent/work/area-builds).
        for p in filter(None, os.environ.get("AGENT_SCRATCH", "").split(os.pathsep)):
            if Path(p).is_dir() and not Path(p).is_symlink():
                found.append(("agent", Path(p), Path(p).parent))
        return found
    return [("", Path.cwd(), Path.cwd())]


def collect(a) -> list[Group]:
    found = []
    for where, root, base in roots(a):
        runs, logs = find(root)
        found += [Run(where, base, p, True) for p in runs] + [Run(where, base, p, False) for p in logs]
    if a.run:
        found = [r for r in found if a.run in r.rel]
    for r in found:
        r.load()
    now = time.time()
    loose, seen = [], set()
    for r in sorted((r for r in found if not r.is_run), key=lambda r: -r.updated):
        # Sessions that launch project runs echo their logs (the runs are shown instead); tool sessions
        # that build nothing only matter while they run; copies of a log (archives, .console.log) count once.
        if r.info.get("launches_runs"):
            continue
        if not r.steps:  # a tool's own session (create a project, package IP): builds nothing
            continue
        sig = (r.where, r.info.get("session"), tuple(s.name for s in r.steps))
        if sig in seen:
            continue
        seen.add(sig)
        loose.append(r)
    by_folder: dict[Path, list[Run]] = {}
    copies: dict[tuple, Run] = {}
    for r in sorted((r for r in found if r.is_run), key=lambda r: (not r.path.parent.name.endswith(".runs"), r.rel)):
        sig = (r.where, r.name, r.info.get("session"))
        if r.info.get("session") and sig in copies:
            continue  # a copy of a run (e.g. archived by a build tool): the one in <project>.runs counts
        copies[sig] = r
        by_folder.setdefault(r.path.parent, []).append(r)
    groups = [Group(sorted(v, key=lambda r: r.name)) for v in by_folder.values()] + [Group([r]) for r in loose]
    if not a.all:
        groups = [g for g in groups if g.active or now - g.updated < RECENT]
    groups.sort(key=lambda g: (not g.active, -g.updated))
    return groups


def title() -> str:
    proj = os.environ.get("AGENT_PROJECT")
    return c("Vivado", "head") + (c(f" · {proj}", "head") if proj else "")


def cmd_status(a) -> int:
    w = width()
    groups = collect(a)
    history = load_history()
    for g in groups:
        g.expect(history)
    groups.sort(key=lambda g: (not g.active, -g.updated))
    remember(history, [r for g in groups for r in g.runs])
    remember_groups(history, groups)
    save_history(history)
    print(title())
    if not groups:
        where = ", ".join(f"{n or 'here'}: {p}" for n, p, _ in roots(a))
        print(c(f"No Vivado runs{' from the last day' if not a.all else ''} in {where}.", "muted"))
        if not a.all:
            print(c("Older ones: add --all", "muted"))
        return 0
    for g in groups:
        print()
        print("\n".join(show_group(g, history, w)))
    return 0


def cmd_log(a) -> int:
    groups = collect(a)
    if not groups:
        print(c("No Vivado runs found.", "muted"))
        return 1
    r = groups[0].main()
    try:
        n = max(1, min(2000, int(a.lines or 30)))
    except ValueError:
        n = 30
    print(title() + "  " + c(clean(r.rel), "path") + "  " + c(STATE[r.state][0], STATE[r.state][1]))
    for line in read_log(r.log)[-n:]:
        text = clean(line)
        style = ("bad" if text.startswith("ERROR") else "warn" if text.startswith("CRITICAL WARNING") else "")
        print(c(text, style) if style else text)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="agent vivado")
    ap.add_argument("command", nargs="?", default="status", choices=["status", "log"])
    ap.add_argument("--run")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--dir")
    ap.add_argument("--lines")
    a = ap.parse_args(argv)
    return cmd_log(a) if a.command == "log" else cmd_status(a)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, BrokenPipeError):
        sys.exit(130)
