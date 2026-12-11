# Fedora desktop release

The customer installs the Fedora 45 x86_64 RPM by opening it in Software and selecting **Install**. ShortForge appears in the application menu. The optional Scout extension opens the same library. Fedora installs the system runtime dependencies as part of the transaction.

## Build a release

On a Fedora 45 x86_64 build machine, install the release tooling once.

```sh
sudo dnf install rpm-build python3 python3-pip nodejs npm appstream desktop-file-utils ImageMagick binutils git
```

From the checkout, supply the **public** Supabase project URL and publishable key for the distribution. The builder accepts environment variables or the two matching entries in a settings file. It copies these public fields into a newly constructed release descriptor. A valid optional `SHORTFORGE_SCOUT_EXTENSION_ID` selects the extension’s published Chrome Web Store identity.

```sh
python3 packaging/fedora/build.py --settings /path/to/release-settings.env --release 1
```

The builder runs the locked frontend builds in a temporary checkout. It installs hash-locked Python wheels in the package’s private runtime and validates the native downloads against their release hashes. Release staging uses the output filesystem. Allow at least 4 GiB of free build space. The default download cache is under `~/.cache/shortforge-release`.

The release files in `dist/` include:

- `shortforge-VERSION-RELEASE.fc45.x86_64.rpm` for installation in Fedora Software.
- `ShortForge-Scout-VERSION.zip` for the owner’s Chrome Web Store developer account. Its manifest is at the archive root. The archive includes the extension, icons and frontend notices. Signing into the publisher account, supplying the listing/privacy disclosures and submitting the ZIP are separate publication steps.
- `shortforge-VERSION-third-party-sources.tar` with native upstream sources, dependency revisions, build recipes and license information. Keep source and dependency downloads available alongside the corresponding binary distribution.
- `shortforge-VERSION-RELEASE.fc45.x86_64.sha256` with artifact digests.

The RPM contains the built app, dashboard, verified FFmpeg tools and Concat editor. Workspaces live in the user's data directory. An RPM upgrade replaces program resources via the normal Fedora transaction.

## Signing and upgrades

For a public channel, use the publisher’s existing OpenPGP signing identity. Supply a full signing-key fingerprint on a builder with GnuPG and `rpm-sign` installed:

```sh
python3 packaging/fedora/build.py --settings /path/to/release-settings.env --release 2 --sign-with FINGERPRINT
```

The signed path verifies the RPM against the selected public key in a disposable keyring. Publish the RPM, sources, checksum inventory and public verification key through the owner’s distribution channel. A registered Fedora repository can deliver later updates in Software. A standalone release also upgrades when the customer opens the newer RPM. Increase the RPM release number for rebuilds of the same application version. Increase the Scout manifest version before submitting a new extension update.

Local builds omit the signing option and remain unsigned. Fedora's default local-package policy permits installing a local RPM. An organization that enforces publisher signatures needs the signed channel and its trusted public key.

## Reproducibility

The release descriptor includes the RPM release integer so an app can recognize a packaging-only upgrade. The OS command preserves a stable user-facing symlink when recording the start-at-login command. It follows the link to locate the installed application files.

`SOURCE_DATE_EPOCH` controls the RPM build time, package file timestamps, ZIP timestamps and source archive metadata. The default is January 1, 2026 UTC. The builder clears local account names, user/group IDs, access times and PAX attributes from source TARs, and clears original gzip filenames and timestamps. Executable permissions are preserved. `SOURCE-CHECKSUMS.json` records both the upstream download hashes and the hashes of the normalized sources shipped in the archive.

## Publisher source mirror

The bundled source TAR includes Concat, both FFmpeg revisions and build recipes, and the exact x264, x265 and libvpx revisions used by the two builds. It also contains `SOURCE-INVENTORY.json` with the Cargo checksums, upstream source-cache keys and additional native build inputs. **The bundled TAR covers part of the corresponding source.** Public redistribution needs continued access to the rest of the source used to build the shipped binaries.

On the publisher’s build machine, verify the release checksum and unpack the source TAR. Use its `native_sources.py` and `source_archives.py` together; keep the original source TAR for the commands below. Use a private staging mirror until the following checks pass.

1. Run `python3 native_sources.py fetch-crates RELEASE-SOURCES.tar MIRROR`. This fetches the crate sources listed in Concat’s lock and checks each archive against its locked SHA-256.
2. Extract each of `ffmpeg-build-scripts.tar.gz` and `concat-ffmpeg-build-scripts.tar.gz` into its own clean build directory. From each verified upstream checkout, run its supplied `bash download.sh` in a disposable Linux build environment with Docker and access to the upstream build image. It captures the source checkouts and extra submodule commands specified by that exact recipe revision. Then run `python3 native_sources.py import-ffmpeg RELEASE-SOURCES.tar MIRROR --variant ffmpeg --from-cache /path/to/first/.cache/downloads` and repeat with `--variant concat-ffmpeg` for the second cache. The importer checks for every source cache named by the pinned upstream download recipes and normalizes the archived filesystem metadata.
3. Reconcile the source mirror against the native Linux release build and its third-party notices. Capture the actual source and nested dependencies behind prebuilt ONNX Runtime, sherpa-onnx and Skia inputs, plus any other inputs fetched during compilation. Store these in the mirror. Supply JSON entries under their keys from `SOURCE-INVENTORY.json`, with `file` set to the relative source archive path, `revision` to its reviewed upstream revision and `sha256` to the verified archive digest. Additional reviewed archives can be included in the same mapping.
4. Run `python3 native_sources.py record RELEASE-SOURCES.tar MIRROR --supplements reviewed-native-sources.json`, then run the same command with `verify` against the copy at the distribution location. The receipt binds the mirrored files to this release’s source TAR. Upstream cache names identify recipe commands; the receipt records the hashes of their actual captured bytes.
5. Publish directions and equivalent source access beside the binaries, and retain the corresponding versioned mirror while distributing them. The publisher remains responsible for availability, binary/source correspondence and any additional license obligations. A local package build or a successful inventory check alone cannot establish all three.
