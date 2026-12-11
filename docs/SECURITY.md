# ShortForge security

ShortForge serves its dashboard and editing API on the loopback interface. Start it with `npm start` and visit **http://127.0.0.1:8787**.

A signed-in account can use its library, Studio and Settings. The browser uses a random session handle bound to its origin. Temporary dashboard sessions use tab storage. When the user selects **Keep me signed in on this computer**, the browser saves only its opaque handle. The engine stores the rotating provider refresh token encrypted with a key protected by the Linux Secret Service or Windows DPAPI. The encrypted record binds its project, browser handle digest, origin, account and expiration. Restoration requires the matching handle and successful provider validation. Signing out deletes the local record even when the keyring is locked. Recovery sessions and Scout grants issued by the dashboard stay temporary. In device-only mode the owner unlocks the local library with the password configured in the project environment.

The optional Scout extension receives a separate session bound to its extension ID. The dashboard signs it in automatically when available, and **Settings → Connect Scout** retries the connection. The extension stores the handle in trusted Chrome storage. Signing out revokes access for the browser and its linked Scout session.

## Protections implemented

| Boundary | Protection |
| --- | --- |
| Local API | Approved origins and origin-bound session handles protect private routes. Public account entry points are rate limited. Signed links authorize reads of individual media files. |
| Scout | A separate origin-bound session is issued for each approved Scout extension ID. External messages must come from an approved top-level dashboard. Chrome storage is restricted to trusted extension contexts; content scripts do not receive connection credentials. |
| Media URLs | Read-only signatures cover the exact media path and expire within two hours. They are invalid after an engine restart and grant no general API access. Treat these links as private. |
| Browser | Production scripts are self-hosted with a restrictive CSP. Dashboard embedding is denied. Loading a Studio URL does not launch a native application; normal Library/Studio button clicks still do. |
| Requests | JSON is capped at 2 MiB. Video multipart requests are capped at 501 MiB, voice-reference requests at 21 MiB, with lower file-content limits. Content-Type parameters cannot raise limits. Stalled body reads time out. |
| Resources | At most two expensive requests run concurrently; overflow is rejected after a short admission wait. Uploads have a bounded queue. Request rates, media subprocess CPU/memory/files/logs, download progress and file sizes are bounded. Growth stops near 1 GiB free disk space or a 512 MiB Library database; reads, connection recovery and deletion remain available. |
| Secrets | Saved API/OAuth credentials, PKCE verifiers and resumable-upload URLs are encrypted with Fernet. Linux uses the system Secret Service when available; otherwise a private key lives outside the project. Windows fallback keys are protected with DPAPI. Linux data directories/files use owner-only permissions. `.env`, when used, is made owner-only on POSIX at startup. |
| Media processing | Supported FFmpeg versions are checked against the executable. Normal setup installs pinned FFmpeg/ffprobe 8.1.3 binaries, checks the archive hash/size, extracts only the two executables, and checks installed hashes. Older bundled binaries are not used as a fallback. |
| Linux workers | Bubblewrap exposes runtime code/libraries, selected inputs and output folders. Media decoding and cloning have no network; Scout's download worker needs network but has a restricted filesystem and environment. This is not a sandbox around every library loaded by the engine. |
| Native editor | Concat runs with networking disabled on supported Linux/macOS isolation mechanisms. On Linux, the engine's database/private-key files are hidden and project source is read-only. The GUI retains its file-picker/export permissions; it is not a complete filesystem sandbox. |
| Startup supply chain | Python runtime dependencies are installed from an exact, hash-verified lock with wheels only. JavaScript uses existing lockfiles. Routine startup does not silently upgrade yt-dlp or other packages. Native downloads remain pinned and verified. |
| Logs | A bounded local connection/mutation audit is kept in `data/security/access.db`. It excludes credentials, request bodies and query strings. Normal startup disables URL access logging. |

## Backups and recovery

Back up the entire `data/` folder, including its `security/vault.json` record, plus the system keyring or separate private-key directory. On Linux the fallback directory is `~/.local/share/ShortForge/private-keys/`; on Windows it is under `%LOCALAPPDATA%/ShortForge/private-keys/`. A configured `SHORTFORGE_PRIVATE_KEYS_DIR` must remain outside the Library directory.

A Library/database copy alone does not contain the credential-decryption key. Do not delete or regenerate that key to fix a temporary keyring problem. Unlock the system keyring or restore the original private key. Existing encrypted values are kept if decryption fails. Store backups privately; keep an offline copy to recover from deletion or ransomware. Disk encryption remains useful.

## Free ongoing checks

Run `npm run security:check`, or ask Codex to run it. It checks all three npm projects, installed Python distributions, the available Concat source lockfile, media-tool versions and native network-isolation availability. Only dependency names/versions go to public advisory services; it does not send Library data or credentials. Exit code 1 means findings remain; exit code 2 means a check could not finish.

The Concat 0.2.8 source still has upstream advisories and maintenance warnings. Its latest published native release has not incorporated all source dependency fixes. **Offline isolation mitigates network exposure; it does not patch those dependencies or prove every native code path safe.** The checker intentionally continues to report them.

Update the actual native runtime when a reviewed patched release becomes available, along with its pin and checksums. Refresh `engine/requirements-lock.txt` deliberately and rerun dependency/security and media-quality tests. Optional OCR/voice installers remain explicit setup actions; their packages also need review when changed.

## Deployment and verification limits

Keep the engine on loopback. Use one engine process; the current authorization/media-link lifecycle is not a multi-worker or hosted-server design. Vite is for development only and retains the inline-script allowance needed by its React development tooling. It is not used by normal startup.

Linux is the verified environment. Windows/macOS branches need separate execution checks. Concat is unavailable when offline isolation is unavailable; an affected native binary is not silently launched without that protection. Windows therefore needs a patched/safely isolated native editor before this Concat release can be enabled there. The media installer provides Linux and Windows binaries; other platforms require a supported FFmpeg installation.

This work does not certify the operating system, browser/extensions, downloaded models, live accounts, every dependency feature, or every instruction in third-party native binaries. Do not expose the app publicly on the strength of these local protections.
