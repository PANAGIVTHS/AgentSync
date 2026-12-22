import json
import os
import time
import unittest

from helpers import CLI, ROOT, Sandbox

STATUS = ROOT / "addons" / "vivado" / "status.py"

HEADER = """*** Running vivado
    with args -log top.vdi -applog -m64 -product Vivado -mode batch -source top.tcl -notrace

****** Vivado v2025.2 (64-bit)
  **** Start of session at: Mon Dec 21 19:34:21 2026
"""
RUN_TCL = "".join(f"start_step {s}\n" for s in ("init_design", "opt_design", "place_design", "route_design",
                                                 "write_bitstream"))


def impl_log(upto: str, extra: str = "") -> str:
    """An implementation log in Vivado's format, cut off inside step `upto` (or complete with 'all')."""
    parts = [HEADER]
    for cmd, secs in (("link_design", 4), ("opt_design", 6), ("place_design", 20), ("route_design", 30),
                      ("write_bitstream", 10)):
        parts.append(f"Command: {cmd}\nPhase 1 Setup\nPhase 1 Setup | Checksum: 1\n"
                     f"Time (s): cpu = 00:00:01 ; elapsed = 00:00:01 . Memory (MB): peak = 1\n")
        if cmd == upto:
            parts.append("Phase 2 Global Placement\nPhase 2.3 Global Place Phase2\n" + extra)
            return "".join(parts)
        if cmd == "route_design":
            parts.append("INFO: [Route 35-57] Estimated Timing Summary | WNS=-0.250 | TNS=-3.1 | WHS=0.050 | THS=0.000 |\n")
        parts.append(f"{cmd} completed successfully\n{cmd}: Time (s): cpu = 00:00:{secs:02d} ; "
                     f"elapsed = 00:00:{secs:02d} . Memory (MB): peak = 1\n")
    return "".join(parts) + "INFO: [Common 17-206] Exiting Vivado at Mon Dec 21 19:35:16 2026...\n"


class VivadoStatusTest(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.proj = self.s.root / "proj"
        self.data = self.s.root / "data"

    def tearDown(self):
        self.s.cleanup()

    def run_dir(self, name="impl_1", log="", done=(), running=None, end=False, error=None, ago=100):
        d = self.proj / "build" / "demo.runs" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "top.tcl").write_text(RUN_TCL)
        (d / "runme.log").write_text(log)
        begin = d / ".vivado.begin.rst"
        begin.write_text('<Process Command="vivado" Host="another-machine" Pid="1"/>')
        now = time.time()
        os.utime(begin, (now - ago, now - ago))
        t = now - ago
        for step in done:
            for kind, at in (("begin", t), ("end", t + 5)):
                (d / f".{step}.{kind}.rst").write_text("")
                os.utime(d / f".{step}.{kind}.rst", (at, at))
            t += 5
        if running:
            (d / f".{running}.begin.rst").write_text("")
            os.utime(d / f".{running}.begin.rst", (now - 40, now - 40))
        if error:
            (d / f".{error}.begin.rst").write_text("")
            (d / f".{error}.error.rst").write_text("")
        if end:
            (d / ".vivado.end.rst").write_text("")
        return d

    def status(self, *args, **env):
        return self.s.run("python3", STATUS, *args, "--dir", self.proj, AGENT_ADDON_DATA=str(self.data),
                          AGENT_ADDON_COLUMNS="100", AGENT_ADDON_COLOR="0", **env).stdout

    def test_running_run_shows_step_phase_and_estimate(self):
        self.run_dir(log=impl_log("place_design"), done=("init_design", "opt_design"), running="place_design")
        out = self.status()
        self.assertIn("build/demo.runs/impl_1", out)
        self.assertIn("● running", out)
        self.assertIn("✓ link  ✓ opt  ▶ place  · route  · bitstream", out)
        self.assertIn("place · Phase 2.3 Global Place Phase2", out)
        self.assertIn("(ETA after this run finishes once)", out)
        self.assertRegex(out, r"~\d+%")

    def test_finished_run_is_remembered_for_the_next_eta(self):
        self.run_dir(log=impl_log("all"), done=("init_design", "opt_design", "place_design", "route_design",
                                                "write_bitstream"), end=True)
        out = self.status()
        self.assertIn("✓ done", out)
        self.assertIn("WNS -0.250 ns", out)
        history = json.loads((self.data / "history.json").read_text())
        self.assertEqual(history["demo/impl_1"]["steps"]["place_design"], 20)
        # The next run of impl_1 gets a real percentage and an ETA.
        for f in self.proj.glob("build/demo.runs/impl_1/.*.rst"):
            f.unlink()
        self.run_dir(log=impl_log("route_design"), done=("init_design", "opt_design", "place_design"),
                     running="route_design")
        out = self.status()
        self.assertRegex(out, r" \d+%  elapsed [\d:]+  ETA ~0:\d\d")

    def test_failed_and_stopped_runs(self):
        log = impl_log("write_bitstream", "ERROR: [DRC UCIO-1] Unconstrained Logical Port\nwrite_bitstream failed\n"
                                          "ERROR: [Common 17-39] 'write_bitstream' failed due to earlier errors.\n")
        self.run_dir("impl_2", log=log, done=("init_design", "opt_design", "place_design", "route_design"),
                     error="write_bitstream")
        out = self.status()
        self.assertIn("✗ failed", out)
        self.assertIn("✗ bitstream", out)
        self.assertIn("2 errors", out)
        # Begun on this machine by a process that's gone: stopped, not running.
        d = self.run_dir("impl_3", log=impl_log("place_design"), done=("init_design",), running="place_design")
        import socket
        (d / ".vivado.begin.rst").write_text(f'<Process Host="{socket.gethostname()}" Pid="999999999"/>')
        out = self.status("--run", "impl_3")
        self.assertIn("■ stopped", out)
        self.assertIn("Vivado isn't running any more", out)

    def test_session_logs_and_launchers(self):
        self.proj.mkdir(parents=True)
        (self.proj / "vivado.log").write_text(HEADER.replace("*** Running vivado", "#") + "Command: synth_design -top top\n"
                                              "Start RTL Elaboration\n")
        (self.proj / "launcher.log").write_text(HEADER + "# launch_runs impl_1\n" + impl_log("all"))
        (self.proj / "other.log").write_text("not vivado\n")
        out = self.status()
        self.assertIn("vivado.log", out)
        self.assertIn("synth · RTL Elaboration", out)
        self.assertNotIn("launcher.log", out)
        self.assertNotIn("other.log", out)

    def test_log_text_is_cleaned_and_links_are_not_followed(self):
        outside = self.s.root / "outside"
        (outside / "x.runs" / "impl_1").mkdir(parents=True)
        (outside / "x.runs" / "impl_1" / "runme.log").write_text(impl_log("all"))
        self.run_dir(log=impl_log("place_design", "Phase 2.4 Evil\x1b]0;pwned\x07\x1b[31mred\n"),
                     running="place_design")
        os.symlink(outside, self.proj / "linked")
        out = self.status("--all")
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertIn("Phase 2.4 Evil", out)
        self.assertNotIn("x.runs", out)
        log = self.status("log", "--lines", "3")
        self.assertNotIn("\x1b", log)

    def synth_run(self, project, name, state, ago, session="Mon Dec 21 19:00:00 2026"):
        """An out-of-context or top-level synthesis run of a block design project."""
        d = project / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "top.tcl").write_text("synth_design -top top\n")
        log = HEADER.replace("Mon Dec 21 19:34:21 2026", session) + "Command: synth_design -top top\nStart RTL Elaboration\n"
        if state == "done":
            log += "synth_design completed successfully\nINFO: [Common 17-206] Exiting Vivado at x...\n"
        (d / "runme.log").write_text(log)
        (d / ".Vivado_Synthesis.queue.rst").write_text("")
        now = time.time()
        if state in ("running", "done"):
            (d / ".vivado.begin.rst").write_text('<Process Host="another-machine" Pid="1"/>')
            os.utime(d / ".vivado.begin.rst", (now - ago, now - ago))
        if state == "done":
            (d / ".vivado.end.rst").write_text("")
            os.utime(d / ".vivado.end.rst", (now - ago + 60, now - ago + 60))
        return d

    def test_block_design_build_is_one_group(self):
        runs = self.proj / "build" / "sys" / "sys.runs"
        for i in range(6):
            self.synth_run(runs, f"design_1_ip{i}_synth_1", "done" if i < 3 else "running", 300, f"s{i}")
        self.synth_run(runs, "synth_1", "queued", 0)
        # A build tool's archived copies of the same runs (in a hidden folder) aren't counted again,
        # and its own sessions that only create projects or launch runs aren't shown.
        archive = self.proj / "build" / "sys" / ".tool" / "logs" / "synthesis"
        self.synth_run(archive, "design_1_ip0_synth_1", "done", 300, "s0")
        (self.proj / "build" / "sys" / "create.log").write_text(HEADER + "Command: create_project x\n")
        out = self.status()
        self.assertIn("build/sys/sys.runs", out)
        self.assertIn("3 running  1 queued  3 done", out)
        self.assertIn("▶ design_1_ip4_synth_1", out)
        self.assertIn("1 queued: synth_1", out)
        self.assertIn("3 done: design_1_ip", out)
        self.assertIn("(ETA after one full build)", out)
        self.assertNotIn(".tool", out)
        self.assertNotIn("create.log", out)
        self.assertEqual(out.count("● running"), 1)  # only the run shown in full

    def test_build_eta_comes_from_earlier_builds_of_the_same_project(self):
        # A finished build in one copy of the repo, quiet for longer than SETTLE ...
        old = self.s.root / "copy" / "build" / "sys.runs"
        for name in ("design_1_ip0_synth_1", "synth_1"):
            self.synth_run(old, name, "done", 3600)
        d = old / "impl_1"
        self.run_dir(log=impl_log("all"), done=("init_design", "opt_design", "place_design", "route_design",
                                                "write_bitstream"), end=True, ago=3000)
        os.rename(self.proj / "build" / "demo.runs" / "impl_1", d)
        os.utime(d / ".vivado.end.rst", (time.time() - 2900, time.time() - 2900))
        self.status_in(self.s.root / "copy")
        flows = json.loads((self.data / "history.json").read_text())["flows"]["sys"]
        self.assertEqual(flows[0]["runs"], ["design_1_ip0_synth_1", "impl_1", "synth_1"])
        # ... gives a build of the same project elsewhere a real ETA, and the gap before impl_1 isn't the end.
        new = self.proj / "build" / "sys.runs"
        self.synth_run(new, "design_1_ip0_synth_1", "done", 200)
        self.synth_run(new, "synth_1", "done", 100)
        out = self.status()
        self.assertIn("next: impl_1", out)
        self.assertRegex(out, r" \d+%  elapsed [\d:]+  ETA ~\d+:\d\d")
        self.assertEqual(len(json.loads((self.data / "history.json").read_text())["flows"]["sys"]), 1)

    def status_in(self, folder):
        return self.s.run("python3", STATUS, "--dir", folder, AGENT_ADDON_DATA=str(self.data),
                          AGENT_ADDON_COLUMNS="100", AGENT_ADDON_COLOR="0").stdout

    def test_nothing_found(self):
        self.proj.mkdir()
        self.assertIn("No Vivado runs", self.status())


ADDON = {"name": "hello", "version": "1.0", "description": "says hello, 100% plain", "run": ["hello.py"],
         "commands": {"greet": "print a greeting", "env": "print what it was given"}, "default": "greet",
         "options": [{"flag": "--loud", "help": "shout"}, {"flag": "--name", "value": "who", "help": "who to greet"}]}
HELLO = """import os, sys, json
args = sys.argv[1:]
if args[:1] == ["env"]:
    print(json.dumps({k: v for k, v in os.environ.items() if k.startswith("AGENT_")} | {"args": args, "cwd": os.getcwd()}))
else:
    print("HELLO" if "--loud" in args else "hello", args)
"""


class AddonCliTest(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.home = self.s.root / "Agent"
        self.user = self.s.repo("myrepo", {"a.txt": "a\n"})
        self.agent("share", "--yes")

    def tearDown(self):
        self.s.cleanup()

    def agent(self, *args, check=True, **env):
        return self.s.run("python3", CLI, *args, cwd=self.user, check=check, **env)

    def make_addon(self, folder, manifest=None, git=False):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "addon.json").write_text(json.dumps(manifest or ADDON))
        (folder / "hello.py").write_text(HELLO)
        if git:
            self.s.git(folder, "init", "-q")
            self.s.git(folder, "add", "-A")
            self.s.git(folder, "commit", "-qm", "v1")
        return folder

    def test_official_vivado_addon(self):
        self.assertRegex(self.agent("addon").stdout, r"agent addon install .*vivado")
        self.agent("addon", "install", "vivado", "--yes")
        self.assertTrue((self.home / "addons" / "vivado" / "status.py").is_file())
        self.assertIn("vivado", self.agent("addon", "list").stdout)
        self.assertIn("% done", self.agent("--help").stdout)
        self.assertIn("--new-term", self.agent("vivado", "--help").stdout)
        self.assertIn("official addons up to date", self.agent("doctor", check=False).stdout)
        reg = json.loads((self.home / "addons.json").read_text())
        reg["vivado"]["version"] = "0.9"
        (self.home / "addons.json").write_text(json.dumps(reg))
        self.assertIn("agent addon update vivado", self.agent("doctor", check=False).stdout)
        out = self.agent("vivado").stdout
        self.assertIn("Vivado · myrepo", out)
        self.assertIn("No Vivado runs", out)
        self.assertIn(str(self.user), out)

    def test_install_run_update_and_remove(self):
        src = self.make_addon(self.s.root / "src" / "hello", git=True)
        out = self.agent("addon", "install", str(src), "--yes")
        self.assertIn("runs on this PC as you", out.stdout + out.stderr)
        reg = json.loads((self.home / "addons.json").read_text())
        self.assertEqual(len(reg["hello"]["commit"]), 40)
        self.assertIn("hello ['greet']", self.agent("hello").stdout)
        self.assertIn("HELLO ['greet', '--loud', '--name', 'bo']", self.agent("hello", "--loud", "--name", "bo").stdout)
        env = json.loads(self.agent("hello", "env").stdout)
        self.assertEqual(env["AGENT_PROJECT"], "myrepo")
        self.assertEqual(env["AGENT_PROJECT_DESKTOP"], str(self.user))
        self.assertEqual(env["AGENT_PROJECT_AGENT"], str(self.home / "work" / "myrepo"))
        self.assertEqual(env["AGENT_ADDON_DATA"], str(self.home / "addon-data" / "hello"))
        self.assertEqual(env["AGENT_SCRATCH"], "")
        (self.home / "work" / "area-builds").mkdir()
        (self.home / "work" / ".hidden").mkdir()
        self.assertEqual(json.loads(self.agent("hello", "env").stdout)["AGENT_SCRATCH"],
                         str(self.home / "work" / "area-builds"))
        self.assertEqual(env["cwd"], str(self.user))
        self.assertIn("unrecognized arguments", self.agent("hello", "--nope", check=False).stderr)
        self.assertIn("hello\tprint a greeting", self.agent("__complete", "bash", "hello", "g").stdout.replace("greet\t", "hello\t"))
        # Update picks up a new commit.
        (src / "hello.py").write_text(HELLO.replace('"hello"', '"hi"'))
        self.s.git(src, "commit", "-qam", "v2")
        self.agent("addon", "update", "hello", "--yes")
        self.assertIn("hi ['greet']", self.agent("hello").stdout)
        self.agent("addon", "rm", "hello")
        self.assertFalse((self.home / "addons" / "hello").exists())
        self.assertIn("unknown command 'hello'", self.agent("hello", check=False).stderr)

    def test_install_refusals(self):
        bad = self.make_addon(self.s.root / "push", dict(ADDON, name="push"))
        self.assertIn("built-in command", self.agent("addon", "install", str(bad), "--yes", check=False).stderr)
        opt = self.make_addon(self.s.root / "o", dict(ADDON, options=[{"flag": "--watch"}]))
        self.assertIn("--watch", self.agent("addon", "install", str(opt), "--yes", check=False).stderr)
        linked = self.make_addon(self.s.root / "linked")
        os.symlink("/etc/passwd", linked / "passwd")
        self.assertIn("is a link", self.agent("addon", "install", str(linked), "--yes", check=False).stderr)
        escape = self.make_addon(self.s.root / "esc", dict(ADDON, run=["../hello.py"]))
        self.assertIn("isn't a file inside", self.agent("addon", "install", str(escape), "--yes", check=False).stderr)
        self.assertIn("isn't an official addon", self.agent("addon", "install", "nope", "--yes", check=False).stderr)
        self.assertIn("--yes", self.agent("addon", "install", "vivado", check=False).stderr)
        self.assertFalse((self.home / "addons" / "vivado").exists())

    def test_watch_and_new_terminal(self):
        self.agent("addon", "install", str(self.make_addon(self.s.root / "h")), "--yes")
        p = self.s.run("timeout", "-s", "INT", "2", "python3", CLI, "hello", "--watch", "--every", "0.5",
                       cwd=self.user, check=False)
        self.assertGreaterEqual(p.stdout.count("hello ['greet']"), 2)
        self.assertIn("Ctrl-C to stop", p.stdout)
        log = self.s.root / "term.args"
        term = self.s.root / "faketerm"
        term.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n')
        term.chmod(0o755)
        self.assertIn("opened in a new", self.agent("hello", "--loud", "--new-term", TERMINAL=str(term)).stdout)
        for _ in range(50):
            if log.exists():
                break
            time.sleep(0.1)
        args = log.read_text().split("\n")
        self.assertEqual(args[0], "-e")
        self.assertIn("--watch", args)
        self.assertEqual(args[args.index("--project") + 1], "myrepo")
        self.assertIn("--loud", args)


if __name__ == "__main__":
    unittest.main()
