"""Exercise a disposable installed Windows workspace through the loopback API."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

import httpx

ORIGIN = "http://127.0.0.1:8787"


def wait_for_engine(client):
    last = None
    for _ in range(80):
        try:
            data = client.get("/api/health").json()
            if data.get("application") == "shortforge" and data.get("status") == "ok":
                return
        except (httpx.HTTPError, ValueError) as error:
            last = error
        time.sleep(0.5)
    raise RuntimeError("The installed engine did not become ready") from last


def check(args):
    from engine.core.media import find_ffmpeg, find_ffprobe

    with httpx.Client(
        base_url=ORIGIN, timeout=30, trust_env=False, headers={"Origin": ORIGIN}
    ) as client:
        wait_for_engine(client)
        assert client.get("/").status_code == 200
        status = client.post(
            "/api/security/account/local",
            json={"password": os.environ["SHORTFORGE_LOCAL_PASSWORD"]},
        )
        status.raise_for_status()
        client.headers["X-ShortForge-Session"] = status.headers["X-ShortForge-Session"]
        fixture = args.workspace / "windows-msi-check.json"
        if args.save:
            source = args.workspace / "windows-sample.mp4"
            subprocess.run(
                [
                    find_ffmpeg(),
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=blue:size=96x64:rate=10",
                    "-frames:v",
                    "5",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:v",
                    "libx264",
                    "-threads",
                    "1",
                    "-y",
                    str(source),
                ],
                check=True,
            )
            assert (
                subprocess.check_output(
                    [
                        find_ffprobe(),
                        "-v",
                        "error",
                        "-select_streams",
                        "v:0",
                        "-show_entries",
                        "stream=codec_name",
                        "-of",
                        "default=nw=1:nk=1",
                        str(source),
                    ],
                    text=True,
                ).strip()
                == "h264"
            )
            with source.open("rb") as stream:
                upload = client.post(
                    "/api/upload",
                    files={"file": ("Saved Windows fixture.mp4", stream, "video/mp4")},
                )
            upload.raise_for_status()
            clip = upload.json()["id"]
            with source.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            fixture.write_text(json.dumps({"id": clip, "sha256": digest}))
        meta = json.loads(fixture.read_text())
        clips = client.get("/api/clips")
        clips.raise_for_status()
        assert meta["id"] in {row["id"] for row in clips.json()["clips"]}
        detail = client.get("/api/clips/" + meta["id"])
        detail.raise_for_status()
        source = next(a for a in detail.json()["assets"] if a["kind"] == "source")
        result = client.get(source["url"])
        result.raise_for_status()
        assert hashlib.sha256(result.content).hexdigest() == meta["sha256"], (
            "Saved footage changed"
        )
        if args.open_studio:
            from engine.core import concat
            from engine.core.concat_rpc import ConcatRPC

            binary = concat.find_binary()
            assert binary, "Installed offline editor is missing"
            project = concat.project_folder(meta["id"])
            if args.save:
                project, _ = concat.prepare_project(binary, detail.json())
            manifest = project / "concat.json"
            if not args.save:
                assert (
                    hashlib.sha256(manifest.read_bytes()).hexdigest()
                    == meta["timeline_sha256"]
                )
            with ConcatRPC(binary, concat.rpc_env()) as native:
                native.call("project_open", {"path": str(project)})
                state = native.call("timeline_read", {"path": str(project)})
                item = state["timeline"]["clips"][0]
                if args.save:
                    native.call(
                        "clip_update",
                        {
                            "path": str(project),
                            "clipId": item["id"],
                            "patch": {"name": "Saved native Windows edit"},
                        },
                    )
                    native.call("project_save", {"path": str(project)})
                else:
                    assert item["name"] == "Saved native Windows edit"
                native.call("project_close", {"path": str(project)})
            if args.save:
                meta["timeline_sha256"] = hashlib.sha256(
                    manifest.read_bytes()
                ).hexdigest()
                fixture.write_text(json.dumps(meta))
            print("Verified native Windows saved timeline and original media.")
            job = client.post("/api/studio/open", json={"clip_id": meta["id"]})
            job.raise_for_status()
            jid = job.json()["id"]
            for _ in range(180):
                r = client.get("/api/jobs/" + jid)
                r.raise_for_status()
                state = r.json()
                if state["status"] == "completed":
                    assert state["result"]["opened"]
                    break
                if state["status"] == "failed":
                    raise RuntimeError(state.get("error") or "Studio failed")
                time.sleep(1)
            else:
                raise TimeoutError("Timed out waiting for the contained Studio")
        print(
            "Installed dashboard, local authentication, library and original footage passed."
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--save", action="store_true")
    parser.add_argument("--open-studio", action="store_true")
    check(parser.parse_args())
