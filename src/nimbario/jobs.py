import contextlib
import ctypes
import fcntl
import json
import math
import os
import re
import selectors
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from . import storage as s

TERMINAL = ("completed", "failed", "cancelled")
OPERATIONS = ("backup", "restore", "upload", "download", "mkdir", "move")


class Cancelled(Exception):
    pass


@contextlib.contextmanager
def database():
    with contextlib.closing(sqlite3.connect(s.home() / "jobs.sqlite3", timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, operation TEXT NOT NULL,
                params TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL,
                updated REAL NOT NULL, cancel INTEGER NOT NULL DEFAULT 0,
                progress TEXT NOT NULL DEFAULT '{}', outcome TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL,
                timestamp REAL NOT NULL, payload TEXT NOT NULL
            );
        """)
        with db:
            yield db


def job_dict(row):
    return {key: json.loads(row[key]) if key in ("params", "progress", "outcome") else row[key]
            for key in row.keys() if key != "cancel"}


def get(job_id):
    with database() as db:
        row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise s.Error("Tarefa não encontrada.")
    return job_dict(row)


def recent(profile=None, limit=20):
    sql = "SELECT * FROM jobs" + (" WHERE profile = ?" if profile else "") + " ORDER BY created DESC LIMIT ?"
    args = (profile, limit) if profile else (limit,)
    with database() as db:
        return [job_dict(row) for row in db.execute(sql, args)]


def events(after=0, limit=50):
    with database() as db:
        rows = db.execute("SELECT * FROM events WHERE event_id > ? ORDER BY event_id LIMIT ?", (after, limit))
        return [{"event_id": row["event_id"], "timestamp": row["timestamp"], **json.loads(row["payload"])}
                for row in rows]


def latest_event():
    with database() as db:
        return db.execute("SELECT COALESCE(MAX(event_id), 0) FROM events").fetchone()[0]


def normalize(kind, profile, params):
    args = dict(params)
    if kind in ("backup", "upload"):
        source = profile.local(args["source"])
        if not (source.is_file() or source.is_dir()):
            raise s.Error("Informe um arquivo ou pasta local existente.")
        args["source"] = str(source)
        if kind == "backup":
            if not source.is_dir():
                raise s.Error("Um backup de projeto requer uma pasta.")
            s.token(args["project"], "O projeto")
            s.metadata(args.get("description", ""), args.get("full", False))
    if kind in ("upload", "mkdir", "move"):
        profile.target(s.relative(args["target"]))
        if kind == "move":
            profile.target(s.relative(args["source"]))
            if args["target"].startswith(args["source"] + "/") or args["target"] == args["source"]:
                raise s.Error("Escolha um destino fora da origem.")
    if kind in ("restore", "download"):
        args["target"] = str(profile.destination(args["target"]))
        if kind == "download":
            profile.target(s.relative(args["source"]))
        else:
            s.token(args["project"], "O projeto")
            if args.get("version"):
                s.token(args["version"], "A versão")
            for path in args.get("paths") or ():
                s.relative(path)
    return args


def submit(kind, profile_name, **params):
    profile = s.load(profile_name)
    if kind not in OPERATIONS:
        raise s.Error("Operação desconhecida.")
    args = normalize(kind, profile, params)
    job_id = uuid4().hex
    now = time.time()
    with database() as db:
        db.execute("INSERT INTO jobs (id, profile, operation, params, state, created, updated) VALUES (?, ?, ?, ?, 'queued', ?, ?)",
                   (job_id, profile_name, kind, json.dumps(args), now, now))
    try:
        subprocess.Popen([sys.executable, "-m", "nimbario.cli", "_worker", job_id],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as exc:
        finish(job_id, "failed", {"error": str(exc)})
        raise s.Error(f"Não foi possível iniciar a tarefa {job_id}.") from exc
    return {"job_id": job_id, "state": "queued"}


def cancel(job_id):
    with database() as db:
        changed = db.execute("UPDATE jobs SET cancel = 1 WHERE id = ? AND state IN ('queued', 'running')",
                             (job_id,)).rowcount
    return {"job_id": job_id, "requested": bool(changed), "state": get(job_id)["state"]}


def can_continue(job_id):
    with database() as db:
        row = db.execute("SELECT state, cancel FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row["state"] in TERMINAL or (row["cancel"] and row["state"] != "publishing"):
        raise Cancelled


def publish(job_id):
    with database() as db:
        change = db.execute("UPDATE jobs SET state = 'publishing', updated = ? WHERE id = ? AND state = 'running' AND cancel = 0",
                            (time.time(), job_id)).rowcount
    if not change:
        raise Cancelled


def progress_state(job_id, progress):
    with database() as db:
        db.execute("UPDATE jobs SET updated = ?, progress = ? WHERE id = ?",
                   (time.time(), json.dumps(progress), job_id))


def finish(job_id, state, outcome, *, stale_before=None):
    when = time.time()
    with database() as db:
        job = db.execute("SELECT profile, operation, state FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not job:
            return
        updated = db.execute("""UPDATE jobs SET state = ?, updated = ?, outcome = ? WHERE id = ?
                             AND state NOT IN ('completed', 'failed', 'cancelled') AND updated < ?""",
                             (state, when, json.dumps(outcome), job_id, stale_before or when + 1)).rowcount
        if not updated:
            return
        payload = {"job_id": job_id, "profile": job["profile"], "operation": job["operation"],
                   "state": state, "outcome": outcome}
        db.execute("INSERT INTO events(job_id, timestamp, payload) VALUES (?, ?, ?)", (job_id, when, json.dumps(payload)))
    if (os.environ.get("NIMBARIO_NOTIFICATIONS", "1") != "0" and shutil.which("notify-send")
            and os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        labels = {"completed": "Concluída", "failed": "Falhou", "cancelled": "Cancelada"}
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(["notify-send", "--app-name=Nimbário", "Nimbário",
                            f"{labels[state]} · {payload['operation']} · {job_id[:8]}"],
                           check=False, timeout=3, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def sweep():
    older_than = time.time() - 300
    with database() as db:
        lost = db.execute("SELECT id FROM jobs WHERE state IN ('queued', 'running', 'publishing') AND updated < ?",
                          (older_than,)).fetchall()
    for row in lost:
        finish(row["id"], "failed", {"error": "O processo parou de emitir progresso. Confira o destino antes de repetir."},
               stale_before=older_than)


def telemetry(message, *, network):
    if network and isinstance(stats := message.get("stats"), dict):
        size = stats.get("totalBytes")
        done = stats.get("bytes", 0)
        rate = stats.get("speed") or None
        return {"network_bytes": done, "network_total_bytes": size, "network_rate_Bps": rate,
                "network_eta_seconds": stats.get("eta"), "completed_files": stats.get("transfers")}
    if message.get("message_type") == "status":
        return {key: message[key] for key in ("bytes_done", "total_bytes", "files_done", "total_files",
                                              "seconds_remaining", "percent_done") if key in message}
    return {}


def stop_process(process):
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def run_tracked(job_id, command, *, cwd=None, network=False):
    report = get(job_id)["progress"]
    summary = {}
    messages = []
    heartbeat = time.monotonic()
    with subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as process:
        try:
            with selectors.DefaultSelector() as selector:
                for stream in (process.stdout, process.stderr):
                    selector.register(stream, selectors.EVENT_READ, bytearray())
                while selector.get_map():
                    can_continue(job_id)
                    for key, _ in selector.select(timeout=0.5):
                        chunk = os.read(key.fd, 65536)
                        buffer = key.data
                        buffer.extend(chunk)
                        lines = buffer.split(b"\n")
                        buffer[:] = lines.pop()
                        if not chunk:
                            selector.unregister(key.fileobj)
                            if buffer:
                                lines.append(bytes(buffer))
                        for line in lines:
                            try:
                                data = json.loads(line)
                            except ValueError:
                                data = {}
                            if isinstance(data, dict):
                                report.update(telemetry(data, network=network))
                                if data.get("message_type") == "summary":
                                    summary = data
                            if key.fileobj is process.stderr:
                                messages = (messages + [line.decode(errors="replace")[-800:]])[-8:]
                    now = time.monotonic()
                    if now - heartbeat >= 0.75:
                        progress_state(job_id, report)
                        heartbeat = now
            code = process.wait()
            can_continue(job_id)
        except BaseException:
            stop_process(process)
            raise
    progress_state(job_id, report)
    if code:
        raise s.Error(f"{Path(command[0]).name} saiu com código {code}. " + "\n".join(messages))
    return summary


def atomic_publish(source, target):
    # Linux renameat2 preserves an existing destination even if it appeared during the transfer.
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise s.Error("Esta instalação precisa de Linux com suporte a renameat2 para publicar uma restauração.")
    code = rename(-100, os.fsencode(source), -100, os.fsencode(target), 1)
    if code:
        error = ctypes.get_errno()
        raise s.Error(f"Não foi possível publicar {target}: {os.strerror(error)}.")


def backup(profile, job_id, args):
    project = args["project"]
    source = profile.local(args["source"])
    full = args.get("full", False)
    exclusion = [] if full else [f"--exclude={pattern}" for pattern in s.BACKUP_EXCLUDES]
    parents = s.snapshots(profile, project)
    parent = ["--parent", max(parents, key=lambda row: row["time"])["id"]] if parents else []
    info = s.metadata(args.get("description", ""), full)
    summary = run_tracked(job_id, profile.restic(
        "backup", "--json", "--tag", f"nimbario-project:{project},nimbario-version:{job_id},nimbario-pending,{info}",
        *exclusion, *parent, ".",
    ), cwd=source)
    if not summary.get("snapshot_id"):
        raise s.Error("O restic terminou sem confirmar a criação de uma versão.")
    publish(job_id)
    run_tracked(job_id, profile.restic("tag", "--add", "nimbario-ready", "--remove", "nimbario-pending",
                                       summary["snapshot_id"]))
    receipt = s.snapshot_summary(s.select(profile, project, job_id))
    return {**receipt, "new_packed_size": s.metric(summary.get("data_added_packed")),
            "excluded": list(s.BACKUP_EXCLUDES) if not full else [], "release_eligible": full,
            "release_offer": "Quer verificar a cópia no cofre e liberar espaço local?" if full else None}


def restore(profile, job_id, args):
    snapshot = s.select(profile, args["project"], args.get("version"))
    target = profile.destination(args["target"])
    patterns = [word for file in args.get("paths") or () for word in
                ("--include", "/" + re.sub(r"([*?\[\]\\])", r"\\\1", file))]
    with tempfile.TemporaryDirectory(prefix=".nimbario-", dir=target.parent) as folder:
        payload = Path(folder) / "payload"
        run_tracked(job_id, profile.restic("restore", "--json", snapshot["id"], "--target", str(payload),
                                         "--verify", *patterns))
        if not payload.is_dir() or (patterns and not any(payload.iterdir())):
            raise s.Error("Nenhum arquivo corresponde aos caminhos selecionados.")
        publish(job_id)
        atomic_publish(payload, target)
    return {"target": str(target), "verified": True, "version": s.snapshot_summary(snapshot)["version"]}


def raw(profile, job_id, kind, args):
    def copy(source, target, directory):
        command = ["copy", "--create-empty-src-dirs"] if directory else ["copyto"]
        run_tracked(job_id, profile.rclone(*command, "--checksum", "--use-json-log", "--log-level", "INFO",
                                     "--stats", "1s", "--stats-log-level", "NOTICE", str(source), str(target)), network=True)

    if kind == "download":
        source = profile.target(args["source"])
        info = s.stat(profile, args["source"])
        if info is None:
            raise s.Error("Arquivo ou pasta remoto não encontrado.")
        target = profile.destination(args["target"])
        with tempfile.TemporaryDirectory(prefix=".nimbario-", dir=target.parent) as folder:
            payload = Path(folder) / "payload"
            if info["IsDir"]:
                payload.mkdir()
            copy(source, payload, info["IsDir"])
            publish(job_id)
            atomic_publish(payload, target)
        return {"target": str(target)}

    relative = args["target"]
    target = profile.target(relative)
    if s.stat(profile, relative) is not None:
        raise s.Error("Já há um arquivo ou pasta com esse nome no destino.")
    if kind == "mkdir":
        publish(job_id)
        run_tracked(job_id, profile.rclone("mkdir", target))
    elif kind == "move":
        if s.stat(profile, args["source"]) is None:
            raise s.Error("A origem remota não existe.")
        publish(job_id)
        run_tracked(job_id, profile.rclone("moveto", "--immutable", profile.target(args["source"]), target))
    else:
        source = profile.local(args["source"])
        directory = source.is_dir()
        parent = relative.rpartition("/")[0]
        staging = profile.target((parent + "/" if parent else "") + ".nimbario-upload-" + job_id)
        try:
            if directory:
                s.invoke(profile.rclone("mkdir", staging))
            copy(source, staging, directory)
            publish(job_id)
            if s.stat(profile, relative) is not None:
                raise s.Error("O destino apareceu durante o envio. Os arquivos existentes foram preservados.")
            # Keep staged data if publishing fails so it can be inspected or recovered manually.
            run_tracked(job_id, profile.rclone("moveto", "--immutable", staging, target))
        except Cancelled:
            with contextlib.suppress(s.Error):
                s.invoke(profile.rclone("purge" if directory else "deletefile", staging))
            raise
        except s.Error as exc:
            raise s.Error(f"{exc}\nÁrea temporária do envio: {staging}") from exc
    return {"target": relative}


def worker(job_id):
    with database() as db:
        claimed = db.execute("UPDATE jobs SET state = 'running', updated = ? WHERE id = ? AND state = 'queued'",
                             (time.time(), job_id)).rowcount
    if not claimed:
        return
    job = get(job_id)
    try:
        profile = s.load(job["profile"])
        lock_file = s.home() / (profile.name + ".lock")
        with lock_file.open("a") as lock:
            while True:
                can_continue(job_id)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    progress_state(job_id, {"waiting_for_profile": True})
                    time.sleep(1)
            progress_state(job_id, {})
            args = normalize(job["operation"], profile, job["params"])
            if job["operation"] == "backup":
                outcome = backup(profile, job_id, args)
            elif job["operation"] == "restore":
                outcome = restore(profile, job_id, args)
            else:
                outcome = raw(profile, job_id, job["operation"], args)
        finish(job_id, "completed", outcome)
    except Cancelled:
        finish(job_id, "cancelled", {})
    except Exception as exc:
        finish(job_id, "failed", {"error": str(exc)})


def retry(job_id):
    job = get(job_id)
    if job["state"] not in ("failed", "cancelled"):
        raise s.Error("Somente tarefas que falharam ou foram canceladas podem ser repetidas.")
    return submit(job["operation"], job["profile"], **job["params"])


def estimate(size_bytes, rate_mbps=None, direction="download", profile="default"):
    if size_bytes < 0 or (rate_mbps is not None and (rate_mbps <= 0 or not math.isfinite(rate_mbps))):
        raise s.Error("Informe tamanho não negativo e taxa finita maior que zero.")
    if direction not in ("download", "upload"):
        raise s.Error("A direção deve ser upload ou download.")
    if rate_mbps is not None:
        rate = rate_mbps * 1_000_000 / 8
        source = "informada"
    else:
        samples = [job["progress"]["network_rate_Bps"] for job in recent(profile, 50)
                   if job["state"] == "completed" and job["operation"] == direction
                   and job["progress"].get("network_rate_Bps")]
        rate = sum(samples[:5]) / len(samples[:5]) if samples else None
        source = "últimas transferências do perfil" if samples else None
    return {"size": s.metric(size_bytes), "rate_Mbps": rate * 8 / 1_000_000 if rate else None,
            "seconds": round(size_bytes / rate, 2) if rate else None, "rate_source": source}
