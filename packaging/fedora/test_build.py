"""Release-default isolation checks; no provider or signing service is used."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from build import configuration


class PublicDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "settings"
        self.url = "https://" + "a" * 20 + ".supabase.co"
        self.public = "sb_publishable_" + "p" * 24
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.file.write_text(
            f"SUPABASE_URL={self.url}\nSUPABASE_PUBLISHABLE_KEY={self.public}\n"
            "YOUTUBE_CLIENT_SECRET=private-fixture\nSHORTFORGE_LOCAL_PASSWORD=private-fixture\n"
        )

    def test_descriptor_contains_only_public_fields(self):
        values = configuration(self.file, 2)
        self.assertEqual(
            set(values),
            {
                "format",
                "version",
                "release",
                "supabase_url",
                "supabase_publishable_key",
            },
        )
        self.assertNotIn("private-fixture", json.dumps(values))
        self.assertEqual(values["supabase_url"], self.url)
        self.assertEqual(values["supabase_publishable_key"], self.public)

    def test_reject_private_key_or_unrelated_origin(self):
        for field, value in (
            ("SUPABASE_PUBLISHABLE_KEY", "sb_secret_" + "s" * 24),
            ("SUPABASE_URL", "https://example.test/"),
        ):
            with self.subTest(field=field), patch.dict(os.environ, {field: value}):
                with self.assertRaises(ValueError):
                    configuration(self.file, 2)

    def test_optional_store_identity_is_validated(self):
        with patch.dict(os.environ, {"SHORTFORGE_SCOUT_EXTENSION_ID": "p" * 32}):
            self.assertEqual(
                configuration(self.file, 2)["scout_extension_id"], "p" * 32
            )
        with patch.dict(os.environ, {"SHORTFORGE_SCOUT_EXTENSION_ID": "wrong"}):
            with self.assertRaises(ValueError):
                configuration(self.file, 2)


class ReleaseMetadataTests(unittest.TestCase):
    def test_packaging_only_rebuild_changes_runtime_revision(self):
        import hashlib

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {}, clear=True),
        ):
            p = Path(td) / "settings"
            p.write_text(
                "SUPABASE_URL=https://"
                + ("b" * 20)
                + ".supabase.co\nSUPABASE_PUBLISHABLE_KEY=sb_publishable_"
                + ("p" * 20)
            )
            one, two = (configuration(p, n) for n in (1, 2))
            self.assertEqual(one["version"], two["version"])
            self.assertEqual((one["release"], two["release"]), (1, 2))
            self.assertNotEqual(
                hashlib.sha256(json.dumps(one).encode()).digest(),
                hashlib.sha256(json.dumps(two).encode()).digest(),
            )

    def test_stable_invocation_path_and_isolated_interpreter(self):
        import shutil
        import subprocess
        from build import HERE

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "versions/first/bin/shortforge"
            target.parent.mkdir(parents=True)
            shutil.copy2(HERE / "shortforge", target)
            called = root / "bin/shortforge"
            called.parent.mkdir()
            called.symlink_to(target)
            interpreter = target.parent.parent / "libexec/shortforge/.venv/bin/python"
            interpreter.parent.mkdir(parents=True)
            interpreter.write_text(
                '#!/bin/sh\nprintf "%s\\n" "$SHORTFORGE_DESKTOP_EXECUTABLE" "$PWD" "$@"\n'
            )
            interpreter.chmod(0o755)
            result = subprocess.check_output(
                [called, "shortforge://library"], text=True, cwd=td
            )
            self.assertEqual(
                result.splitlines(),
                [
                    str(called),
                    str(interpreter.parents[2]),
                    "-IB",
                    "-m",
                    "engine.desktop",
                    "shortforge://library",
                ],
            )

    def test_desktop_marker_and_store_id_are_limited_to_release_copy(self):
        from build import stamp_dashboard

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "index.html"
            original = '<!doctype html>\n<html lang="en">hello</html>'
            p.write_text(original)
            stamp_dashboard(p, {})
            self.assertIn('data-shortforge-desktop="1"', p.read_text())
            self.assertNotIn("data-shortforge-scout-id", p.read_text())
            p.write_text(original)
            stamp_dashboard(p, {"scout_extension_id": "p" * 32})
            self.assertIn('data-shortforge-scout-id="' + "p" * 32 + '"', p.read_text())

    def test_nested_source_archives_have_stable_private_metadata(self):
        import gzip
        import io
        import tarfile
        from build import normalize_source_archive

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for n in (1, 2):
                source, output = root / f"{n}.tar.gz", root / f"normalized-{n}.tar.gz"
                with tarfile.open(source, "w:gz") as a:
                    m = tarfile.TarInfo("upstream/src/file.c")
                    m.size = 1
                    m.mode = 0o600 if n == 1 else 0o640
                    m.uid = m.gid = 1234 + n
                    m.mtime = n
                    m.uname = m.gname = f"builder-{n}"
                    m.pax_headers = {"atime": str(n), "ctime": str(n)}
                    a.addfile(m, io.BytesIO(b"a"))
                normalize_source_archive(source, output, 1720000000)
                with tarfile.open(output) as normalized:
                    member = normalized.getmembers()[0]
                    self.assertEqual(
                        (
                            member.uid,
                            member.gid,
                            member.uname,
                            member.gname,
                            member.mode,
                            member.mtime,
                        ),
                        (0, 0, "", "", 0o644, 1720000000),
                    )
                    self.assertEqual(member.pax_headers, {})
                self.assertEqual(
                    int.from_bytes(output.read_bytes()[4:8], "little"), 1720000000
                )
                self.assertNotIn(b"builder-", gzip.decompress(output.read_bytes()))
            self.assertEqual(
                (root / "normalized-1.tar.gz").read_bytes(),
                (root / "normalized-2.tar.gz").read_bytes(),
            )


class SourceMirrorTests(unittest.TestCase):
    def test_mirror_checks_cargo_recipe_inventory_and_native_supplements(self):
        import hashlib
        import io
        import tarfile
        from native_sources import capture, cache_path, import_ffmpeg

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "cache"
            source.mkdir()
            recipe = "50-x264_" + ("0" * 64) + ".tar.xz"
            with tarfile.open(source / recipe, "w:xz") as raw:
                entry = tarfile.TarInfo("tracked-source.c")
                entry.size = 1
                raw.addfile(entry, io.BytesIO(b"a"))
            inv = {
                "cargo": {"test-1.crate": {"sha256": hashlib.sha256(b"c").hexdigest()}},
                "ffmpeg_source_caches": {"ffmpeg": {recipe: {}}},
                "native_supplements": {"test-native": {}},
            }
            mirror = root / "public"
            import_ffmpeg(
                source, mirror / "ffmpeg", inv["ffmpeg_source_caches"]["ffmpeg"]
            )
            self.assertTrue(cache_path(mirror / "ffmpeg", recipe).is_file())
            (mirror / "cargo").mkdir()
            crate = mirror / "cargo/test-1.crate"
            crate.write_bytes(b"c")
            extra = mirror / "native.test"
            extra.write_bytes(b"source")
            review = {
                "test-native": {
                    "file": "native.test",
                    "revision": "v1",
                    "sha256": hashlib.sha256(b"source").hexdigest(),
                }
            }
            self.assertEqual(len(capture(mirror, inv, review)), 3)
            with self.assertRaisesRegex(ValueError, "supplement"):
                capture(mirror, inv, {})
            crate.write_bytes(b"x")
            with self.assertRaisesRegex(ValueError, "crate"):
                capture(mirror, inv, review)
