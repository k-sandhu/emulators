# SFTP Server & SFTPGo API

Use provider `sftp` with intercepted hosts `sftp.halcyonadvisory.example` and
`api.sftp.halcyonadvisory.example`, gateway prefix `/sftp`, or dedicated port `44151`.

The provider exposes two interfaces backed by the shared POSIX VFS (`emulators.providers._vfs`):

1. **Opt-in Loopback SSH-2.0 / SFTP v3 TCP Server** (`emulators.providers.sftp.sftp_server`) speaking
   genuine RFC 4251–4254 binary SSH packets and SFTP v3 (`draft-ietf-secsh-filexfer-02`) over TCP.
2. **SFTPGo v2-compatible REST Admin & WebClient API** (`/api/v2/...`) for managing users, virtual
   folders, SSH host keys, live sessions, audit events, webhooks, and browser-style file transfers.

## Seeded data & credentials

All employee accounts and documents are deterministically seeded from the shared synthetic world
(*Halcyon Advisory Group*):

- **Admin HTTP Basic (`GET /api/v2/token`)**: `admin:admin` (override password via
  `EMULATORS_SFTP_ADMIN_PASSWORD`).
- **Admin API key header**: `X-SFTPGO-API-KEY: sftpgo_test_key_local` (override via
  `EMULATORS_SFTP_API_KEY`).
- **Control-plane Bearer tokens (`POST /_emulator/tokens`)**:
  - App-only tokens (`{}`) or admin employees (`arjun.mehta` / `p035`) have full Admin API access.
  - Delegated non-admin employees (`maya.chen` / `p018`) are scoped to `/api/v2/user/...` WebClient
    endpoints and receive `403 Forbidden` on admin endpoints.
- **Seeded SFTP users** (chrooted to `/home/<username>` with `/shared` and `/archive` virtual folders):
  - All 45 active Halcyon employees, password `halcyon` (e.g., `maya.chen`, `arjun.mehta`).
  - `maya.chen` is pre-seeded with a deterministic Ed25519 SSH public key; obtain the matching
    private key in tests via `from emulators.providers.sftp import maya_test_ed25519_key; key = maya_test_ed25519_key(hub.seed)`.
  - `partner-ro` (password `partner-ro`): read-only external partner account mapped to `c001`
    (*Northwind Logistics*), home `/sftp/partners/c001`, permissions `{"/": ["list", "download"]}`,
    with `/archive` mounted read-only.
- **Seeded virtual folders**:
  - `shared` -> `/sftp/shared` (read-write, contains `welcome.txt`)
  - `archive` -> `/sftp/archive` (read-only bind mount of `/sftp/world`)
  - `dropzone` -> `/sftp/dropzone` (read-write, contains `inbound-sample.csv`)
  - `world` -> `/sftp/world` (`worldfs` populated lazily with Halcyon team spaces and documents)
- **Cross-hub `filesystem` bridge**: Set `EMULATORS_SFTP_SHARE_FILESYSTEM=1` before constructing a
  hub containing both `filesystem` and `sftp`, create a virtual folder with
  `"source_provider": "filesystem"`, or invoke `POST /_emulator/actions/mount_filesystem`. Files
  written via `filesystem` appear live over SFTP TCP and vice versa.

## SSH-2.0 / SFTP v3 over TCP

Start the loopback TCP server for the lifetime of an async test using `sftp_server(hub, port=0)` and
connect with the bundled pure-Python async `SftpClient` (or any RFC 4251–4254 SFTP v3 client):

```python
from emulators.core.hub import EmulatorHub
from emulators.providers.sftp import SftpClient, maya_test_ed25519_key, sftp_server

hub = EmulatorHub(providers=["sftp"])
async with sftp_server(hub, port=0) as info:
    async with await SftpClient.connect(
        info.host,
        info.port,
        username="maya.chen",
        private_key=maya_test_ed25519_key(hub.seed),
    ) as sftp:
        entries = await sftp.listdir("/")
        await sftp.write_file("/shared/report.txt", b"hello sftp")
        data = await sftp.read_file("/shared/report.txt")
```

### Supported SSH-2.0 algorithms & SFTP v3 operations

- **Banner**: `SSH-2.0-EmulatorsSFTP_1.0`
- **Key exchange (KEX)**: `curve25519-sha256`, `curve25519-sha256@libssh.org`, `diffie-hellman-group14-sha256`
- **Host keys**: `ssh-ed25519` (deterministic from `hub.seed` + rotation generation), `rsa-sha2-256` (2048-bit RSA)
- **Ciphers**: `aes256-ctr`, `aes128-ctr`
- **MACs**: `hmac-sha2-256`, `hmac-sha1`
- **Compression**: `none`
- **Authentication (`ssh-userauth`)**: `none` (returns `password,publickey`), `password`, `publickey`
  (supports both query `SSH_MSG_USERAUTH_PK_OK` and signed Ed25519 / RSA SHA-256 verification)
- **SFTP v3 packets**: `INIT`/`VERSION`, `REALPATH` (chroot-jailed), `STAT`, `LSTAT`, `FSTAT`,
  `SETSTAT`, `FSETSTAT`, `OPENDIR`, `READDIR` (with POSIX `ls -l` longname), `CLOSE`, `OPEN`
  (`READ`, `WRITE`, `APPEND`, `CREAT`, `TRUNC`, `EXCL`), `READ`, `WRITE` (random-access offsets),
  `REMOVE`, `MKDIR`, `RMDIR`, `RENAME`, `READLINK`, `SYMLINK`, and OpenSSH extensions
  `posix-rename@openssh.com` and `statvfs@openssh.com`.

## REST API endpoints (`/api/v2/...`)

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/api/v2/token` | Admin Basic | Issues admin Bearer token (`access_token`, `expires_at`). |
| GET | `/api/v2/user/token` | User Basic | Issues WebClient Bearer token for an SFTP user; logs `login` / `login_failed`. |
| GET | `/api/v2/status` | Admin | Server status, SFTP listener state, live connection count, user/folder counts. |
| GET | `/api/v2/hostkeys` | Admin | Current SSH Ed25519 and RSA host public keys and SHA-256 fingerprints. |
| GET | `/api/v2/connections` | Admin | List active live SSH/SFTP TCP sessions. |
| DELETE | `/api/v2/connections/{id}` | Admin | Forcibly disconnect an active SSH/SFTP session. |
| GET / POST | `/api/v2/users` | Admin | List (`?limit=&offset=&username=`) or create SFTP users. |
| GET / PUT / DELETE | `/api/v2/users/{username}` | Admin | Inspect, update (keys, password, status, expiration, quotas, permissions, virtual folders), or delete user. |
| GET / POST | `/api/v2/folders` | Admin | List or create virtual folders (local VFS, readonly, or `source_provider="filesystem"`). |
| GET / PUT / DELETE | `/api/v2/folders/{name}` | Admin | Inspect, update, or delete virtual folders. |
| GET | `/api/v2/events` | Admin | Audit log of SSH/HTTP logins, failures, uploads, downloads, deletes, renames, mkdirs (`?username=&action=&limit=`). |
| GET / POST | `/api/v2/webhooks` | Admin | List or subscribe to SFTP webhook events. |
| DELETE | `/api/v2/webhooks/{id}` | Admin | Remove a webhook subscription. |
| GET | `/api/v2/user/files` | User | List files in user's chroot + virtual folders (`?path=/`). |
| POST | `/api/v2/user/files/upload` | User | Upload raw body or `multipart/form-data` (`?path=/file.txt`). |
| GET | `/api/v2/user/files/download` | User | Download file bytes (`?path=/file.txt`). |
| DELETE | `/api/v2/user/files` | User | Delete file or empty directory (`?path=/file.txt`). |
| POST | `/api/v2/user/dirs` | User | Create directory (`?path=/sub`). |
| PUT | `/api/v2/user/files/rename` | User | Rename/move file or directory (`?path=/a&target=/b`). |

## Webhooks & signature scheme

Register a webhook via `POST /api/v2/webhooks` with `{"url": "...", "secret": "...", "events": ["upload", "login_failed"]}`
(or `["*"]`). Each matching SFTP or WebClient operation dispatches an HTTP `POST` through `ctx.webhooks`
with:

- `X-SFTPGo-Event`: action name (`login`, `login_failed`, `upload`, `download`, `delete`, `rename`,
  `mkdir`, `rmdir`, `symlink`, `setstat`).
- `X-SFTPGo-Signature`: lowercase hex HMAC-SHA256 of the raw JSON request body keyed by the
  subscription's `secret`.

## Control-plane actions (`/_emulator/actions/...`)

- `drop_inbound_file`: Drop a file into a user's chroot (`{"username": "maya.chen", "path": "/in.csv", "content": "..."}`)
  or a virtual folder (`{"folder": "dropzone", "path": "/batch.csv", "content_base64": "..."}`) and emit an `upload` event.
- `mount_filesystem`: Mount a path from the hub's `filesystem` provider into an SFTP virtual folder
  (`{"source_path": "/mnt/world", "folder_name": "world-fs", "virtual_path": "/world-fs", "users": ["maya.chen"]}`).
- `rotate_host_key`: Advance the deterministic SSH host key generation and return the new Ed25519
  and RSA public keys and fingerprints (restored on `hub.reset()`).
- `disconnect_sessions`: Forcibly close all active TCP sessions (optionally filtered by `{"username": "..."}`).

## Known gaps

- TCP listener is opt-in via `sftp_server(hub)` (matching `healthcare.mllp_server`); `emulators serve`
  exposes the HTTP REST API only.
- SSH channel requests other than `subsystem="sftp"` (such as interactive `pty-req`/`shell`/`exec`
  and port forwarding) return `SSH_MSG_CHANNEL_FAILURE`.
- AEAD ciphers (`chacha20-poly1305@openssh.com`, `aes256-gcm@openssh.com`), SSH key re-exchange
  mid-session, keyboard-interactive auth, and SFTP protocol versions 4–6 are not implemented.
- `SSH_FXP_SYMLINK` uses OpenSSH / Paramiko / AsyncSSH wire argument order (`targetpath`, `linkpath`).
- RSA host keys are cached per `(seed, generation)` within a process rather than derived from a
  deterministic PRNG across processes; Ed25519 host and user keys are 100% deterministic across processes.
