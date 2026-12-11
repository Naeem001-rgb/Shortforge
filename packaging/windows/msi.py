"""Create a standard machine-wide x64 Windows Installer database."""

import hashlib
from pathlib import Path
from uuid import UUID, uuid5
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
WIX = "http://schemas.microsoft.com/wix/2006/wi"
ET.register_namespace("", WIX)
NAMESPACE = UUID("214d137b-0665-4a37-9a2d-5f42725db2fa")
UPGRADE_CODE = "A28F1288-FB67-4720-AC53-92DC8F97D244"


def tag(name):
    return "{" + WIX + "}" + name


def guid(name):
    return str(uuid5(NAMESPACE, name.casefold())).upper()


def ident(prefix, name):
    return prefix + hashlib.sha256(name.casefold().encode()).hexdigest()[:30]


def item(parent, element, **attributes):
    return ET.SubElement(parent, tag(element), attributes)


def product_version(version, release):
    major, minor, patch = map(int, version.split("."))
    if (
        not 0 <= major < 256
        or not 0 <= minor < 256
        or not 0 <= patch < 256
        or not 1 <= release < 256
    ):
        raise ValueError(
            "Windows versions require major, minor and patch below 256 and release between 1 and 255."
        )
    # MSI compares three numeric fields. Reserve the low eight build bits for
    # packaging-only upgrades so releases remain strictly ordered.
    return f"{major}.{minor}.{patch * 256 + release}"


def author(payload, source, version, release):
    ver = product_version(version, release)
    root = ET.Element(tag("Wix"))
    product = item(
        root,
        "Product",
        Id=guid("product-x64-" + ver),
        Name="ShortForge",
        Language="1033",
        Version=ver,
        Manufacturer="ShortForge",
        UpgradeCode=UPGRADE_CODE,
    )
    item(
        product,
        "Package",
        Id="*",
        InstallerVersion="500",
        Compressed="yes",
        InstallScope="perMachine",
        Description="ShortForge video library and editor",
    )
    item(product, "Media", Id="1", Cabinet="shortforge.cab", EmbedCab="yes")
    item(
        product,
        "MajorUpgrade",
        DowngradeErrorMessage="A newer version of ShortForge is already installed.",
    )
    item(product, "Property", Id="ARPPRODUCTICON", Value="ShortForge.ico")
    item(
        product,
        "Property",
        Id="ARPURLINFOABOUT",
        Value="https://github.com/Naeem001-rgb/Shortforge",
    )
    item(product, "Property", Id="MSIRESTARTMANAGERCONTROL", Value="DisableShutdown")
    item(product, "Icon", Id="ShortForge.ico", SourceFile="ShortForge.ico")
    windows_major = item(product, "Property", Id="SF_WINDOWS_MAJOR")
    item(
        windows_major,
        "RegistrySearch",
        Id="WindowsMajorVersion",
        Root="HKLM",
        Key=r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
        Name="CurrentMajorVersionNumber",
        Type="raw",
        Win64="yes",
    )
    item(
        product,
        "Condition",
        Message="This installer requires 64-bit Windows 10 or Windows 11.",
    ).text = 'Installed OR (VersionNT64 AND SF_WINDOWS_MAJOR = "#10")'
    target = item(product, "Directory", Id="TARGETDIR", Name="SourceDir")
    programs = item(target, "Directory", Id="ProgramFiles64Folder")
    install = item(programs, "Directory", Id="ShortForgeFolder", Name="ShortForge")
    menu = item(target, "Directory", Id="ProgramMenuFolder")
    group = item(menu, "Directory", Id="ShortForgeMenu", Name="ShortForge")
    feature = item(
        product, "Feature", Id="Core", Title="ShortForge", Level="1", Absent="disallow"
    )
    # The application tree is private and replaced in full during an upgrade.
    # CostFinalize runs before the older product is removed. Stable key files
    # from that product would otherwise satisfy a component of the new product
    # at costing time, even though its uninstall subsequently removes them.
    item(product, "Property", Id="REINSTALLMODE", Value="amus")
    release_keys = rf"Software\ShortForge\Desktop\Install\{ver}"
    directories = {Path(): install}
    groups = {}
    paths = set()
    for path in sorted(payload.rglob("*")):
        rel = path.relative_to(payload)
        key = rel.as_posix().casefold()
        if key in paths or path.is_symlink():
            raise ValueError("Invalid or duplicate Windows payload path: " + str(rel))
        paths.add(key)
        parent = directories[rel.parent]
        if path.is_dir():
            directories[rel] = item(
                parent, "Directory", Id=ident("D", key), Name=path.name
            )
            continue
        if rel.parent not in groups:
            directory_key = rel.parent.as_posix().casefold()
            component_id = ident("C", "directory/" + directory_key)
            child = item(
                parent,
                "Component",
                Id=component_id,
                Guid=guid(f"payload/{ver}/{directory_key}"),
                Win64="yes",
            )
            item(
                child,
                "RegistryValue",
                Root="HKLM",
                Key=release_keys,
                Name=component_id,
                Value="1",
                Type="integer",
                KeyPath="yes",
            )
            item(child, "CreateFolder")
            item(feature, "ComponentRef", Id=component_id)
            groups[rel.parent] = child
        file_id = "ShortForgeLauncher" if key == "shortforge.exe" else ident("F", key)
        item(
            groups[rel.parent],
            "File",
            Id=file_id,
            Name=path.name,
            Source=(Path(payload.name) / rel).as_posix(),
        )
    if "shortforge.exe" not in paths:
        raise ValueError("Desktop executable is missing")
    shell = item(
        install,
        "Component",
        Id="DesktopRegistration",
        Guid=guid("desktop-registry/" + ver),
        Win64="yes",
    )
    item(
        shell,
        "RegistryValue",
        Root="HKLM",
        Key=release_keys,
        Name="Protocol",
        Value="1",
        Type="integer",
        KeyPath="yes",
    )
    registry = [
        ("Software\\ShortForge\\Desktop", "InstallDir", "[ShortForgeFolder]"),
        ("Software\\Classes\\shortforge", None, "URL:ShortForge Library"),
        ("Software\\Classes\\shortforge", "URL Protocol", ""),
        (
            "Software\\Classes\\shortforge\\DefaultIcon",
            None,
            '"[ShortForgeFolder]ShortForge.exe",0',
        ),
        (
            "Software\\Classes\\shortforge\\shell\\open\\command",
            None,
            '"[ShortForgeFolder]ShortForge.exe" "%1"',
        ),
    ]
    for key, name, value in registry:
        attrs = {"Root": "HKLM", "Key": key, "Type": "string", "Value": value}
        if name is not None:
            attrs["Name"] = name
        item(shell, "RegistryValue", **attrs)
    item(feature, "ComponentRef", Id="DesktopRegistration")
    # A major upgrade costs the new package while the old link and registry
    # key can still be present, then removes that old product inside rollback.
    # Give each new link its own absent key path. Explicitly recreate the
    # all-users folder after old-product removal before CreateShortcuts runs.
    for shortcut_id, name, description, action in (
        (
            "OpenLibraryShortcut",
            "ShortForge",
            "Open your library and editing studio",
            "",
        ),
        (
            "ChooseLibraryShortcut",
            "Open a previous library",
            "Choose a previous ShortForge project or library",
            "--choose-library",
        ),
        (
            "DefaultLibraryShortcut",
            "Open the default library",
            "Open your default ShortForge workspace",
            "--default-library",
        ),
    ):
        component_id = "C" + shortcut_id
        component = item(
            group,
            "Component",
            Id=component_id,
            Guid=guid(f"start-menu/{ver}/{shortcut_id}"),
            Win64="yes",
        )
        if not action:
            item(component, "CreateFolder")
            item(component, "RemoveFolder", Id="RemoveShortForgeMenu", On="uninstall")
        item(
            component,
            "Shortcut",
            Id=shortcut_id,
            Name=name,
            Description=description,
            Target="[ShortForgeFolder]ShortForge.exe",
            WorkingDirectory="ShortForgeFolder",
            Icon="ShortForge.ico",
            **({"Arguments": action} if action else {}),
        )
        item(
            component,
            "RegistryValue",
            Root="HKLM",
            Key=rf"Software\ShortForge\Desktop\Menu\{ver}",
            Name=shortcut_id,
            Type="integer",
            Value="1",
            KeyPath="yes",
        )
        item(feature, "ComponentRef", Id=component_id)
    item(product, "Property", Id="DefaultUIFont", Value="WixUI_Font_Normal")
    item(product, "Property", Id="REBOOT", Value="ReallySuppress")
    ET.indent(root)
    ET.ElementTree(root).write(source, encoding="utf-8", xml_declaration=True)
    return guid("product-x64-" + ver)
