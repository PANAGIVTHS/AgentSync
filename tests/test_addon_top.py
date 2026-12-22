import os
import time
import unittest

from helpers import CLI, ROOT, Sandbox

TOP = ROOT / "addons" / "top" / "top.py"
VIVADO = "/data/AMD/2025.2/Vivado/bin/unwrapped/lnx64.o/vivado"


class TopTest(unittest.TestCase):
    """agent top against a fake /proc and cgroup: chats, what they run, builds, leftovers, clones."""

    def setUp(self):
        self.s = Sandbox()
        self.proc = self.s.root / "proc"
        self.cg = self.s.root / "cgroup"
        self.work = self.s.root / "work"
        for d in (self.proc, self.cg, self.work):
            d.mkdir()
        (self.proc / "stat").write_text("cpu  100 0 100 800 0 0 0 0 0 0\n")
        (self.proc / "meminfo").write_text("MemTotal: 32000000 kB\nMemAvailable: 2000000 kB\n")
        (self.proc / "uptime").write_text("10000.0 5000.0\n")
        (self.cg / "cpu.stat").write_text("usage_usec 1000\n")
        (self.cg / "memory.current").write_text(str(4 * 1024 ** 3))
        (self.cg / "memory.stat").write_text(f"anon 1\ninactive_file {1024 ** 3}\n")
        (self.cg / "cpu.max").write_text("max 100000\n")
        (self.cg / "memory.max").write_text("max\n")
        self.pids = []

    def tearDown(self):
        self.s.cleanup()

    def p(self, pid, ppid, argv, cwd="/work", rss_kb=1000):
        d = self.proc / str(pid)
        d.mkdir()
        rest = ["S", str(ppid)] + ["0"] * 9 + ["50", "50"] + ["0"] * 6 + ["100000"] + ["0"] * 5
        (d / "stat").write_text(f"{pid} ({os.path.basename(argv[0])[:15]}) " + " ".join(rest) + "\n")
        (d / "status").write_text(f"Name:\tx\nVmRSS:\t{rss_kb} kB\n")
        (d / "cmdline").write_text("\0".join(argv) + "\0")
        os.symlink(cwd, d / "cwd")
        self.pids.append(pid)

    def top(self, *args, **env):
        (self.cg / "cgroup.procs").write_text("\n".join(map(str, self.pids)) + "\n")
        return self.s.run("python3", TOP, *args, AGENT_TOP_PROC=str(self.proc), AGENT_TOP_CGROUP=str(self.cg),
                          AGENT_TOP_WORK=str(self.work), AGENT_ADDON_COLUMNS="120", AGENT_ADDON_COLOR="0",
                          **env).stdout

    def container(self):
        self.p(1, 0, ["/sbin/docker-init", "--", "/opt/agent/bin/agent-supervisor"], "/")
        self.p(7, 1, ["bash", "/opt/agent/bin/agent-supervisor"], "/")
        self.p(31, 7, ["bash", "-c", "claude remote-control --name 'GPGPU' --spawn=same-dir; sleep 30"], "/work/GPGPU")
        self.p(34, 31, ["claude", "remote-control", "--name", "GPGPU", "--spawn=same-dir"], "/work/GPGPU")
        self.p(41, 7, ["bash", "-c", "claude remote-control --name 'AgentSync'"], "/work/AgentSync")
        self.p(44, 41, ["claude", "remote-control", "--name", "AgentSync"], "/work/AgentSync")

    def chat(self, pid, server, cwd):
        self.p(pid, server, ["/usr/local/lib/node_modules/x/claude.exe", "--print", "--sdk-url",
                             "https://api.anthropic.com/v1/code/sessions/cse_abc123"], cwd, rss_kb=300000)

    def test_chats_builds_and_leftovers(self):
        self.container()
        self.chat(100, 34, "/work/GPGPU")
        self.chat(200, 44, "/work/AgentSync")
        # The GPGPU chat runs a build in a scratch copy: a Vivado session with two runs of its own.
        (self.work / "GPGPU" / ".git").mkdir(parents=True)
        self.p(101, 100, ["/bin/bash", "-c", "./gpgpu vivado system:implementation"], "/work/area-builds/loadmux")
        self.p(102, 101, [VIVADO, "-mode", "batch", "-source", "/x/implementation.tcl"],
               "/work/area-builds/loadmux/build", rss_kb=3_000_000)
        runs = "/work/area-builds/loadmux/build/sys.runs"
        self.p(103, 102, [VIVADO, "-log", "a.vds"], f"{runs}/design_1_a_synth_1", rss_kb=2_000_000)
        self.p(104, 102, [VIVADO, "-log", "b.vds"], f"{runs}/design_1_b_synth_1", rss_kb=2_000_000)
        out = self.top()
        self.assertIn("Your PC", out)
        self.assertIn("28.6 GB of 30.5 GB", out.split("\n")[1])
        self.assertIn("3.0 GB", out.split("\n")[2])  # the container without file cache
        self.assertIn("Chats (2)", out)
        self.assertRegex(out, r"● GPGPU\s+Vivado vivado · implementation.tcl  in area-builds/loadmux")
        self.assertRegex(out, r"○ AgentSync\s+idle")
        self.assertIn("Vivado vivado · run design_1_a_synth_1", out)
        self.assertNotIn("Vivado builds at once", out)  # runs of one build are fine
        self.assertNotIn("detached", out)  # a clone without HEAD isn't listed
        self.assertIn("almost out of memory", out)
        # A second build at the same time, started in the background and left behind by a chat.
        self.p(300, 1, [VIVADO, "-mode", "batch", "-source", "/y/synthesis.tcl"], "/work/area-builds/mul/build",
               rss_kb=3_000_000)
        out = self.top()
        self.assertIn("2 Vivado builds at once (area-builds/loadmux, area-builds/mul)", out)
        self.assertRegex(out, r"● \(no chat\)\s+1 left running · Vivado vivado · synthesis.tcl")
        self.assertIn("running without a chat", out)

    def test_clones_and_hostile_text(self):
        self.container()
        self.chat(100, 34, "/work/GPGPU")
        self.p(101, 100, ["python3", "evil\x1b]0;pwned\x07.py"], "/work/GPGPU")
        git = self.work / "GPGPU" / ".git"
        (git / "logs").mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/agent/mul\n")
        (git / "logs" / "HEAD").write_text(
            f"a b Claude Agent <agent@localhost> {int(time.time()) - 120} +0000\tcommit: MUL: two stages\x1b[2J\n")
        out = self.top("--all")
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertRegex(out, r"GPGPU\s+agent/mul\s+commit: MUL: two stages\s+2 min ago")

    def test_container_not_running(self):
        bin_ = self.s.root / "bin"
        bin_.mkdir()
        (bin_ / "docker").write_text("#!/bin/sh\necho 'false 0'\n")
        (bin_ / "docker").chmod(0o755)
        out = self.s.run("python3", TOP, AGENT_TOP_PROC=str(self.proc), PATH=f"{bin_}:{os.environ['PATH']}",
                         AGENT_ADDON_COLOR="0").stdout
        self.assertIn("container not running", out)

    def test_installs_as_agent_top(self):
        user = self.s.repo("r", {"a": "a\n"})
        self.s.run("python3", CLI, "share", "--yes", cwd=user)
        self.s.run("python3", CLI, "addon", "install", "top", "--yes", cwd=user)
        self.assertIn("--mem", self.s.run("python3", CLI, "top", "--help", cwd=user).stdout)


if __name__ == "__main__":
    unittest.main()
