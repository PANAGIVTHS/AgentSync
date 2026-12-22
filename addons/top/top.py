#!/usr/bin/env python3
"""`agent top`: what the agent's container is doing to your PC (standard library only; no Claude).

Reads, never runs anything in the container or the agent's folders:
  - the container's cgroup (its processes, CPU time and memory), found through `docker inspect`;
  - /proc for each process (CPU time, memory, command line, working folder, parent);
  - /proc/stat and /proc/meminfo for the PC as a whole;
  - each clone's .git/HEAD and .git/logs/HEAD (branch, last commit or checkout) as plain files.
CPU use is measured over a short interval, like top. Command lines and commit messages are
printed without control characters.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

PROC = Path(os.environ.get("AGENT_TOP_PROC", "/proc"))
INTERVAL = 0.8
TICK = os.sysconf("SC_CLK_TCK")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
SESSION = re.compile(r"/sessions/(?:cse_|session_)?([A-Za-z0-9]{4,})")

COLOR = os.environ.get("AGENT_ADDON_COLOR") == "1" or (sys.stdout.isatty() and "NO_COLOR" not in os.environ)
STYLES = {"head": "1;38;2;217;119;87", "ok": "1;38;2;78;186;101", "warn": "1;38;2;255;193;7",
          "bad": "1;38;2;255;107;128", "muted": "38;2;153;153;153", "bar": "38;2;217;119;87",
          "path": "38;2;177;185;249", "bold": "1"}


def c(text: str, style: str) -> str:
    return f"\x1b[{STYLES[style]}m{text}\x1b[0m" if COLOR and text else text


def clean(text: str) -> str:
    return CONTROL.sub("", ANSI.sub("", text))


def visible(text: str) -> int:
    return len(ANSI.sub("", text))


def fit(text: str, n: int) -> str:
    return text if len(text) <= n else text[:max(1, n - 1)] + "…"


def width() -> int:
    try:
        return max(50, min(130, int(os.environ.get("AGENT_ADDON_COLUMNS", "")) - 2))
    except ValueError:
        return 90


def gb(n: float) -> str:
    return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"


def ago(sec: float) -> str:
    for unit, n in (("d", 86400), ("h", 3600), ("min", 60)):
        if sec >= n:
            return f"{int(sec // n)} {unit} ago"
    return "just now"


def duration(sec: float) -> str:
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def row(left: str, right: str, w: int) -> str:
    """left, shortened if needed, then right aligned to the edge. left's plain text is cut, so keep styling in right."""
    room = w - visible(right) - 1
    if visible(left) > room:
        left = fit(ANSI.sub("", left), room)
    return left + " " * max(1, w - visible(left) - visible(right)) + right


def bar(frac: float, n: int = 12) -> str:
    frac = min(max(frac, 0.0), 1.0)
    full = int(round(frac * n))
    style = "bad" if frac >= 0.9 else "warn" if frac >= 0.75 else "bar"
    return c("█" * full, style) + c("░" * (n - full), "muted")


def read(p: Path, limit: int = 65536) -> str:
    try:
        with p.open("rb") as fh:
            return fh.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


# ---------------------------------------------------------------- the PC

def pc_cpu() -> tuple[int, int]:
    """(busy, total) jiffies since boot, all cores."""
    parts = read(PROC / "stat").split("\n", 1)[0].split()[1:]
    vals = [int(x) for x in parts[:8]] if parts else [0]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    return sum(vals) - idle, sum(vals)


def pc_memory() -> tuple[int, int]:
    """(used, total) bytes; used = total - available."""
    info = {}
    for line in read(PROC / "meminfo").splitlines():
        k, _, v = line.partition(":")
        if v.strip().split()[:1]:
            info[k] = int(v.split()[0]) * 1024
    total = info.get("MemTotal", 0)
    return total - info.get("MemAvailable", total), total


def cores() -> int:
    return os.cpu_count() or 1


# ---------------------------------------------------------------- the container

def container_cgroup() -> Path | None:
    """The agent container's cgroup folder, through docker inspect (or AGENT_TOP_CGROUP for tests)."""
    if os.environ.get("AGENT_TOP_CGROUP"):
        return Path(os.environ["AGENT_TOP_CGROUP"])
    name = os.environ.get("AGENT_CONTAINER", "agent")
    try:
        p = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}} {{.State.Pid}}", name],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    running, _, pid = p.stdout.strip().partition(" ")
    if p.returncode or running != "true" or not pid.isdigit():
        return None
    for line in read(PROC / pid / "cgroup").splitlines():
        if line.startswith("0::"):
            path = Path("/sys/fs/cgroup") / line[3:].lstrip("/")
            if (path / "cgroup.procs").is_file():
                return path
    return None


def cgroup_cpu(cg: Path) -> int:
    m = re.search(r"usage_usec (\d+)", read(cg / "cpu.stat"))
    return int(m.group(1)) if m else 0


def cgroup_memory(cg: Path) -> int:
    """Memory the container really uses: like `docker stats`, without reclaimable file cache."""
    try:
        current = int(read(cg / "memory.current").strip() or 0)
    except ValueError:
        return 0
    m = re.search(r"^inactive_file (\d+)", read(cg / "memory.stat"), re.M)
    return max(0, current - (int(m.group(1)) if m else 0))


def cgroup_limit(cg: Path) -> tuple[float | None, int | None]:
    """(CPU limit in cores, memory limit in bytes), None where unlimited."""
    q = read(cg / "cpu.max").split()
    cpus = int(q[0]) / int(q[1]) if len(q) == 2 and q[0] != "max" else None
    m = read(cg / "memory.max").strip()
    return cpus, (int(m) if m.isdigit() else None)


def cgroup_pids(cg: Path) -> list[int]:
    pids = []
    for sub, _, files in os.walk(cg):
        if "cgroup.procs" in files:
            pids += [int(x) for x in read(Path(sub) / "cgroup.procs").split() if x.isdigit()]
    return pids


# ---------------------------------------------------------------- processes

class Proc:
    def __init__(self, pid: int):
        self.pid = pid
        stat = read(PROC / str(pid) / "stat")
        rest = stat[stat.rfind(")") + 2:].split() if ")" in stat else []
        self.ok = len(rest) > 20
        self.ppid = int(rest[1]) if self.ok else 0
        self.ticks = int(rest[11]) + int(rest[12]) if self.ok else 0
        self.start = int(rest[19]) / TICK if self.ok else 0.0
        m = re.search(r"^VmRSS:\s+(\d+)", read(PROC / str(pid) / "status"), re.M)
        self.rss = int(m.group(1)) * 1024 if m else 0
        self.argv = [clean(a) for a in read(PROC / str(pid) / "cmdline", 8192).split("\0") if a]
        try:
            self.cwd = os.readlink(PROC / str(pid) / "cwd")
        except OSError:
            self.cwd = ""
        self.cpu = 0.0  # percent of one core, set after the second sample
        self.chat: Proc | None = None

    @property
    def exe(self) -> str:
        return os.path.basename(self.argv[0]) if self.argv else "?"

    def is_chat(self) -> bool:
        return self.exe in ("claude", "claude.exe") and "--sdk-url" in self.argv

    def is_server(self) -> bool:
        return self.exe in ("claude", "claude.exe") and "remote-control" in self.argv

    def flag(self, name: str) -> str:
        return self.argv[self.argv.index(name) + 1] if name in self.argv[:-1] else ""


def sample(pids: list[int]) -> dict[int, Proc]:
    return {p.pid: p for p in (Proc(pid) for pid in pids) if p.ok}


def uptime() -> float:
    try:
        return float(read(PROC / "uptime").split()[0])
    except (IndexError, ValueError):
        return 0.0


def folder(cwd: str) -> str:
    """/work/GPGPU/sub -> GPGPU; /work/area-builds/loadmux/x -> area-builds/loadmux."""
    if not cwd.startswith("/work/"):
        return ""
    parts = cwd[6:].split("/")
    work = Path(os.environ.get("AGENT_TOP_WORK") or Path(os.environ.get("AGENT_HOME", "~/Agent")).expanduser() / "work")
    if len(parts) > 1 and not (work / parts[0] / ".git").exists():
        return "/".join(parts[:2])  # a scratch folder: its subfolder says which copy
    return parts[0]


def describe(p: Proc) -> str:
    """A short human name for what a process is."""
    a = p.argv
    exe = p.exe
    if "unwrapped" in (a[0] if a else "") and exe in ("vivado", "vrs", "xelab", "xsim", "xvlog", "hw_server"):
        run = os.path.basename(p.cwd) if ".runs/" in p.cwd else ""
        script = os.path.basename(p.flag("-source"))
        return f"Vivado {exe}" + (f" · run {run}" if run else f" · {script}" if script else "")
    if p.is_chat():
        return "Claude chat"
    if p.is_server():
        return f"Remote Control · {p.flag('--name')}"
    if exe.startswith("python") and len(a) > 1:
        rest = a[1:]
        if rest[0] == "-m" and len(rest) > 1:
            return f"python -m {rest[1]}"
        return f"python {os.path.basename(rest[0])}"
    if exe in ("node", "bash", "sh") and len(a) > 1 and not a[1].startswith("-"):
        return f"{exe} {os.path.basename(a[1])}"
    return " ".join([exe] + [os.path.basename(x) if "/" in x else x for x in a[1:3]])


def chat_of(p: Proc, procs: dict[int, Proc]) -> Proc | None:
    seen = 0
    while p and seen < 64:
        if p.is_chat():
            return p
        p = procs.get(p.ppid)
        seen += 1
    return None


def vivado_builds(procs: dict[int, Proc]) -> list[Proc]:
    """Vivado sessions that aren't a run launched by another one: each is a separate build."""
    tops = []
    for p in procs.values():
        if p.exe != "vivado" or "unwrapped" not in (p.argv[0] if p.argv else "") or ".runs/" in p.cwd:
            continue
        q, nested = procs.get(p.ppid), False
        while q:
            if q.exe == "vivado" and "unwrapped" in (q.argv[0] if q.argv else ""):
                nested = True
                break
            q = procs.get(q.ppid)
        if not nested:
            tops.append(p)
    return tops


# ---------------------------------------------------------------- clones

def clones() -> list[tuple[str, str, float, str]]:
    """(folder, branch, when, what) from each clone's .git, newest first. Plain file reads."""
    work = Path(os.environ.get("AGENT_TOP_WORK") or Path(os.environ.get("AGENT_HOME", "~/Agent")).expanduser() / "work")
    out = []
    try:
        entries = sorted(work.iterdir())
    except OSError:
        return []
    for d in entries:
        git = d / ".git"
        if d.is_symlink() or not git.is_dir() or git.is_symlink():
            continue
        head = read(git / "HEAD", 512).strip()
        if not head:
            continue
        branch = head[len("ref: refs/heads/"):] if head.startswith("ref: refs/heads/") else head[:10] + " (detached)"
        log = git / "logs" / "HEAD"
        when, what = 0.0, ""
        try:
            size = log.stat().st_size
            with log.open("rb") as fh:
                fh.seek(max(0, size - 4096))
                last = fh.read().decode("utf-8", "replace").rstrip("\n").rsplit("\n", 1)[-1]
            m = re.match(r"\S+ \S+ .*?> (\d+) [+-]\d{4}\t(.*)$", last)
            if m:
                when, what = float(m.group(1)), clean(m.group(2))
        except OSError:
            pass
        out.append((d.name, clean(branch), when, what))
    out.sort(key=lambda x: -x[2])
    return out


# ---------------------------------------------------------------- the screen

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="agent top")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--mem", action="store_true")
    a = ap.parse_args(argv)
    w = width()

    cg = container_cgroup()
    busy0, total0 = pc_cpu()
    t0 = time.monotonic()
    if cg:
        cg_cpu0 = cgroup_cpu(cg)
        before = sample(cgroup_pids(cg))
    time.sleep(INTERVAL)
    busy1, total1 = pc_cpu()
    dt = time.monotonic() - t0
    pc_frac = (busy1 - busy0) / max(1, total1 - total0)
    used, total = pc_memory()
    n = cores()

    out = [c("agent top", "head") + c(f"  ·  {time.strftime('%H:%M:%S')}", "muted")]
    out.append(f"{'Your PC':<10}CPU {bar(pc_frac)} {pc_frac * 100:3.0f}%   "
               f"RAM {bar(used / max(1, total))} {gb(used)} of {gb(total)}" + c(f"   {n} cores", "muted"))
    if not cg:
        out.append(f"{'Agent':<10}" + c("container not running (or Docker unreachable): agent up", "muted"))
        print("\n".join(out))
        return 0

    cg_frac = (cgroup_cpu(cg) - cg_cpu0) / 1e6 / dt / n
    cg_mem = cgroup_memory(cg)
    cpu_limit, mem_limit = cgroup_limit(cg)
    after = sample(cgroup_pids(cg))
    for pid, p in after.items():
        if pid in before:
            p.cpu = (p.ticks - before[pid].ticks) / TICK / dt * 100
    procs = after
    for p in procs.values():
        p.chat = chat_of(p, procs)
    out.append(f"{'Agent':<10}CPU {bar(cg_frac)} {cg_frac * 100:3.0f}%   RAM {bar(cg_mem / max(1, total))} {gb(cg_mem)}"
               + c(f"   {len(procs)} processes", "muted")
               + (c(f"   limits: {cpu_limit:g} cores" if cpu_limit else "", "muted"))
               + (c(f", {gb(mem_limit)}" if mem_limit else "", "muted")))

    warnings = []
    builds = vivado_builds(procs)
    if len(builds) > 1:
        where = ", ".join(sorted({folder(b.cwd) or "?" for b in builds}))
        warnings.append(("bad", f"{len(builds)} Vivado builds at once ({where}): they compete for CPU and RAM; "
                                "one at a time is faster overall"))
    if total and used / total > 0.9:
        warnings.append(("bad", f"your PC is almost out of memory ({gb(total - used)} free)"))
    elif total and used / total > 0.8:
        warnings.append(("warn", f"your PC's memory is {used / total * 100:.0f}% used"))
    if pc_frac > 0.95:
        warnings.append(("warn", "your PC's CPU is fully used"))

    # Chats: what each is running (its process and everything below it).
    now_up = uptime()
    chats = [p for p in procs.values() if p.is_chat()]
    focus = os.environ.get("AGENT_PROJECT", "")
    rows = []
    for ch in chats:
        mine = [p for p in procs.values() if p.chat is ch]
        cpu = sum(p.cpu for p in mine)
        rss = sum(p.rss for p in mine)
        work = [p for p in mine if p is not ch and p.exe not in ("bash", "sh", "sleep")]
        busiest = max(work, key=lambda p: (p.cpu, p.rss), default=None)
        parent = procs.get(ch.ppid)
        repo = parent.flag("--name") if parent and parent.is_server() else folder(ch.cwd) or "?"
        doing = describe(busiest) if busiest else ("thinking or answering" if ch.cpu > 2 else "idle")
        where = folder(busiest.cwd) if busiest and folder(busiest.cwd) not in ("", repo) else ""
        rows.append((repo, doing + (f"  in {where}" if where else ""), cpu, rss, now_up - ch.start,
                     bool(work) or ch.cpu > 2, "open"))
    # Processes under no chat that aren't the container's own (Remote Control servers, supervisor,
    # tmux): left behind by a chat (`cmd &`), or a build that outlived it.
    def own(p: Proc) -> bool:
        line = " ".join(p.argv)
        return (p.pid == min(procs) or p.exe in ("docker-init", "tini", "tmux", "-bash", "sleep")
                or "agent-supervisor" in line or "remote-control" in line)
    infra = {pid for pid, p in procs.items() if own(p)}
    loose = [p for pid, p in procs.items() if p.chat is None and pid not in infra]
    if loose:
        busiest = max(loose, key=lambda p: (p.cpu, p.rss))
        cpu, rss = sum(p.cpu for p in loose), sum(p.rss for p in loose)
        where = folder(busiest.cwd)
        rows.append(("(no chat)", f"{len(loose)} left running · {describe(busiest)}" + (f"  in {where}" if where else ""),
                     cpu, rss, now_up - min(p.start for p in loose), True, "for"))
        if cpu > 50 or rss > 2 * 1024 ** 3:
            warnings.append(("warn", f"{len(loose)} process(es) running without a chat ({describe(busiest)}): "
                                     "left behind? `agent shell` and kill them if so"))
    rows.sort(key=lambda r: (r[0] == "(no chat)", r[0] != focus, not r[5], -r[2]))
    out.append("")
    out.append(c(f"Chats ({len(rows)})", "head") + c("  · CPU is % of one core", "muted"))
    if not rows:
        out.append(c("  none open", "muted"))
    for repo, doing, cpu, rss, age, active, since in rows:
        mark = c("●", "warn") if active else c("○", "muted")
        right = f"{cpu:5.0f}%  {gb(rss):>8}  " + c(f"{since:>4} {duration(age):>7}", "muted")
        room = w - visible(right) - 30
        out.append(row(f"  {mark} {fit(repo, 22):<22}  " + (fit(doing, room) if active else c(fit(doing, room), "muted")),
                       right, w))

    # The busiest processes.
    key = (lambda p: p.rss) if a.mem else (lambda p: (p.cpu, p.rss))
    shown = sorted(procs.values(), key=key, reverse=True)
    if not a.all:
        shown = [p for p in shown if p.cpu >= 1 or p.rss >= 500 * 1024 ** 2][:10]
    out.append("")
    out.append(c("Busiest processes" if not a.all else "Processes", "head")
               + c("  · by memory" if a.mem else "", "muted"))
    if not shown:
        out.append(c("  nothing busy", "muted"))
    for p in shown:
        where = c(fit(folder(p.cwd), 26), "path")
        out.append(row(f"  {p.cpu:5.0f}%  {gb(p.rss):>8}  " + fit(describe(p), max(20, w - 50)), where, w))

    # Clones: branch and last commit or checkout.
    repos = clones()
    recent = [r for r in repos if r[2] and time.time() - r[2] < 86400] or repos[:3]
    if recent:
        out.append("")
        out.append(c("Agent's clones", "head") + c("  · last commit or checkout", "muted"))
        for name, branch, when, what in recent:
            right = c(f"{ago(time.time() - when) if when else '':>9}", "muted")
            left = f"  {fit(name, 22):<22}  " + c(fit(branch, 28).ljust(28), "path")
            room = w - visible(left) - visible(right) - 3
            out.append(row(left + "  " + fit(what, max(10, room)), right, w))
        if len(repos) > len(recent):
            out.append(c(f"  … {len(repos) - len(recent)} more, quiet for a day", "muted"))

    if warnings:
        out.append("")
        out += [c("! " + text, style) for style, text in warnings]
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, BrokenPipeError):
        sys.exit(130)
