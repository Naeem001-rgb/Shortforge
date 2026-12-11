"""Windows release invariants that are also testable on the Linux builder."""

from pathlib import Path
import json
import tempfile
import unittest
from xml.etree import ElementTree as ET

from build import verified_stage
from dialogs import export_tables
from msi import author, guid, product_version, tag
from runtime import PINS, ROOT, safe_name


class WindowsInstallerTests(unittest.TestCase):
    def test_release_order_and_identity(self):
        versions = [
            product_version("0.2.0", 1),
            product_version("0.2.0", 2),
            product_version("0.2.1", 1),
        ]
        self.assertEqual(versions, ["0.2.1", "0.2.2", "0.2.257"])
        self.assertEqual(guid("file-ShortForge.exe"), guid("file-shortforge.exe"))
        self.assertNotEqual(
            guid("product-x64-" + versions[0]), guid("product-x64-" + versions[1])
        )
        for release in (0, 256):
            with self.assertRaises(ValueError):
                product_version("0.2.0", release)

    def test_machine_registration_uses_quoted_target_and_standard_actions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = root / "payload"
            p.mkdir()
            (p / "ShortForge.exe").write_bytes(b"test fixture")
            (p / "app").mkdir()
            (p / "app" / "engine.py").write_text("pass")
            data = root / "product.wxs"
            author(p, data, "0.2.0", 1)
            wx = ET.parse(data)
            product = wx.find(tag("Product"))
            self.assertEqual(
                product.find(tag("Package")).get("InstallScope"), "perMachine"
            )
            self.assertFalse(wx.findall(".//" + tag("CustomAction")))
            command = next(
                r
                for r in wx.findall(".//" + tag("RegistryValue"))
                if r.get("Key", "").endswith(r"shell\open\command")
            )
            self.assertEqual(
                (command.get("Root"), command.get("Value")),
                ("HKLM", '"[ShortForgeFolder]ShortForge.exe" "%1"'),
            )
            registered = {
                s.get("Name"): (s.get("Target"), s.get("Arguments", ""))
                for s in wx.findall(".//" + tag("Shortcut"))
            }
            self.assertEqual(
                registered,
                {
                    "ShortForge": ("[ShortForgeFolder]ShortForge.exe", ""),
                    "Open a previous library": (
                        "[ShortForgeFolder]ShortForge.exe",
                        "--choose-library",
                    ),
                    "Open the default library": (
                        "[ShortForgeFolder]ShortForge.exe",
                        "--default-library",
                    ),
                },
            )
            full = wx.findall(".//" + tag("Component"))
            self.assertTrue(
                all(
                    c.find(tag("RegistryValue") + "[@KeyPath='yes']") is not None
                    for c in full
                )
            )
            first_ids = {c.get("Guid") for c in full}
            for c in full:
                if c.find(tag("File")) is not None:
                    self.assertIsNotNone(c.find(tag("CreateFolder")))
                    self.assertTrue(
                        c.find(tag("RegistryValue"))
                        .get("Key")
                        .endswith(r"Install\0.2.1")
                    )
            self.assertEqual(
                product.find(tag("Property") + "[@Id='REINSTALLMODE']").get("Value"),
                "amus",
            )
            owners = [
                c
                for c in wx.findall(".//" + tag("Component"))
                if c.find(tag("Shortcut")) is not None
            ]
            self.assertEqual(len(owners), 3)
            self.assertTrue(all(len(c.findall(tag("Shortcut"))) == 1 for c in owners))
            self.assertTrue(
                all(
                    c.find(tag("RegistryValue")).get("Key", "").endswith(r"Menu\0.2.1")
                    for c in owners
                )
            )
            self.assertTrue(
                any(c.find(tag("CreateFolder")) is not None for c in owners)
            )
            author(p, data, "0.2.0", 2)
            second_full = ET.parse(data).findall(".//" + tag("Component"))
            self.assertFalse(first_ids & {c.get("Guid") for c in second_full})
            newer = [
                c
                for c in ET.parse(data).findall(".//" + tag("Component"))
                if c.find(tag("Shortcut")) is not None
            ]
            self.assertFalse(
                {c.get("Guid") for c in owners} & {c.get("Guid") for c in newer}
            )
            self.assertTrue(
                all(
                    c.get("Win64") == "yes"
                    for c in wx.findall(".//" + tag("Component"))
                )
            )

    def test_reviewed_wheels_and_target_architecture(self):
        lock = (ROOT / "engine/requirements-lock.txt").read_text()
        for item in PINS["wheels"]:
            self.assertIn("--hash=sha256:" + item["sha256"], lock)
            self.assertTrue(item["file"].endswith(("-win_amd64.whl", "-any.whl")))
            self.assertTrue(item["url"].startswith("https://files.pythonhosted.org/"))
        for raw in ("../key", "C:private", "/etc/test", "a\\b"):
            with self.assertRaises(ValueError):
                safe_name(raw)

    def test_full_ui_install_cancel_progress_and_maintenance_are_linked(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shows = export_tables(root)
            self.assertTrue(
                {"SfInstall", "SfMaintain", "SfProgress", "SfComplete"}
                <= {s.get("Dialog") for s in shows}
            )
            rows = (root / "ControlEvent.idt").read_text().splitlines()
            self.assertIn("SfInstall\tInstall\tEndDialog\tReturn\t1\t1", rows)
            self.assertIn("SfMaintain\tRepair\t[REINSTALL]\tALL\t1\t1", rows)
            self.assertIn("SfMaintain\tRemove\t[REMOVE]\tALL\t1\t1", rows)

    def test_private_stage_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            stage = Path(td)
            for name in ("engine", "extension", "licenses", "vendor"):
                (stage / name).mkdir()
            public = {
                "version": "0.2.0",
                "release": 1,
                "format": 1,
                "supabase_url": "https://" + "a" * 20 + ".supabase.co",
                "supabase_publishable_key": "sb_publishable_" + "p" * 20,
            }
            (stage / "desktop-release.json").write_text(json.dumps(public))
            index = stage / "extension/dist/dashboard/index.html"
            index.parent.mkdir(parents=True)
            index.write_text('<html data-shortforge-desktop="1">')
            self.assertEqual(verified_stage(stage), public)
            (stage / "engine" / ".env").write_text("test-only")
            with self.assertRaises(ValueError):
                verified_stage(stage)
