The Fedora validation builder compiles the same Objective-C source used by Xcode. CocoaInterfaces declares the public selectors the app calls. The generated text stubs specify the Apple system frameworks to load and exported symbols needed by the linker. The installed program loads AppKit, Foundation, the Objective-C runtime and libSystem from macOS. No Apple SDK or system framework is included in a package.

## Fedora builder tools

Install `clang lld xar 7zip gcc-c++ make python3.15` on the release builder. Obtain bomutils at commit `c247002e2f49878bab32dd0fcf805810ae0992cb` using the archive URL and SHA-256 in `../runtime-pins.json`. Run `make` in its extracted source directory and add its `build/bin` to PATH. The builder feeds a complete manifest to `mkbom -i`, including hidden library directories. The independent verifier walks the binary BOM tree and compares every recorded path with the cpio payload.

Use a disk-backed workspace and cache. Each expanded bundle occupies several hundred MiB. The cross builder is a publisher tool; installed Macs use Apple's Installer and macOS system frameworks.
