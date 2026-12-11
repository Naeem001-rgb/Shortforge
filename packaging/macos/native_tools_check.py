"""Qualify the publisher's native Apple-tools path on a disposable Mac."""

import argparse
import json
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import tempfile
from xml.etree import ElementTree as ET

from package_format import IDENTIFIER, write_package
from toolchain.link import compile_launcher
from xar_owners import require_clean_owners


def main(app, arch):
    if platform.system() != "Darwin" or platform.machine() != arch:
        raise RuntimeError("Use a native Mac of the selected architecture.")
    actual = app / "Contents"
    info = plistlib.loads((actual / "Info.plist").read_bytes())
    release = json.loads(
        (actual / "Resources/shortforge/desktop-release.json").read_text()
    )
    version = f"{release['version']}.{release['release']}"
    with tempfile.TemporaryDirectory(prefix="shortforge-native-pkg-") as directory:
        work = Path(directory)
        contents = work / "root/ShortForge.app/Contents"
        executable = contents / "MacOS/ShortForge"
        executable.parent.mkdir(parents=True)
        resources = contents / "Resources"
        resources.mkdir()
        shutil.copy2(actual / "Info.plist", contents / "Info.plist")
        shutil.copy2(
            actual / "Resources/ShortForge.icns", resources / "ShortForge.icns"
        )
        (resources / ".receipt-fixture").write_text(
            "Verify Apple's native BOM also records hidden dependencies."
        )
        compile_launcher(executable, arch, "12.0", work)
        subprocess.run(["/usr/bin/lipo", executable, "-verify_arch", arch], check=True)
        destination = work / "native-tools-test.pkg"
        write_package(
            work / "root",
            destination,
            arch,
            version,
            info["LSMinimumSystemVersion"],
            work,
        )
        require_clean_owners(destination)
        subprocess.run(
            ["/usr/sbin/installer", "-pkginfo", "-pkg", destination, "-target", "/"],
            check=True,
        )
        expanded = work / "expanded"
        subprocess.run(
            ["/usr/sbin/pkgutil", "--expand", destination, expanded], check=True
        )
        component = expanded / "ShortForge.pkg"
        if component.is_file():
            unpacked = work / "component"
            subprocess.run(
                ["/usr/sbin/pkgutil", "--expand", component, unpacked], check=True
            )
            component = unpacked
        receipt = ET.parse(component / "PackageInfo").getroot()
        if receipt.get("identifier") != IDENTIFIER or receipt.get("version") != version:
            raise ValueError("Apple component receipt does not match the release")
        recorded = subprocess.check_output(
            ["/usr/bin/lsbom", "-s", component / "Bom"], text=True
        ).splitlines()
        names = {name.removeprefix("./") for name in recorded}
        if (
            not {
                "ShortForge.app/Contents/MacOS/ShortForge",
                "ShortForge.app/Contents/Resources/.receipt-fixture",
            }
            <= names
        ):
            raise ValueError("Apple's BOM does not include the complete fixture")
        print(
            "Verified the native Xcode launcher, pkgbuild, productbuild, normalized XAR, Apple component receipt and hidden-file BOM. The audit package was not installed."
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("arch", choices=("arm64", "x86_64"))
    args = parser.parse_args()
    main(args.app, args.arch)
