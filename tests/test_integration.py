import asyncio
import json
import os
import pty
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from nimbario.release import identical


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lab = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.lab.cleanup)
        cls.root = Path(cls.lab.name)
        cls.local = cls.root / "projects"
        cls.local.mkdir()
        backend = cls.root / "remote"
        backend.mkdir()
        cls.env = dict(os.environ, NIMBARIO_HOME=str(cls.root / "state"), NIMBARIO_NOTIFICATIONS="0",
                       RCLONE_CONFIG=str(cls.root / "rclone.conf"))
        rclone = cls.env.get("NIMBARIO_RCLONE", "rclone")
        if not shutil.which(rclone) or not shutil.which(cls.env.get("NIMBARIO_RESTIC", "restic")):
            raise unittest.SkipTest("O teste requer rclone e restic no PATH.")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        cls.remote = subprocess.Popen([rclone, "serve", "webdav", str(backend), "--addr", f"127.0.0.1:{port}"],
                                      env=cls.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop():
            cls.remote.terminate()
            cls.remote.wait(timeout=10)

        cls.addClassCleanup(stop)
        url = f"http://127.0.0.1:{port}/"
        for _ in range(60):
            try:
                with urllib.request.urlopen(url, timeout=1):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("O servidor WebDAV local não respondeu.")
        Path(cls.env["RCLONE_CONFIG"]).write_text(f"[network]\ntype = webdav\nurl = {url}\nvendor = rclone\n")

    @classmethod
    def cli(cls, *args, check=True, extra_env=None):
        result = subprocess.run([sys.executable, "-m", "nimbario.cli", *map(str, args)], capture_output=True,
                                text=True, env={**cls.env, **(extra_env or {})}, timeout=40)
        if check and result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout else result.stderr

    def complete(self, job):
        outcome = self.cli("wait", job["job_id"], check=False)
        self.assertEqual(outcome["state"], "completed", outcome)
        return outcome

    def test_network_archive_mcp_background_and_vault_reconnect(self):
        self.assertEqual(self.cli("doctor")["code"], "SETUP_REQUIRED")
        setup = self.cli("setup", "--remote", "network:", "--root", self.local)
        self.assertFalse(setup["existing_vault"])
        self.assertEqual(Path(setup["password_file"]).stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.cli("doctor")["ready"])

        project = self.local / "source"
        project.mkdir()
        (project / "notes").mkdir()
        (project / "notes/spec.txt").write_text("versão 1\n")
        (project / "notes/literal[1].txt").write_text("colchetes\n")
        (project / ".env").write_text("EXAMPLE_SYNTHETIC=1\n")
        first = self.complete(self.cli("backup", project, "--project", "demo", "--description", "Painel de teste"))
        self.assertEqual(first["outcome"]["excluded"][0], ".env")
        self.assertFalse(first["outcome"]["release_eligible"])
        self.assertEqual(self.cli("search", "painel")["total"], 1)
        self.assertEqual(self.cli("read", "demo", "notes/spec.txt")["content"], "versão 1\n")
        self.assertNotIn(".env", [item["path"] for item in self.cli("files", "demo")["items"]])

        (project / "notes/spec.txt").write_text("versão 2\n")
        second = self.complete(self.cli("backup", project, "--project", "demo", "--full"))
        self.assertTrue(second["outcome"]["release_eligible"])
        self.assertEqual(self.cli("search", "demo")["total"], 2)
        restored = self.local / "restored"
        selected = self.local / "selected"
        self.complete(self.cli("restore", "demo", restored, "--version", second["id"]))
        self.assertTrue(identical(project, restored))
        self.complete(self.cli("restore", "demo", selected, "--path", "notes/literal[1].txt"))
        self.assertEqual((selected / "notes/literal[1].txt").read_text(), "colchetes\n")
        self.assertFalse((selected / "notes/spec.txt").exists())
        missing = self.cli("restore", "demo", self.local / "missing", "--path", "not-present")
        self.assertEqual(self.cli("wait", missing["job_id"], check=False)["state"], "failed")
        self.assertFalse((self.local / "missing").exists())
        usage = self.cli("space")
        self.assertGreater(usage["counted"]["size"]["bytes"], 0)
        self.assertEqual(self.cli("estimate", 10_000_000_000, "--rate-mbps", "100")["seconds"], 800)

        self.complete(self.cli("mkdir", "projects"))
        sent = self.complete(self.cli("upload", project / "notes/spec.txt", "projects/spec.txt"))
        self.assertEqual(sent["progress"]["network_bytes"], (project / "notes/spec.txt").stat().st_size)
        self.complete(self.cli("move", "projects/spec.txt", "projects/renamed.txt"))
        self.assertEqual(self.cli("ls", "projects")["items"][0]["name"], "renamed.txt")
        self.assertNotIn(".nimbario-vault", [item["name"] for item in self.cli("ls")["items"]])
        target = self.local / "by-agent.txt"

        async def agent():
            params = StdioServerParameters(command=sys.executable, args=["-m", "nimbario.cli", "mcp"], env=self.env)
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    self.assertIn("download", {tool.name for tool in tools.tools})
                    doc = await session.call_tool("connection_status")
                    self.assertTrue(doc.structuredContent["ready"])
                    archived = await session.call_tool("read_archive_file", {"project": "demo", "path": "notes/spec.txt"})
                    self.assertEqual(archived.structuredContent["content"], "versão 2\n")
                    release = await session.call_tool("release_command", {"project": "demo", "source": str(project)})
                    self.assertTrue(release.structuredContent["eligible"])
                    events = await session.call_tool("completion_events", {"max_items": 200})
                    cursor = events.structuredContent["next_cursor"]
                    denied = await session.call_tool("download", {"source": "projects/renamed.txt",
                                                                   "target": str(self.root / "unauthorized.txt")})
                    self.assertTrue(denied.isError)
                    queued = await session.call_tool("download", {"source": "projects/renamed.txt", "target": str(target)})
                    self.assertFalse(queued.isError, queued)
                    return cursor, queued.structuredContent

        cursor, queued = asyncio.run(agent())
        completed = self.complete(queued)
        self.assertEqual(target.read_text(), "versão 2\n")
        self.assertEqual(completed["operation"], "download")

        inbox = self.root / "inbox"
        callback = self.root / "callback"
        callback.write_text(f"#!{sys.executable}\nimport sys\nwith open({str(inbox)!r}, 'a') as f: f.write(sys.stdin.read())\n")
        callback.chmod(0o700)
        cursor_file = self.root / "cursor"
        args = [sys.executable, "-m", "nimbario.cli", "events", "--after", str(cursor), "--exec", str(callback),
                "--cursor", str(cursor_file)]
        subprocess.run(args, check=True, env=self.env, capture_output=True, timeout=10)
        subprocess.run(args, check=True, env=self.env, capture_output=True, timeout=10)
        notices = [json.loads(line) for line in inbox.read_text().splitlines()]
        self.assertEqual([notice["job_id"] for notice in notices], [queued["job_id"]])
        fake_bin = self.root / "fake-cli"
        fake_bin.mkdir()
        resumed = self.root / "resumed.json"
        fake_codex = fake_bin / "codex"
        fake_codex.write_text(f"#!{sys.executable}\nimport json,sys\nwith open({str(resumed)!r}, 'w') as f:\n"
                              "    json.dump({'args':sys.argv[1:], 'prompt':sys.stdin.read()}, f)\n")
        fake_codex.chmod(0o700)
        self.cli("events", "--job", queued["job_id"], "--agent", "codex", "--session", "example-session",
                 extra_env={"PATH": str(fake_bin) + os.pathsep + self.env["PATH"]})
        call = json.loads(resumed.read_text())
        self.assertEqual(call["args"], ["exec", "--sandbox", "read-only", "resume", "--skip-git-repo-check",
                                        "example-session", "-"])
        self.assertIn(queued["job_id"], call["prompt"])
        self.assertIn('"state": "completed"', call["prompt"])
        self.complete(self.cli("upload", project / "notes", "projects/notes"))
        directory_target = self.local / "raw-directory"
        self.complete(self.cli("download", "projects/notes", directory_target))
        self.assertTrue(identical(project / "notes", directory_target))

        alternate = {"NIMBARIO_HOME": str(self.root / "fresh-profile"), "RESTIC_CACHE_DIR": str(self.root / "fresh-cache")}
        reopened = self.cli("setup", "--remote", "network:", "--root", self.local,
                            "--password-file", setup["password_file"], extra_env=alternate)
        self.assertTrue(reopened["existing_vault"])
        previous = self.cli("read", "demo", "notes/spec.txt", "--version", first["id"], extra_env=alternate)
        self.assertEqual(previous["content"], "versão 1\n")

        large = self.local / "cancel.bin"
        large.write_bytes(os.urandom(2 * 1024 * 1024))
        slow = self.cli("upload", large, "projects/cancel.bin", extra_env={"RCLONE_BWLIMIT": "64k"})
        for _ in range(25):
            job = self.cli("status", slow["job_id"])
            if job["progress"].get("network_bytes", 0) > 0 or job["state"] != "running":
                if job["state"] != "queued":
                    break
            time.sleep(0.25)
        self.assertTrue(self.cli("cancel", slow["job_id"])["requested"])
        self.assertEqual(self.cli("wait", slow["job_id"], check=False)["state"], "cancelled")
        self.assertNotIn("cancel.bin", [item["name"] for item in self.cli("ls", "projects")["items"]])

        master, slave = pty.openpty()
        try:
            command = [sys.executable, "-m", "nimbario.cli", "release-local", "demo", str(project),
                       "--version", second["id"], "--permanent"]
            with subprocess.Popen(command, stdin=slave, stderr=slave, stdout=subprocess.PIPE, env=self.env) as terminal:
                os.write(master, b"APAGAR\n")
                stdout = terminal.communicate(timeout=40)[0]
                os.set_blocking(master, False)
                diagnostic = os.read(master, 65536).decode(errors="replace")
                self.assertEqual(terminal.returncode, 0, diagnostic)
                result = json.loads(stdout)
                self.assertTrue(result["removed"])
        finally:
            os.close(slave)
            os.close(master)
        self.assertFalse(project.exists())
        self.assertEqual(self.cli("read", "demo", "notes/spec.txt")["content"], "versão 2\n")


if __name__ == "__main__":
    unittest.main()
