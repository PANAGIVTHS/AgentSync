import json
import os
import sys
import time
import unittest

from helpers import BIN, CLI, Sandbox

BOARD = str(BIN / "board")


class BoardTest(unittest.TestCase):
    """The board end to end: your ideas, the agent taking one, progress, a question, handoff, merge."""

    def setUp(self):
        self.s = Sandbox()
        self.home = self.s.root / "Agent"
        self.user = self.s.repo("myrepo", {"src/a.txt": "one\n"})
        self.agent("share", "--yes")
        self.work = self.home / "work" / "myrepo"

    def tearDown(self):
        self.s.cleanup()

    def agent(self, *args, check=True, cwd=None, **env):
        return self.s.run("python3", CLI, *args, cwd=cwd or self.user, check=check, **env)

    def board(self, *args, check=True):
        """The agent's `board` command, inside its clone."""
        return self.s.run(BOARD, *args, cwd=self.work, check=check, AGENT_WORK=str(self.home / "work"),
                          AGENT_HANDOFFS=str(self.home / "handoffs"))

    def show(self, columns=140):
        return self.agent("board", AGENT_ADDON_COLUMNS=str(columns)).stdout

    def commit(self, rel, text, new_branch=None, when=None):
        if new_branch:
            self.s.git(self.work, "switch", "-q", "-c", new_branch)
        (self.work / rel).write_text(text)
        self.s.git(self.work, "add", "-A")
        env = {"GIT_COMMITTER_DATE": f"@{int(when)} +0000"} if when else {}
        self.s.run("git", "-C", self.work, "commit", "-q", "-m", f"agent: {rel}", **env)

    def column(self, out, title):
        """The text under one column heading (side-by-side layout): the cells in that heading's span."""
        lines = out.splitlines()
        head = next(i for i, ln in enumerate(lines) if title in ln and "Ideas" in ln)
        start = lines[head].index(title)
        nxt = [lines[head].find(t, start + 1) for t in ("Working", "Waiting for you", "Review", "Done")]
        end = min([n for n in nxt if n > start] or [10 ** 6])
        return "\n".join(ln[start:end] for ln in lines[head + 2:])

    def test_a_task_moves_across_the_board(self):
        self.assertIn("Nothing on the board", self.agent("board", cwd=self.s.root).stdout)
        out = self.agent("board", "add", "notify", "addon", "--note", "desktop notifications").stdout
        self.assertIn("added idea #1: notify addon", out)
        self.agent("board", "add", "build queue")
        self.assertIn("#1 notify addon", self.column(self.show(), "Ideas"))
        self.assertIn("#1 notify addon — desktop notifications  (you)", self.board().stdout)

        # The agent takes #1 (agent-task start NAME --card 1 does this) and works on it.
        self.commit("src/a.txt", "two\n", new_branch="agent/notify")
        self.assertIn("#1 notify addon is now being worked on", self.board("_start", "notify", "--card", "1").stdout)
        self.board("progress", "2/4 watcher done")
        out = self.show()
        working = self.column(out, "Working")
        self.assertIn("● #1 notify addon", working)
        self.assertIn("2/4 watcher done", working)
        self.assertNotIn("notify", self.column(out, "Ideas"))
        self.assertIn("#2 build queue", self.column(out, "Ideas"))

        # It asks something: the card moves to "Waiting for you" with the question.
        self.board("wait", "Should notifications make a sound?")
        out = self.show()
        self.assertIn("Should notifications make", self.column(out, "Waiting for you"))
        self.assertNotIn("notify", self.column(out, "Working"))
        # A commit after asking means it went on.
        self.commit("src/b.txt", "b\n", when=time.time() + 5)
        self.assertIn("#1 notify addon", self.column(self.show(), "Working"))

        # Handoff: Review. Merge: Done, and the card leaves the board file once it's old.
        self.board("wait", "again?")
        self.board("_handoff", "notify")
        hand = self.home / "handoffs" / "myrepo" / "notify.md"
        hand.write_text("# notify\n")
        os.utime(hand, (time.time() + 10, time.time() + 10))
        out = self.show()
        self.assertIn("#1 notify addon", self.column(out, "Review"))
        self.assertIn("agent review notify", self.column(out, "Review"))
        self.assertNotIn("again?", out)
        self.agent("merge", "notify")
        self.s.git(self.user, "commit", "-q", "-m", "take notify")
        out = self.show()
        self.assertIn("✓ #1 notify addon", self.column(out, "Done"))
        self.assertIn("ideas 1  done 1", out.splitlines()[0])

    def test_narrow_terminal_hostile_text_and_removing_ideas(self):
        self.agent("board", "add", "evil\x1b]0;pwned\x07 idea")
        board = self.home / "handoffs" / "myrepo" / "board.json"
        data = json.loads(board.read_text())
        data["cards"].append({"id": 9, "title": "x" * 5000, "task": "", "note": "\x1b[2J", "by": "agent"})
        data["cards"].append({"id": "bad"})
        board.write_text(json.dumps(data))
        out = self.agent("board", AGENT_ADDON_COLUMNS="60").stdout
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertIn("Ideas", out)
        self.assertTrue(all(len(line) <= 60 for line in out.splitlines()), out)
        self.agent("board", "rm", "#1", "9")
        self.assertIn("Nothing on the board yet", self.agent("board", AGENT_ADDON_COLUMNS="60").stdout)
        self.assertIn("no idea #5", self.agent("board", "rm", "5", check=False).stderr)
        # The agent can't take a card twice, or work outside a task branch.
        self.agent("board", "add", "one")
        self.assertIn("not on a task branch", self.board("progress", "x", check=False).stderr)

    def test_themed_output(self):
        self.agent("board", "add", "themed idea")
        rich = {"AGENT_PLAIN": "0", "PYTHONPATH": os.pathsep.join(p for p in sys.path if "site-packages" in p)}
        wide = self.agent("board", COLUMNS="130", **rich).stdout
        if "╭" not in wide:
            self.skipTest("Rich isn't installed")
        self.assertIn("✻ Board · myrepo", wide)
        self.assertRegex(wide, r"│ Ideas  1 +│ Working +│ Waiting for you +│ Review +│ Done \(7 days\)")
        self.assertIn("#1 themed idea", wide)
        narrow = self.agent("board", COLUMNS="70", **rich).stdout
        self.assertIn("● Ideas", narrow)
        self.assertTrue(all(len(line) <= 70 for line in narrow.splitlines()))
        watched = self.agent("board", AGENT_ADDON_COLOR="1", AGENT_ADDON_COLUMNS="120", **rich).stdout
        self.assertIn("\x1b[", watched)  # --watch keeps the colours though output is captured

    def test_watch_and_new_terminal(self):
        self.agent("board", "add", "watch me")
        p = self.s.run("timeout", "-s", "INT", "3", "python3", CLI, "board", "--watch", "--every", "1",
                       cwd=self.user, check=False)
        self.assertGreaterEqual(p.stdout.count("#1 watch me"), 2)
        term, log = self.s.root / "faketerm", self.s.root / "args"
        term.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n')
        term.chmod(0o755)
        self.agent("board", "--new-term", TERMINAL=str(term))
        for _ in range(50):
            if log.exists():
                break
            time.sleep(0.1)
        args = log.read_text().split("\n")
        self.assertIn("board", args)
        self.assertIn("--watch", args)
        self.assertEqual(args[args.index("--project") + 1], "myrepo")


if __name__ == "__main__":
    unittest.main()
