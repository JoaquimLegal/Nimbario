from datetime import datetime, timezone
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import drive_login, jobs
from . import storage as s

server = FastMCP(
    "Nimbário",
    instructions=(
        "Call connection_status on first use. To connect Google Drive, call start_drive_login and show its "
        "link. Open the browser only when asked. The user grants consent on Google's website. Ask them "
        "to configure their desktop OAuth client locally if credentials are needed. "
        "Return background job IDs immediately and explain how to receive "
        "completion. Use completion_events on the next relevant turn instead of polling. For local "
        "space release, offer release_command after a completed full backup. The terminal handles verification and confirmation."
    ),
)
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)


def limit(number):
    return max(1, min(number, 200))


@server.tool(annotations=READ)
def connection_status(profile: str = "default") -> dict[str, Any]:
    """Check first-run requirements and tell the user how to authorize their provider."""
    result = s.doctor(profile)
    if result.get("code") == "SETUP_REQUIRED":
        result["google_drive_login"] = drive_login.status(profile)
    return result


@server.tool(annotations=WRITE)
def start_drive_login(profile: str = "default", open_browser: bool = False) -> dict[str, Any]:
    """Start Google Drive authorization and return its local browser link. Open it only if the user requested it."""
    return drive_login.begin(profile, open_browser)


@server.tool(annotations=READ)
def drive_login_status(profile: str = "default") -> dict[str, Any]:
    """Check Google Drive authorization after the user finishes consenting in the browser."""
    return drive_login.status(profile)


@server.tool(annotations=READ)
def storage_space(profile: str = "default", path: str | None = None) -> dict[str, Any]:
    """Report provider quota and the size of the vault or an optional remote folder in bytes and GB."""
    return {**s.space(s.load(profile), path), "measured_at": datetime.now(timezone.utc).isoformat()}


@server.tool(annotations=READ)
def remote_files(path: str = "", max_items: int = 100, profile: str = "default") -> dict[str, Any]:
    """List ordinary remote files and folders within the authorized provider profile."""
    return s.raw_list(s.load(profile), path, limit(max_items))


@server.tool(annotations=WRITE)
def remote_mkdir(target: str, profile: str = "default") -> dict[str, Any]:
    """Create a remote folder in a background job."""
    return jobs.submit("mkdir", profile, target=target)


@server.tool(annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True))
def remote_move(source: str, target: str, profile: str = "default") -> dict[str, Any]:
    """Move or rename a remote file or folder without replacing an existing destination."""
    return jobs.submit("move", profile, source=source, target=target)


@server.tool(annotations=WRITE)
def upload(source: str, target: str, profile: str = "default") -> dict[str, Any]:
    """Queue a file or folder upload to the provider. The target must be a new relative path."""
    return jobs.submit("upload", profile, source=source, target=target)


@server.tool(annotations=WRITE)
def download(source: str, target: str, profile: str = "default") -> dict[str, Any]:
    """Queue a download to a new path under an authorized local root."""
    return jobs.submit("download", profile, source=source, target=target)


@server.tool(annotations=WRITE)
def backup_project(source: str, project: str, description: str = "", full: bool = False, profile: str = "default") -> dict[str, Any]:
    """Queue an encrypted backup. Use full when the user may later want to release local space."""
    return jobs.submit("backup", profile, source=source, project=project, description=description, full=full)


@server.tool(annotations=READ)
def search_projects(query: str = "", max_items: int = 30, profile: str = "default") -> dict[str, Any]:
    """Find completed project archive versions by project name or description."""
    return s.search(s.load(profile), query, limit(max_items))


@server.tool(annotations=READ)
def archive_files(project: str, version: str | None = None, prefix: str = "", offset: int = 0,
                  max_items: int = 100, profile: str = "default") -> dict[str, Any]:
    """List paths in a saved version, with path-prefix selection and pagination."""
    return s.archived_files(s.load(profile), project, version, prefix, limit(max_items), max(0, offset))


@server.tool(annotations=READ)
def read_archive_file(project: str, path: str, version: str | None = None, profile: str = "default") -> dict[str, Any]:
    """Read archived UTF-8 text up to 64 KiB. Use restore for binary or larger files."""
    return s.read_text(s.load(profile), project, path, version)


@server.tool(annotations=WRITE)
def restore_project(project: str, target: str, version: str | None = None, paths: list[str] | None = None,
                    profile: str = "default") -> dict[str, Any]:
    """Queue a verified restore into a new local folder. An optional list selects specific paths."""
    return jobs.submit("restore", profile, project=project, target=target, version=version, paths=paths)


@server.tool(annotations=READ)
def job_status(job_id: str) -> dict[str, Any]:
    """Read a job on demand. A queued job runs independently of this MCP session."""
    jobs.sweep()
    return jobs.get(job_id)


@server.tool(annotations=READ)
def recent_jobs(profile: str | None = None, max_items: int = 20) -> list[dict[str, Any]]:
    """List jobs with their current statuses and available progress."""
    jobs.sweep()
    return jobs.recent(profile, limit(max_items))


@server.tool(annotations=WRITE)
def cancel_job(job_id: str) -> dict[str, Any]:
    """Request cancellation before the job publishes its final result."""
    return jobs.cancel(job_id)


@server.tool(annotations=WRITE)
def retry_job(job_id: str) -> dict[str, Any]:
    """Queue a new attempt for a failed or cancelled job."""
    return jobs.retry(job_id)


@server.tool(annotations=READ)
def completion_events(after: int = 0, max_items: int = 30) -> dict[str, Any]:
    """Read durable completion events after a cursor. Desktop notices and external listeners work without agent polling."""
    jobs.sweep()
    items = jobs.events(max(0, after), limit(max_items))
    return {"items": items, "next_cursor": items[-1]["event_id"] if items else after}


@server.tool(annotations=READ)
def estimate_transfer(size_bytes: int, direction: Literal["upload", "download"] = "download",
                      rate_mbps: float | None = None, profile: str = "default") -> dict[str, Any]:
    """Estimate duration using a supplied Mbps rate or recent measured transfers on this profile."""
    return jobs.estimate(size_bytes, rate_mbps, direction, profile)


@server.tool(annotations=READ)
def release_command(project: str, source: str, version: str | None = None, profile: str = "default") -> dict[str, Any]:
    """Offer verified disk-space release as an interactive user command after a full backup."""
    import shlex

    selected = s.snapshot_summary(s.select(s.load(profile), project, version))
    if not selected["full"]:
        return {"eligible": False, "message": "Crie um backup com full=true antes de liberar espaço local."}
    source = str(s.load(profile).local(source))
    return {"eligible": True, "message": "Quer verificar a cópia na nuvem e liberar espaço local?",
            "command": shlex.join(["nimbario", "release-local", project, source,
                                   "--version", selected["version"], "--profile", profile])}
