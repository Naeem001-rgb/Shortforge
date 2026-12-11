"""Import the installer's native Windows Installer UI into a wixl-built database.

wixl's UI extension varies by distribution. These standard IDT tables are
understood by both Windows Installer and the cross-platform msitools tools.
"""

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import subprocess
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
P = "{http://schemas.microsoft.com/wix/2006/wi}"

TABLES = {
    "Dialog": (
        "Dialog HCentering VCentering Width Height Attributes Title Control_First Control_Default Control_Cancel",
        "s72 i2 i2 i2 i2 I4 L128 s50 S50 S50",
        "Dialog",
    ),
    "Control": (
        "Dialog_ Control Type X Y Width Height Attributes Property Text Control_Next Help",
        "s72 s50 s20 i2 i2 i2 i2 I4 S72 L0 S50 L50",
        "Dialog_ Control",
    ),
    "ControlEvent": (
        "Dialog_ Control_ Event Argument Condition Ordering",
        "s72 s50 s50 s255 S255 I2",
        "Dialog_ Control_ Event Argument Condition",
    ),
    "EventMapping": (
        "Dialog_ Control_ Event Attribute",
        "s72 s50 s50 s50",
        "Dialog_ Control_ Event",
    ),
    "TextStyle": (
        "TextStyle FaceName Size Color StyleBits",
        "s72 s32 i2 I4 I2",
        "TextStyle",
    ),
}


def export_tables(work):
    tree = ET.parse(HERE / "ui.xml")
    rows = {name: [] for name in TABLES}
    for font in tree.findall(P + "TextStyle"):
        rows["TextStyle"].append(
            (
                font.get("Id"),
                font.get("FaceName"),
                font.get("Size"),
                "",
                1 if font.get("Bold") == "yes" else 0,
            )
        )
    for dialog in tree.findall(P + "Dialog"):
        ident = dialog.get("Id")
        controls = dialog.findall(P + "Control")
        buttons = [c.get("Id") for c in controls if c.get("Type") == "PushButton"]
        default = next((c.get("Id") for c in controls if c.get("Default") == "yes"), "")
        cancel = next((c.get("Id") for c in controls if c.get("Cancel") == "yes"), "")
        flags = 5 if dialog.get("Modeless") == "yes" else 7
        if dialog.get("KeepModeless") == "yes":
            flags |= 16
        rows["Dialog"].append(
            (
                ident,
                50,
                50,
                dialog.get("Width"),
                dialog.get("Height"),
                flags,
                dialog.get("Title"),
                buttons[0],
                default,
                cancel,
            )
        )
        for control in controls:
            name = control.get("Id")
            kind = control.get("Type")
            flags = 3
            if control.get("ElevationShield") == "yes":
                flags |= 0x00800000
            if control.get("Sunken") == "yes":
                flags |= 4
            if control.get("Transparent") == "yes":
                flags |= 0x00010000
            if control.get("ProgressBlocks") == "yes":
                flags |= 0x00010000
            next_id = (
                buttons[(buttons.index(name) + 1) % len(buttons)]
                if name in buttons
                else ""
            )
            rows["Control"].append(
                (
                    ident,
                    name,
                    kind,
                    control.get("X"),
                    control.get("Y"),
                    control.get("Width"),
                    control.get("Height"),
                    flags,
                    control.get("Property", ""),
                    control.get("Text", ""),
                    next_id,
                    "",
                )
            )
            for pub in control.findall(P + "Publish"):
                event = pub.get("Event") or "[" + pub.get("Property") + "]"
                rows["ControlEvent"].append(
                    (
                        ident,
                        name,
                        event,
                        pub.get("Value"),
                        pub.get("Condition", "1"),
                        pub.get("Order", "1"),
                    )
                )
            for sub in control.findall(P + "Subscribe"):
                rows["EventMapping"].append(
                    (ident, name, sub.get("Event"), sub.get("Attribute"))
                )
    for name, records in rows.items():
        cols, types, keys = TABLES[name]
        table = [cols.split(), types.split(), [name] + keys.split(), *records]
        (work / (name + ".idt")).write_bytes(
            "".join("\t".join(map(str, row)) + "\r\n" for row in table).encode("ascii")
        )
    return tree.findall(P + "InstallUISequence/" + P + "Show")


def summary_metadata(msi, work, epoch, package_code):
    from msi import guid

    date = datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y/%m/%d %H:%M:%S")
    values = {"9": "{" + guid(package_code) + "}", "12": date, "13": date}
    lines = (
        subprocess.check_output(["msiinfo", "export", msi, "_SummaryInformation"])
        .decode()
        .splitlines()
    )
    out = []
    for line in lines:
        key, _, _ = line.partition("\t")
        out.append(key + "\t" + values[key] if key in values else line)
    path = work / "_SummaryInformation.idt"
    path.write_bytes(("\r\n".join(out) + "\r\n").encode("ascii"))
    return path


def install_tables(msi, work, epoch=1767225600):
    shows = export_tables(work)
    existing = (
        subprocess.check_output(["msiinfo", "export", msi, "InstallUISequence"])
        .decode()
        .splitlines()
    )
    for show in shows:
        sequence = -1 if show.get("OnExit") == "success" else int(show.get("Sequence"))
        existing.append(
            "\t".join((show.get("Dialog"), show.get("Condition", "1"), str(sequence)))
        )
    (work / "InstallUISequence.idt").write_bytes(
        ("\r\n".join(existing) + "\r\n").encode("ascii")
    )
    command = ["msibuild", str(msi)]
    for table in [*TABLES, "InstallUISequence"]:
        command.extend(["-i", str(work / (table + ".idt"))])
    # Keep removal inside the transaction so rollback can restore the old product.
    command.extend(
        [
            "-q",
            "UPDATE `InstallExecuteSequence` SET `Sequence` = 1501 WHERE `Action` = 'RemoveExistingProducts'",
        ]
    )
    metadata = summary_metadata(msi, work, epoch, "provisional-package-code")
    command.extend(["-i", str(metadata)])
    env = {**os.environ, "TZ": "UTC", "LC_ALL": "C"}
    subprocess.run(command, check=True, env=env)
    # MSI package codes identify the exact database, including the cabinet and
    # UI. Derive it from the entire normalized package before signing.
    with msi.open("rb") as f:
        identity = hashlib.file_digest(f, "sha256").hexdigest()
    metadata = summary_metadata(msi, work, epoch, identity)
    subprocess.run(["msibuild", msi, "-i", metadata], check=True, env=env)
