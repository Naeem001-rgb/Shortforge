"""Compile the Finder executable natively or from Linux with LLVM's Mach-O linker."""

from pathlib import Path
import platform
import shutil
import subprocess

HERE = Path(__file__).resolve().parent


def compile_launcher(target, arch, minimum, scratch):
    source = HERE.parent / "ShortForge.m"
    if platform.system() == "Darwin":
        subprocess.run(
            [
                "xcrun",
                "clang",
                "-arch",
                arch,
                "-Os",
                "-fobjc-arc",
                "-fobjc-arc-exceptions",
                f"-mmacosx-version-min={minimum}",
                source,
                "-framework",
                "AppKit",
                "-framework",
                "Foundation",
                "-o",
                target,
            ],
            check=True,
        )
        return
    cc = shutil.which("clang")
    ld = shutil.which("ld64.lld")
    if not cc or not ld:
        raise RuntimeError("The cross builder needs clang and ld64.lld.")
    triple = f"{arch}-apple-macos{minimum}"
    obj = scratch / "launcher.o"
    subprocess.run(
        [
            cc,
            "-target",
            triple,
            "-Os",
            "-fobjc-arc",
            "-fobjc-arc-exceptions",
            "-Wno-objc-root-class",
            "-Wno-objc-method-access",
            "-c",
            source,
            "-o",
            obj,
        ],
        check=True,
    )
    libraries = {
        "AppKit": (
            "/System/Library/Frameworks/AppKit.framework/Versions/C/AppKit",
            [
                "_OBJC_CLASS_$_" + c
                for c in ("NSAlert", "NSApplication", "NSMenu", "NSMenuItem")
            ],
        ),
        "Foundation": (
            "/System/Library/Frameworks/Foundation.framework/Versions/C/Foundation",
            [
                "_OBJC_CLASS_$_" + c
                for c in (
                    "NSArray",
                    "NSBundle",
                    "NSError",
                    "NSObject",
                    "NSString",
                    "NSTask",
                    "NSURL",
                )
            ]
            + ["_OBJC_METACLASS_$_NSObject", "___CFConstantStringClassReference"],
        ),
        "objc": (
            "/usr/lib/libobjc.A.dylib",
            [
                "__objc_empty_cache",
                "_objc_alloc",
                "_objc_alloc_init",
                "_objc_autoreleasePoolPush",
                "_objc_autoreleasePoolPop",
                "_objc_autoreleaseReturnValue",
                "_objc_release",
                "_objc_retain",
                "_objc_retainAutorelease",
                "_objc_retainAutoreleaseReturnValue",
                "_objc_retainAutoreleasedReturnValue",
                "_objc_claimAutoreleasedReturnValue",
                "_objc_unsafeClaimAutoreleasedReturnValue",
                "_objc_retainBlock",
                "_objc_storeStrong",
                "_objc_msgSend",
                "___objc_personality_v0",
            ],
        ),
        "System": (
            "/usr/lib/libSystem.B.dylib",
            [
                "_setenv",
                "_strncmp",
                "_strcmp",
                "___stack_chk_guard",
                "___stack_chk_fail",
                "dyld_stub_binder",
                "__Unwind_Resume",
            ],
        ),
    }
    for name, (install, symbols) in libraries.items():
        import json

        data = f"--- !tapi-tbd\ntbd-version: 4\ntargets: [ {arch}-macos ]\ninstall-name: '{install}'\ncurrent-version: 1.0\ncompatibility-version: 1.0\nexports:\n  - targets: [ {arch}-macos ]\n    symbols: {json.dumps(symbols)}\n...\n"
        (scratch / f"lib{name}.tbd").write_text(data)
    subprocess.run(
        [
            ld,
            "-arch",
            arch,
            "-platform_version",
            "macos",
            minimum,
            minimum,
            "-adhoc_codesign",
            "-pie",
            "-L",
            scratch,
            obj,
            "-lAppKit",
            "-lFoundation",
            "-lobjc",
            "-lSystem",
            "-o",
            target,
        ],
        check=True,
    )
