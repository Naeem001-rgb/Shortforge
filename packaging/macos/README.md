# ShortForge for macOS

Finder installs `ShortForge.app` in Applications. Open the app to use the existing default browser. The Mac app and Dock menus can reopen the library, choose a previous workspace, or return to the default workspace. Scout opens `shortforge://library` through Launch Services. Each package checks the CPU and the actual minimum system version of its native libraries. These builds require macOS 15 or later.

## Publisher build

On a Mac with Xcode Command Line Tools, use Python 3.15 and the project's Node/npm build tools. The buyer receives the dashboard, CPython, its modules, Concat and FFmpeg in the app. Set the public Supabase project URL and publishable key in the release environment, or use the existing public release settings file. Build one architecture per command.

```sh
python3 packaging/macos/build.py --arch arm64 --release 1
python3 packaging/macos/build.py --arch x86_64 --release 1
```

Set `--web-dist` to the validated desktop web stage to reuse its compiled dashboard. The cache is hash checked. `--work` retains the unpacked bundle and component files for audit. The code validates platform slices, minimum OS versions, and links against the packaged libraries. Each PKG has a SHA-256 inventory. Native builds use Apple's pkgbuild and productbuild. Build revisions increase within each marketing version. For example, marketing version 0.2.0 and release 1 produce Apple bundle build 3.0.1; version 0.3.0 starts at 4.0.1. The package receipt keeps all four numeric components. Local builds without publisher credentials produce unsigned candidates.

For a public release, configure your actual Developer ID Application identity, Developer ID Installer identity, and a notarytool keychain profile on the native signing runner.

```sh
python3 packaging/macos/build.py --arch arm64 --release 1 \
  --application-identity "$SHORTFORGE_MAC_APP_IDENTITY" \
  --installer-identity "$SHORTFORGE_MAC_INSTALLER_IDENTITY" \
  --notary-profile "$SHORTFORGE_MAC_NOTARY_PROFILE"
```

The signing path signs the Mach-O code and nested bundles, records the signed media tools' hashes, signs the outer app and installer, waits for an Accepted notarization, staples the ticket, and verifies the resulting package under Gatekeeper. Use the corresponding Intel build for Intel customers. Publish only the reviewed signed packages and their matching sources.

## Release checks

Run the native acceptance script on a clean, disposable macOS user/runner for each CPU. It uses Apple's Installer, the bundled interpreter, the native editor, a media sample and an isolated local library. The script saves a real Studio edit, stops the app, runs Apple’s Installer again, and cold-opens the same clip through Launch Services. It compares every fixture media hash and the saved timeline hash and reopens the edit using Concat. With one package it verifies a same-release reinstall; provide a previous package as the third argument to verify an increasing version upgrade. Shipping verification requires real Mac execution plus the signed package checks above.

```sh
bash packaging/macos/smoke.sh dist/ShortForge-0.2.0-1-macOS-arm64.pkg arm64
```

Linux can also construct and structurally audit an unsigned Installer archive. Build tools are LLVM clang/ld64.lld, xar, 7-Zip with APFS support and the pinned bomutils mkbom. See `toolchain/README.md`. The cross builder produces a native Mach-O executable from the same Cocoa source, a BOM, a gzip portable cpio payload, the package receipt and the Finder distribution metadata. The archive verifier independently reads the XAR, binary bill of materials and cpio. The outer envelope omits or normalizes builder account names and numeric ownership. The native signing path finishes this normalization before productsign and notarization.

```sh
python3 packaging/macos/verify.py dist/ShortForge-0.2.0-1-macOS-x86_64.pkg x86_64
```
