#!/bin/bash
# Native acceptance for a disposable macOS runner. Do not use a personal library.
set -euo pipefail
pkg=$1
arch=$2
test "$(uname -s)" = Darwin
test "$(uname -m)" = "$arch"
if /usr/sbin/lsof -nP -iTCP:8787 -sTCP:LISTEN >/dev/null; then
  echo "Port 8787 is in use. Run the acceptance on a clean Mac." >&2
  exit 1
fi
/usr/sbin/installer -pkginfo -pkg "$pkg" -target /
sudo /usr/sbin/installer -pkg "$pkg" -target /
app=/Applications/ShortForge.app
py="$app/Contents/Frameworks/PythonRuntime/bin/python3.15"
export SHORTFORGE_DATA_DIR
SHORTFORGE_DATA_DIR=$(mktemp -d)
export SHORTFORGE_PRIVATE_KEYS_DIR="$SHORTFORGE_DATA_DIR-keys"
export SHORTFORGE_KEY_STORAGE=file
export SHORTFORGE_LOCAL_ONLY=1
export SHORTFORGE_LOCAL_PASSWORD=shortforge-install-test
export SUPABASE_URL= SUPABASE_PUBLISHABLE_KEY=
engine_pid=""
cleanup() {
  if [[ -n "$engine_pid" ]]; then
    cmd=$(ps -p "$engine_pid" -o command= || true)
    if [[ "$cmd" == *"ShortForge.app/Contents/Frameworks/PythonRuntime/bin/python"* && "$cmd" == *"-m engine"* ]]; then kill "$engine_pid" || true; fi
  fi
  rm -rf "$SHORTFORGE_DATA_DIR" "$SHORTFORGE_PRIVATE_KEYS_DIR"
}
trap cleanup EXIT
/usr/bin/plutil -lint "$app/Contents/Info.plist"
/usr/bin/lipo -verify_arch "$arch" "$app/Contents/MacOS/ShortForge"
"$py" -I -B - <<'PY'
import sys
from pathlib import Path
import _cffi_backend, cryptography, PIL.Image, pydantic_core, fastapi
from cryptography.fernet import Fernet
from engine.core import media_runtime, concat
import subprocess
assert cryptography.__version__=="50.0.2"
key=Fernet(Fernet.generate_key()); assert key.decrypt(key.encrypt(b"test"))==b"test"
assert "/Applications/ShortForge.app/" in sys.executable
for name in ["ffmpeg","ffprobe"]:
    tool=media_runtime.managed_binary(name); assert tool and media_runtime.supported_binary(tool),name
with __import__("tempfile").TemporaryDirectory() as folder:
    movie=Path(folder)/"test.mp4"
    subprocess.run([media_runtime.managed_binary("ffmpeg"),"-v","error","-f","lavfi","-i","color=s=128x128:r=5","-t","1","-c:v","libx264","-y",movie],check=True)
    subprocess.run([media_runtime.managed_binary("ffprobe"),"-v","error","-show_entries","stream=codec_name",movie],check=True)
binary=concat.find_binary(); assert binary and binary.is_file()
subprocess.run([binary,"--version"],check=True)
print("Verified native imports, encryption, packaged editor and H.264 encode/probe.")
PY
"$app/Contents/MacOS/ShortForge" --background
engine_pid=$(/usr/sbin/lsof -nP -iTCP:8787 -sTCP:LISTEN -t | head -1)
"$py" -I -B - <<'PY'
import httpx
origin="http://127.0.0.1:8787"
with httpx.Client(base_url=origin,headers={"Origin":origin},trust_env=False) as c:
    assert c.get("/api/health").json()["status"]=="ok" and c.get("/").is_success
    login=c.post("/api/security/account/local",json={"password":"shortforge-install-test"})
    login.raise_for_status()
    c.headers["X-ShortForge-Session"]=login.headers["X-ShortForge-Session"]
    r=c.get("/api/clips");r.raise_for_status();assert r.json()["clips"]==[]
    import os, subprocess, time, hashlib
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from engine.core import concat, db, media_runtime
    from engine.core.concat_rpc import ConcatRPC
    with TemporaryDirectory() as td:
        fixture=Path(td)/"studio-acceptance.mp4"
        subprocess.run([media_runtime.managed_binary("ffmpeg"),"-loglevel","error","-f","lavfi","-i","color=s=160x90:r=10","-t","1","-c:v","libx264","-y",str(fixture)],check=True)
        with fixture.open("rb") as video:
            upload=c.post("/api/upload",files={"file":("studio-acceptance.mp4",video,"video/mp4")},timeout=60)
        upload.raise_for_status()
        clip=db.get_clip(upload.json()["id"])
        binary=concat.find_binary()
        project,created=concat.prepare_project(binary,clip)
        assert created
        with ConcatRPC(binary,concat.rpc_env()) as editor:
            editor.call("project_open",{"path":str(project)})
            timeline=editor.call("timeline_read",{"path":str(project)})
            placed=timeline["timeline"]["clips"][0]
            editor.call("clip_update",{"path":str(project),"clipId":placed["id"],"patch":{"name":"Mac acceptance edit"}})
            editor.call("project_save",{"path":str(project)})
            editor.call("project_close",{"path":str(project),"save":True})
        saved=(project/"concat.json").read_bytes()
        assert b"Mac acceptance edit" in saved
        assert concat.prepare_project(binary,clip)==(project,False)
        assert (project/"concat.json").read_bytes()==saved
print("Installed engine opened its own library and saved and reopened a real native Studio edit.")
PY
# Exercise a cold Apple event through the scheme's registered application.
# The fixture environment is passed to this process only.
kill "$engine_pid"
for attempt in {1..60}; do
  if ! kill -0 "$engine_pid" 2>/dev/null; then break; fi
  sleep 0.25
done
engine_pid=""
/usr/bin/xcrun swift - "$app" <<'SWIFT'
import AppKit
import Foundation
let url = URL(string: "shortforge://library")!
let expected = URL(fileURLWithPath: CommandLine.arguments[1]).standardizedFileURL
guard let app = NSWorkspace.shared.urlForApplication(toOpen: url),
      app.standardizedFileURL == expected else {
    fputs("The installed app does not own shortforge://library\n", stderr); exit(1)
}
let settings = NSWorkspace.OpenConfiguration()
settings.activates = false
settings.environment = ProcessInfo.processInfo.environment.filter { $0.key.hasPrefix("SHORTFORGE_") || ["SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY"].contains($0.key) }
NSWorkspace.shared.open([url], withApplicationAt: app, configuration: settings) { _, error in
    if let error = error { fputs(error.localizedDescription + "\n", stderr); exit(1) }
    exit(0)
}
RunLoop.current.run()
SWIFT
for attempt in {1..120}; do
  if /usr/bin/curl -fsS --max-time 1 http://127.0.0.1:8787/api/health > /dev/null 2>&1; then break; fi
  sleep 0.25
done
engine_pid=$(/usr/sbin/lsof -nP -iTCP:8787 -sTCP:LISTEN -t | head -1)
test -n "$engine_pid"
"$py" -I -c 'import httpx; assert httpx.get("http://127.0.0.1:8787/api/health",trust_env=False).json()["status"]=="ok"'
echo "Verified cold startup from the registered shortforge://library event."
