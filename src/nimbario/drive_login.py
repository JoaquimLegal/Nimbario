"""First-time Google Drive authorization using rclone's loopback flow."""

import configparser
import contextlib
import fcntl
import io
import json
import os
import re
import selectors
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import storage as s

LOGIN_URL = re.compile(rb"http://127\.0\.0\.1:53682/auth\?state=[a-zA-Z0-9_-]+")
CLIENT_ID = re.compile(r"[a-zA-Z0-9_-]+\.apps\.googleusercontent\.com")
CLIENT_SECRET = re.compile(r"[a-zA-Z0-9_-]+")
CONSOLE = "https://console.cloud.google.com/apis/credentials"
TTL = 600


def directory(profile):
    folder = s.home() / ("drive-login-" + s.token(profile, "O perfil"))
    folder.mkdir(mode=0o700, exist_ok=True)
    return folder


def lock():
    handle = (s.home() / "drive-login.lock").open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise s.Error("Já existe uma autorização do Google em andamento neste Nimbário.") from None
    return handle


def report(folder, state, **fields):
    s.private_file(folder / "status.json", json.dumps({"state": state, **fields}))


def load_report(folder):
    path = folder / "status.json"
    return json.loads(path.read_text()) if path.is_file() else {}


def prepare(profile, credentials, roots, scope, password_file=None):
    if scope not in ("drive", "drive.file"):
        raise s.Error("Use o escopo drive ou drive.file.")
    with lock():
        if s.profile_path(profile).exists():
            raise s.Error("Esse perfil já está conectado. Use outro nome para outra conta.")
        try:
            exported = json.loads(Path(credentials).expanduser().read_text())
            installed = exported["installed"]
            client_id, secret = installed["client_id"], installed["client_secret"]
            if not (CLIENT_ID.fullmatch(client_id) and CLIENT_SECRET.fullmatch(secret)):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError):
            raise s.Error("Selecione o JSON do cliente OAuth do Google do tipo App para computador.") from None
        allowed = [Path(root).expanduser().resolve(strict=True) for root in roots]
        if not allowed or any(not root.is_dir() for root in allowed):
            raise s.Error("Autorize pelo menos uma pasta local existente.")
        folder = directory(profile)
        password = None
        if password_file:
            password = Path(password_file).expanduser().read_text()
        config = configparser.ConfigParser(interpolation=None)
        config["drive"] = {"type": "drive", "scope": scope, "client_id": client_id, "client_secret": secret}
        encoded = io.StringIO()
        config.write(encoded)
        s.private_file(folder / "rclone.conf", encoded.getvalue())
        if password is not None:
            s.private_file(folder / "recovery.password", password)
        else:
            (folder / "recovery.password").unlink(missing_ok=True)
        s.private_file(folder / "settings.json", json.dumps({"roots": list(map(str, allowed)), "scope": scope}))
        report(folder, "prepared")
    return status(profile)


def status(profile):
    if s.profile_path(profile).exists():
        return {"state": "connected", "profile": profile, "message": "O perfil já está conectado."}
    folder = directory(profile)
    if not (folder / "settings.json").is_file():
        return {"state": "credentials_required", "profile": profile, "credential_setup_url": CONSOLE,
                "next_command": f'nimbario drive-login --profile {profile} --credentials "/caminho/cliente.json" --root "/pasta/autorizada" --open',
                "message": "Habilite a Drive API e baixe o JSON de um cliente OAuth do tipo App para computador."}
    result = load_report(folder)
    if result.get("state") in ("starting", "waiting", "configuring") and time.time() >= result.get("expires_at", 0):
        return {"state": "expired", "profile": profile, "message": "O link expirou. Inicie outra autorização."}
    return {"state": "prepared", **result, "profile": profile}


def browser(result, open_browser):
    if not open_browser or "login_url" not in result:
        return result
    opener = shutil.which("xdg-open")
    opened = False
    if opener and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        try:
            proc = subprocess.Popen([opener, result["login_url"]], start_new_session=True,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                opened = proc.wait(timeout=0.5) == 0
            except subprocess.TimeoutExpired:
                opened = True
        except OSError:
            pass
    return {**result, "browser_open_requested": opened}


def begin(profile, open_browser=False):
    current = status(profile)
    if current["state"] in ("credentials_required", "connected", "waiting", "configuring", "starting"):
        return browser(current, open_browser)
    if not all(s.available().values()):
        raise s.Error("Instale rclone e restic antes de conectar a conta.")
    folder = directory(profile)
    with lock() as handle:
        expires_at = int(time.time()) + TTL
        report(folder, "starting", expires_at=expires_at)
        try:
            subprocess.Popen([sys.executable, "-m", "nimbario.cli", "_drive_login", profile, str(handle.fileno())],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True, pass_fds=(handle.fileno(),))
        except OSError:
            report(folder, "failed", message="Falha ao iniciar a autorização local.")
            raise
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        current = status(profile)
        if current["state"] != "starting":
            break
        time.sleep(0.05)
    return browser(current, open_browser)


def authorize(config, folder, expires_at):
    arguments = s.rclone("--config", str(config), "config", "update", "drive",
                         "config_auth_no_browser=true", "config_is_local=true",
                         "config_change_team_drive=false", "config_refresh_token=true", "--no-output")
    with subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE) as process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stderr, selectors.EVENT_READ)
                tail = b""
                sent = False
                while (timeout := expires_at - time.time()) > 0:
                    if not selector.select(timeout=min(timeout, 1)):
                        continue
                    chunk = os.read(process.stderr.fileno(), 8192)
                    if not chunk:
                        return process.wait(timeout=5)
                    if not sent:
                        tail = (tail + chunk)[-8192:]
                        if match := LOGIN_URL.search(tail):
                            report(folder, "waiting", login_url=match.group().decode(), expires_at=expires_at,
                                   message="Abra o link no navegador deste computador e autorize no Google.")
                            sent = True
                raise TimeoutError
        finally:
            if process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()


def worker(profile, lock_fd):
    with os.fdopen(lock_fd, "a"):
        folder = directory(profile)
        settings = json.loads((folder / "settings.json").read_text())
        config = folder / "rclone.conf"
        expires_at = load_report(folder)["expires_at"]
        try:
            if authorize(config, folder, expires_at):
                raise s.Error("O Google não concluiu a autorização. Confira o consentimento no navegador, "
                              "a credencial de desktop e a disponibilidade da porta local 53682.")
            config.chmod(0o600)
            report(folder, "configuring", expires_at=int(time.time()) + 240,
                   message="Conta autorizada. Preparando o cofre de projetos.")
            recovery = folder / "recovery.password"
            try:
                s.setup(profile, "drive:", settings["roots"], recovery if recovery.is_file() else None,
                        rclone_config=config)
            except s.Error as exc:
                if "senha original" in str(exc):
                    raise s.Error("O Drive já contém um cofre. Repita drive-login com --credentials, --root "
                                  "e --password-file apontando para a senha original.") from None
                raise s.Error("A conta foi autorizada, mas o cofre não pôde ser preparado. "
                              "Verifique se a Drive API está habilitada e a pasta tem permissão de escrita.") from None
            recovery.unlink(missing_ok=True)
            report(folder, "connected", message="Google Drive conectado.")
        except TimeoutError:
            report(folder, "expired", message="O link expirou. Inicie outra autorização.")
        except (s.Error, OSError, subprocess.SubprocessError) as exc:
            report(folder, "failed", message=str(exc) if isinstance(exc, s.Error) else "A autorização local falhou.")
