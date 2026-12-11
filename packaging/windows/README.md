# Windows desktop installer

The Windows 10/11 x64 MSI installs ShortForge for everyone on the PC under **Program Files → ShortForge**. Open the MSI and select **Install**, then select **ShortForge** in Start. Installation requires an administrator once. Normal startup runs as the signed-in Windows user. Scout’s Library button uses Windows’ registered `shortforge://library` link.

The package includes the dashboard, embedded 64-bit CPython, its application dependencies, Concat and both FFmpeg tools. Users can install a newer MSI over the existing version. Windows Installer tracks the program files, Start menu entry and protocol registration. Personal libraries, exports and editing projects live in the user's workspace. Uninstall from **Settings → Apps → Installed apps**.

## Produce a release

Tested Linux build environment: Fedora 45 x86_64 with Python 3, msitools, mingw64-gcc and mingw64-binutils. The common frontend stage requires its normal Node/npm build environment. The Windows package builder uses native Linux tools; the target interpreter and upstream Windows application are never executed to create the MSI.

```sh
python3 packaging/portable_stage.py --destination /tmp/shortforge-app --settings /secure/location/public-project.env --release 1
python3 packaging/windows/build.py --stage /tmp/shortforge-app --output dist/windows
```

The output is `ShortForge-VERSION-RELEASE-Windows-x64.msi` and its SHA-256 file. The application stage takes only the public Supabase project settings and optional published Scout ID. Wheel files are verified against both the Windows lock and the reviewed engine dependency lock. The embedded interpreter digest is published with the Python release. The Windows Concat MSI checksum comes from the official release’s `SHA256SUMS`, and FFmpeg is pinned to a retained month-end release. The original editor files are extracted from the upstream MSI. Keep the Windows input caches for repeatable releases.

Increment the packaging release when changing an installer with the same application version. Windows Installer compares a three-field product version; the builder encodes the source patch and release together in the third field. The upgrade code is stable. Each package owns its program files through release-specific components with registry key paths. Windows Installer removes the previous release inside its transaction, recreates the program and menu folders, and recopies the entire private payload. A downgrade check protects newer installations. Program resources are installed through standard Windows Installer actions. The runtime enforces the Windows Studio containment policy when the editor opens.

## Signing and public distribution

For a public consumer release, sign with the publisher's existing Authenticode identity. The optional signing step signs the native desktop executable first, then the finished MSI, verifies each and requests an RFC 3161 timestamp. It requires `osslsigncode`.

```sh
python3 packaging/windows/build.py --stage /tmp/shortforge-app --output dist/windows \
  --sign-pfx /protected/publisher.pfx --password-file /protected/signing-password \
  --timestamp-url https://your-signing-provider.example/timestamp
```

An internal build without signing remains unsigned and can trigger Windows publisher warnings. A hardware or managed signing service can use its supported equivalent before release. The source distribution and third-party notices must also cover the exact Windows binaries and their actual linked dependencies. The Linux source bundle covers shared projects and revisions; Windows-specific prebuilt inputs and Microsoft redistributable rights require their own publisher review.

## Native acceptance

On a clean, disposable Windows x64 test machine, run an elevated PowerShell:

```powershell
.\packaging\windows\acceptance.ps1 -Installer C:\artifacts\ShortForge-current.msi -PreviousInstaller C:\artifacts\ShortForge-previous.msi -OpenStudio -StandardUser
```

The test installs the previous release when supplied, saves generated footage in an isolated local workspace, checks machine-wide menu and URI registration, upgrades, restarts the engine, checks the original bytes and uninstalls. `-OpenStudio` also opens the clip in the native contained editor. The test deliberately keeps its logs and synthetic workspace for inspection. A separate Wine prefix can check MSI database operations and the embedded Windows Python without a Windows VM; use actual Windows for the OS security and graphical Studio release gate.

With `-StandardUser`, the machine-wide test also creates a temporary ordinary Windows account and loads its own profile. The account uses the real registered `shortforge://library` link to start a stopped application, saves generated footage locally, stops its own verified engine and opens the same footage again through the link. The check compares the listener's OS owner, installed executable, desktop identity, default workspace and on-disk file owner. Its report includes the logon session and Explorer availability for diagnosing hosted runners. The test cleans up its own account, task (when needed) and profile. It leaves browser policies and remote services alone.
