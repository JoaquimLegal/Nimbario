import base64
import json
import os
import re
import secrets
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

VAULT = ".nimbario-vault"
TOKEN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
BACKUP_EXCLUDES = (".env", ".env.*", "*.pem", "*.key", ".venv", "node_modules", "__pycache__")
SECRET_NAMES = (".env", ".env.", ".pem", ".key", "id_rsa", "id_ed25519")


class Error(Exception):
    pass


def home():
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    folder = Path(os.environ.get("NIMBARIO_HOME", base / "nimbario")).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


def private_file(path, value):
    scratch = path.with_name("." + path.name + "." + secrets.token_hex(6))
    try:
        with os.fdopen(os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            stream.write(value)
        scratch.replace(path)
    finally:
        scratch.unlink(missing_ok=True)


def token(value, label):
    if not TOKEN.fullmatch(value):
        raise Error(f"{label} deve ter até 64 caracteres ASCII minúsculos, números, hífen ou sublinhado.")
    return value


def relative(value, *, root=False):
    if root and value in ("", "."):
        return ""
    parts = value.split("/")
    if any(piece in ("", ".", "..") for piece in parts) or any(
        char in value for char in ("\\", ":", "\x00", "\n", "\r")
    ):
        raise Error("Use um caminho remoto relativo, sem '..' ou nomes de outros remotos.")
    return "/".join(parts)


def binary(name):
    override = os.environ.get("NIMBARIO_" + name.upper())
    user_binary = Path.home() / ".local/bin" / name
    return override or shutil.which(name) or (str(user_binary) if user_binary.is_file() else name)


def invoke(args, *, cwd=None, env=None, allowed=(0,)):
    try:
        result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Error(f"Falha ao executar {Path(args[0]).name}. {exc}") from exc
    if result.returncode not in allowed:
        detail = result.stderr.decode(errors="replace").strip()[-2400:]
        raise Error(detail or f"{Path(args[0]).name} saiu com código {result.returncode}.")
    return result


def result_json(result):
    try:
        return json.loads(result.stdout)
    except (ValueError, UnicodeError) as exc:
        raise Error("O provedor retornou uma resposta que o Nimbário não conseguiu ler.") from exc


def rclone(*args):
    return [binary("rclone"), *args]


def available():
    return {name: shutil.which(binary(name)) is not None for name in ("rclone", "restic")}


@dataclass(frozen=True)
class Profile:
    name: str
    remote: str
    roots: tuple[Path, ...]
    rclone_config: Path | None = None

    @property
    def password(self):
        return home() / f"{self.name}.password"

    def target(self, path="", *, internal=False):
        tail = relative(path, root=True)
        if not internal and tail.split("/")[0].casefold() == VAULT.casefold():
            raise Error("A pasta do repositório é reservada aos backups.")
        return self.remote + ("/" if tail and not self.remote.endswith((":", "/")) else "") + tail

    def restic(self, *args):
        import shlex

        config = ["-o", "rclone.args=" + shlex.join([
            "serve", "restic", "--stdio", "--b2-hard-delete", "--config", str(self.rclone_config),
        ])] if self.rclone_config else []
        return [
            binary("restic"), "-r", "rclone:" + self.target(VAULT, internal=True),
            "--password-file", str(self.password), "--retry-lock", "2m", "-o", "rclone.program=" + binary("rclone"),
            *config, *args,
        ]

    def rclone(self, *args):
        config = ("--config", str(self.rclone_config)) if self.rclone_config else ()
        return rclone(*config, *args)

    def local(self, path):
        original = Path(path).expanduser().absolute()
        candidate = original.resolve()
        if original.is_symlink() or not any(candidate.is_relative_to(root) for root in self.roots):
            raise Error("Caminho fora das raízes locais autorizadas no perfil.")
        if candidate == home() or candidate.is_relative_to(home()) or home().is_relative_to(candidate):
            raise Error("O diretório de estado e credenciais do Nimbário é reservado.")
        return candidate

    def destination(self, path):
        destination = self.local(path)
        if not destination.parent.is_dir() or destination.exists():
            raise Error("Escolha um destino novo dentro de uma pasta existente e autorizada.")
        return destination


def profile_path(name):
    return home() / (token(name, "O perfil") + ".json")


def load(name="default"):
    path = profile_path(name)
    if not path.is_file():
        raise Error("Primeira conexão necessária. Execute nimbario setup --root /pasta/autorizada.")
    try:
        data = json.loads(path.read_text())
        config = Path(data["rclone_config"]) if data.get("rclone_config") else None
        return Profile(name, data["remote"], tuple(Path(root) for root in data["roots"]), config)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Error("O arquivo do perfil está inválido.") from exc


def stat(profile, path, *, internal=False):
    result = invoke(profile.rclone("lsjson", "--stat", profile.target(path, internal=internal)), allowed=(0, 3, 4))
    if result.returncode:
        return None
    return result_json(result)


def setup(name, remote, roots, password_file=None, *, rclone_config=None):
    config = profile_path(name)
    if config.exists():
        raise Error("Esse perfil já existe. Use outro nome para conectar um repositório diferente.")
    if not all(available().values()):
        raise Error("Instale rclone e restic antes de conectar a conta.")
    if not re.fullmatch(r"[\w .-]+:[^\r\n\x00]*", remote) or remote.startswith(("-", " ")):
        raise Error("Informe um remoto já configurado no rclone, como drive: ou s3:meu-bucket.")
    remote_name = remote.split(":", 1)[0] + ":"
    local_roots = tuple(Path(path).expanduser().resolve(strict=True) for path in roots)
    if not local_roots or not all(path.is_dir() for path in local_roots):
        raise Error("Autorize pelo menos uma pasta local existente.")
    profile = Profile(name, remote, local_roots, Path(rclone_config) if rclone_config else None)
    remotes = invoke(profile.rclone("listremotes")).stdout.decode().splitlines()
    if remote_name not in remotes:
        raise Error(f"Configure {remote_name} pelo rclone config e execute o setup novamente.")
    exists = stat(profile, VAULT + "/config", internal=True) is not None
    if password_file:
        password = Path(password_file).expanduser().read_text().strip()
    elif profile.password.exists():
        password = profile.password.read_text().strip()
    elif exists:
        raise Error("O cofre já existe. Informe a senha original com --password-file.")
    else:
        password = secrets.token_urlsafe(36)
    if not password or "\n" in password:
        raise Error("A senha do repositório deve caber em uma linha.")
    private_file(profile.password, password + "\n")
    invoke(profile.restic("cat", "config") if exists else profile.restic("init"))
    private_file(config, json.dumps({"remote": profile.remote, "roots": list(map(str, local_roots)),
                                    "rclone_config": rclone_config and str(rclone_config)}))
    return {"profile": name, "remote": profile.remote, "roots": list(map(str, local_roots)),
            "password_file": str(profile.password), "existing_vault": exists}


def doctor(name):
    tools = available()
    if not profile_path(name).is_file():
        return {
            "ready": False, "profile": name, "tools": tools, "code": "SETUP_REQUIRED",
            "message": "Conecte o Google Drive com nimbario drive-login ou configure outro provedor com rclone config.",
            "next_command": f"nimbario setup --profile {name} --remote drive: --root /pasta/autorizada",
        }
    profile = load(name)
    return {"ready": all(tools.values()) and profile.password.is_file(), "profile": name,
            "tools": tools, "remote": profile.remote, "roots": list(map(str, profile.roots))}


def metric(value):
    return {"bytes": value, "gb": round(value / 1_000_000_000, 6)} if value is not None else None


def space(profile, path=None):
    warnings = []
    quota = {}
    try:
        quota = result_json(invoke(profile.rclone("about", "--json", profile.target()))) or {}
    except Error as exc:
        warnings.append(str(exc))
    used = None
    if "total" in quota and "free" in quota:
        used = quota["total"] - quota["free"]
    elif "used" in quota and "other" in quota:
        used = quota["used"] + quota["other"]
    elif "used" in quota:
        used = quota["used"]
    target = profile.target(path) if path is not None else profile.target(VAULT, internal=True)
    counted = result_json(invoke(profile.rclone("size", "--json", target)))
    return {
        "quota": {key: metric(val) for key, val in {
            "total": quota.get("total"), "used": used, "free": quota.get("free"),
            "trash": quota.get("trashed"), "provider_files": quota.get("used"),
            "other_services": quota.get("other"),
        }.items()},
        "counted": {"path": path if path is not None else "vault", "files": counted["count"],
                    "size": metric(counted["bytes"]), "unknown_size_files": counted.get("sizeless", 0)},
        "warnings": warnings,
    }


def raw_list(profile, path, limit):
    rows = result_json(invoke(profile.rclone("lsjson", profile.target(path))))
    rows = [row for row in rows if row["Name"].casefold() != VAULT.casefold()]
    rows.sort(key=lambda row: (not row["IsDir"], row["Name"].casefold()))
    return {"items": [
        {"name": row["Name"], "directory": row["IsDir"], "size": metric(row["Size"]) if row["Size"] >= 0 else None,
         "modified": row.get("ModTime")} for row in rows[:limit]
    ], "total": len(rows)}


def metadata(description, full):
    if len(description.encode()) > 1024:
        raise Error("Use até 1 KiB para a descrição do projeto.")
    data = json.dumps({"description": description, "full": full}, ensure_ascii=False).encode()
    return "nimbario-meta:" + base64.urlsafe_b64encode(data).decode()


def tag_value(tags, prefix):
    return next((tag[len(prefix):] for tag in tags if tag.startswith(prefix)), "")


def snapshots(profile, project=None, version=None, *, ready=True):
    filters = ["nimbario-ready" if ready else "nimbario-pending"]
    if project:
        filters.append("nimbario-project:" + token(project, "O projeto"))
    if version:
        filters.append("nimbario-version:" + token(version, "A versão"))
    return result_json(invoke(profile.restic("snapshots", "--json", "--tag", ",".join(filters)))) or []


def snapshot_summary(row):
    tags = row.get("tags", [])
    encoded = tag_value(tags, "nimbario-meta:")
    data = json.loads(base64.urlsafe_b64decode(encoded)) if encoded else {}
    size = row.get("summary", {}).get("total_bytes_processed")
    return {"project": tag_value(tags, "nimbario-project:"), "version": tag_value(tags, "nimbario-version:"),
            "date": row["time"], "description": data.get("description", ""), "full": data.get("full", False),
            "logical_size": metric(size)}


def search(profile, query="", limit=20):
    query = query.strip().casefold()
    rows = snapshots(profile)
    versions = [snapshot_summary(row) for row in rows]
    matches = [row for row in versions if query in (row["project"] + " " + row["description"]).casefold()]
    matches.sort(key=lambda row: (row["project"] == query, row["date"]), reverse=True)
    return {"items": matches[:limit], "total": len(matches)}


def select(profile, project, version=None):
    rows = snapshots(profile, project, version)
    if not rows:
        raise Error("Nenhuma versão publicada para esse projeto e versão.")
    return max(rows, key=lambda row: (row["time"], row["id"]))


def archived_files(profile, project, version=None, prefix="", limit=100, offset=0):
    snapshot = select(profile, project, version)
    prefix = relative(prefix, root=True)
    requested = ("/" + prefix,) if prefix else ()
    result = invoke(profile.restic("ls", "--json", snapshot["id"], *requested))
    entries = (json.loads(line) for line in result.stdout.splitlines())
    rows = [
        {"path": item["path"].lstrip("/"), "type": item["type"], "size": metric(item.get("size"))}
        for item in entries if "path" in item and item["path"] != "/"
    ]
    return {"version": snapshot_summary(snapshot)["version"], "items": rows[offset:offset + limit],
            "total": len(rows), "next_offset": offset + limit if offset + limit < len(rows) else None}


def read_text(profile, project, path, version=None):
    path = relative(path)
    if any(piece == ".git" or piece.startswith(SECRET_NAMES) or piece.endswith((".pem", ".key"))
           for piece in PurePosixPath(path).parts):
        raise Error("Prévia indisponível para caminhos de credenciais ou metadados internos do Git.")
    snapshot = select(profile, project, version)
    result = invoke(profile.restic("ls", "--json", snapshot["id"], "/" + path))
    entries = (json.loads(line) for line in result.stdout.splitlines())
    entry = next((row for row in entries if row.get("path") == "/" + path), {})
    if entry.get("type") != "file" or entry.get("size", 65537) > 65536:
        raise Error("Escolha um arquivo de texto com até 64 KiB. Para arquivos maiores, use restauração seletiva.")
    content = invoke(profile.restic("dump", snapshot["id"], "/" + path)).stdout
    try:
        if b"\x00" in content:
            raise UnicodeError
        return {"path": path, "content": content.decode("utf-8"), "version": snapshot_summary(snapshot)["version"]}
    except UnicodeError as exc:
        raise Error("A prévia requer texto UTF-8.") from exc
