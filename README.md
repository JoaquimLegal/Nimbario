# Nimbário

Archive projects in the cloud, transfer files, and let AI agents retrieve just what they need. Nimbário connects to agents over MCP and runs transfers in the background, even after the chat closes.

## Install on Linux

Requires Python 3.11+, [uv](https://docs.astral.sh/uv/), [rclone](https://rclone.org/install/), and [restic](https://restic.net/).

```bash
uv tool install 'git+https://github.com/JoaquimLegal/Nimbario.git@v0.1.1'
nimbario doctor
```

From a local checkout, use `uv sync` and `uv run nimbario`. To put the command on your PATH, run `uv tool install --editable .`.

## Connect your account

Use your existing Google account. Enable the Drive API, create a **Desktop app** OAuth client in Google Cloud, and download its JSON file. On first setup, pass the file and an existing local directory the agent may access. Nimbário opens your browser and prints the sign-in link. [Google Cloud credentials](https://console.cloud.google.com/apis/credentials) · [Create an rclone OAuth client](https://rclone.org/drive/#making-your-own-client-id)

```bash
nimbario drive-login --credentials ~/Downloads/client.json --root ~/projects --open
nimbario drive-login-status
```

- **Account access.** The default `drive` scope lets Nimbário list and organize all files your account can access. To restrict access to files authorized for the app, pass `--scope drive.file` and use the same OAuth client on other installations. A free Google account shares up to 15 GB across Drive, Gmail, and Photos. [Drive OAuth scopes](https://developers.google.com/workspace/drive/api/guides/api-specific-auth) · [Google storage](https://support.google.com/googleone/answer/9312312?hl=en)
- **Other providers.** Configure an rclone remote for OneDrive, Dropbox, S3, WebDAV, or another supported provider. Run `nimbario setup --remote name:folder --root ~/projects`. Each profile defines a remote root and the local directories it can access. Use `--profile NAME` to connect an additional profile. [Supported providers](https://rclone.org/overview/)
- **Recovery.** Setup creates a restic repository at `.nimbario-vault`. Keep a secure copy of the profile password, stored at `~/.local/state/nimbario/default.password` by default. To open the same repository on another computer, use the same OAuth client and append `--password-file PATH` to the login command. OAuth tokens stay in the profile's private rclone configuration. Nimbário rebuilds project search from the remote snapshots.
- **Consent and reconnection.** Open the link on the computer running Nimbário. The rclone callback uses `127.0.0.1:53682`, and the link expires after ten minutes. If your external OAuth client is in **Testing** mode, the Drive refresh token generally expires after seven days. To reconnect the default profile created by guided sign-in, run `rclone --config ~/.local/state/nimbario/drive-login-default/rclone.conf config reconnect drive:`. Adjust the configuration path for other profiles. [Google OAuth token expiration](https://developers.google.com/identity/protocols/oauth2#expiration)

## Connect an AI agent

The local MCP server runs over `stdio`. On first use, the agent calls `connection_status`. If your Drive needs authorization, `start_drive_login` returns a link and can open it on this computer when you ask. Once you sign in, the agent can confirm the connection with `drive_login_status`. If the OAuth client has yet to be configured, the agent gets the Google Cloud link and the setup command. Enter your credentials in the browser, and keep the OAuth JSON and tokens on your computer.

**Codex CLI**

```bash
codex mcp add nimbario -- nimbario mcp
codex mcp get nimbario
```

**Claude Code**

```bash
claude mcp add --scope user --transport stdio nimbario -- nimbario mcp
claude mcp get nimbario
```

**OpenCode**

Add the `nimbario` entry under `mcp` in your `opencode.json` or `~/.config/opencode/opencode.json`.

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "nimbario": {
      "type": "local",
      "command": ["nimbario", "mcp"],
      "enabled": true
    }
  }
}
```

For other clients, configure a local MCP server with the command `nimbario` and argument `mcp`. Use the executable's absolute path if the client uses a different PATH. The optional agent skill covers onboarding, background jobs, and freeing local disk space. [Nimbário skill](skills/nimbario/SKILL.md)

## Files and project backups

| Operation | Example |
|---|---|
| Check storage | `nimbario space` |
| Create a folder | `nimbario mkdir projects` |
| List a folder | `nimbario ls projects` |
| Upload a file | `nimbario upload ~/projects/report.pdf projects/report.pdf` |
| Move a remote file | `nimbario move projects/report.pdf archive/report.pdf` |
| Download to a new path | `nimbario download archive/report.pdf ~/projects/recovered.pdf` |
| Save a project version | `nimbario backup ~/projects/MyApp --project my-app --description 'Final prototype'` |
| Find projects | `nimbario search prototype` |
| List files in a version | `nimbario files my-app --prefix src` |
| Read a small text file | `nimbario read my-app README.md` |
| Restore one path | `nimbario restore my-app ~/projects/review --path src/main.py` |
| Restore a full version | `nimbario restore my-app ~/projects/restored --version VERSION_ID` |

Regular files stay visible in the storage provider. Project snapshots use restic's encrypted format, with deduplication and compression. Searching by name or description returns the version and date. You can preview UTF-8 text up to 64 KiB. Backups exclude `.env`, `.env.*`, `*.pem`, `*.key`, `.venv`, `node_modules`, and `__pycache__` by default. Pass `--full` to include everything. The repository, local application state, and credentials are reserved for the backup workflow.

## Jobs, notifications, and estimates

Uploads, downloads, backups, and restores return a `job_id`. Jobs run independently of the agent while the computer is on. Use `nimbario status ID`, `nimbario wait ID`, `nimbario cancel ID`, or `nimbario retry ID` from a terminal. MCP provides the same actions and a completion history. You can request cancellation until the job begins publishing its final result.

- **Desktop notifications.** On Linux with `notify-send` and a D-Bus session, Nimbário sends a notification when a job finishes. Set `NIMBARIO_NOTIFICATIONS=0` to disable desktop notifications.
- **Event history.** `nimbario events` reads events after a cursor. `nimbario events --follow` streams local JSONL. Both operate without calling a model.
- **Resume an agent conversation.** Start `nimbario events --follow --agent codex --session SESSION_ID --cursor ~/.local/state/nimbario-codex.cursor` from the conversation's workspace. The receiver uses the agent CLI to deliver one notice per event. It also supports `--agent claude` and `--agent opencode`. Use `--job ID` for a single job or `--profile NAME` to filter by profile. The receiver only calls the model when a job finishes and requires an authenticated session that the client can resume.
- **Use a custom receiver.** `nimbario events --follow --cursor ~/.local/state/nimbario-events.cursor --exec /path/to/receiver` passes each event to a local executable on stdin. The cursor advances after the receiver succeeds. A failed delivery can be retried, so use `event_id` to deduplicate. The receiver handles chat resumption for your client.
- **Estimate transfer time.** `nimbario estimate 10000000000 --rate-mbps 100` estimates 800 seconds for 10 GB at 100 Mb/s. If you omit the rate, Nimbário uses recent transfers in the same direction and profile when samples exist. Restic reports backup processing progress. Regular uploads and downloads show network metrics when rclone provides them.
- **Check storage quota.** `nimbario space` reports provider capacity, usage, and remaining space when available, along with repository size and the time measured. `nimbario space projects` measures a regular remote folder. Results are given in bytes and decimal GB. Repository size counts stored objects. The logical size of a version measures the files that can be restored from it.

The worker stores jobs and events in SQLite under `~/.local/state/nimbario` or `NIMBARIO_HOME`. Restic locks the repository, and each installation runs one job at a time per profile. A failed upload may leave a temporary copy, identified in the job error. After a shutdown or network interruption, check the job and retry if needed. Whether a transfer can resume byte for byte depends on the storage provider and transport.

## Free local disk space

After a full backup, the agent can offer to free local disk space. Run the release command in an interactive terminal.

```bash
nimbario backup ~/projects/MyApp --project my-app --full
nimbario wait JOB_ID
nimbario release-local my-app ~/projects/MyApp --version VERSION_ID
```

Nimbário restores the version to a temporary directory and compares it with the current local project. This requires enough space for the temporary copy. After confirmation, the local project moves to the system trash. Empty the trash to reclaim the space. To reclaim space immediately, close the project, pass `--permanent`, and type the exact confirmation word `APAGAR`. The operation stops if files have changed. The MCP tool provides the command, and the terminal handles confirmation.

## Verify your installation

```bash
uv run python -m unittest discover -s tests -v
uv build
```

The integration tests exercise the CLI, the stdio MCP server, and rclone and restic against WebDAV on loopback. They check restored files, earlier versions, reconnection with a fresh cache, cancellation, completion after the MCP session closes, and cursor-based event delivery. The OAuth test verifies the rclone redirect to Google and the cancellation path. Signing in, checking quota, and measuring real transfer speeds require authorizing your own storage account.

[Codex MCP setup](https://developers.openai.com/codex/mcp) · [Claude Code](https://code.claude.com/docs/en/mcp) · [OpenCode](https://opencode.ai/docs/mcp-servers/) · [Restic with rclone](https://restic.readthedocs.io/en/stable/030_preparing_a_new_repo.html#other-services-via-rclone)
