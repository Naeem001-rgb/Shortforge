#!/bin/bash
# Native acceptance for a disposable macOS runner. Do not use a personal library.
set -euo pipefail
pkg=$1
arch=$2
previous_pkg=${3:-"$pkg"}
test -f "$pkg" && test -f "$previous_pkg"
test "$(uname -s)" = Darwin
test "$(uname -m)" = "$arch"
if /usr/sbin/lsof -nP -iTCP:8787 -sTCP:LISTEN >/dev/null; then
  echo "Port 8787 is in use. Run the acceptance on a clean Mac." >&2
  exit 1
fi
install_package() {
  /usr/sbin/installer -pkginfo -pkg "$1" -target /
  sudo /usr/sbin/installer -pkg "$1" -target /
}
install_package "$previous_pkg"
app=/Applications/ShortForge.app
notice="$app/Contents/Resources/shortforge/licenses/macOS-RUNTIME.md"
py="$app/Contents/Frameworks/PythonRuntime/bin/python3.15"
if test "${GITHUB_ACTIONS:-}" = true || test "${SHORTFORGE_DISPOSABLE_NATIVE_QA:-}" = 1; then
    "$py" -IB "$(dirname "$0")/../native_account_check.py" --disposable
    "$py" -IB "$(dirname "$0")/../native_editor_check.py" --disposable
fi
export SHORTFORGE_DATA_DIR
SHORTFORGE_DATA_DIR=$(mktemp -d)
export SHORTFORGE_PRIVATE_KEYS_DIR="$SHORTFORGE_DATA_DIR-keys"
export SHORTFORGE_SMOKE_EXPECTED="$SHORTFORGE_DATA_DIR-expected.json"
export SHORTFORGE_SMOKE_PRIOR_BUILD
SHORTFORGE_SMOKE_PRIOR_BUILD=$(/usr/bin/plutil -extract CFBundleVersion raw -o - "$app/Contents/Info.plist")
export SHORTFORGE_SMOKE_COMPARE=equal
if [[ $# -ge 3 ]]; then export SHORTFORGE_SMOKE_COMPARE=newer; fi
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
  if [[ -f "$SHORTFORGE_SMOKE_EXPECTED.notice" && ! -e "$notice" && -d "$(dirname "$notice")" ]]; then
    sudo /usr/bin/install -m 644 -o root -g wheel "$SHORTFORGE_SMOKE_EXPECTED.notice" "$notice"
  fi
  rm -f "$SHORTFORGE_SMOKE_EXPECTED" "$SHORTFORGE_SMOKE_EXPECTED.notice"
}
trap cleanup EXIT
/usr/bin/plutil -lint "$app/Contents/Info.plist"
/usr/bin/lipo "$app/Contents/MacOS/ShortForge" -verify_arch "$arch"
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
    import os, subprocess, hashlib, json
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
        asset=c.get("/api/clips/"+clip["id"]).json()
        refs={entry["id"]:hashlib.sha256(c.get(entry["url"]).raise_for_status().content).hexdigest() for entry in asset["assets"]}
        assert refs
        Path(os.environ["SHORTFORGE_SMOKE_EXPECTED"]).write_text(json.dumps({
            "id":clip["id"],"title":clip["title"],"project":hashlib.sha256(saved).hexdigest(),"assets":refs
        }))
print("Installed engine opened its own library and saved and reopened a real native Studio edit.")
PY
# Finish the fixture before replacing the installed application. The expected
# clip, source and saved edit live outside the package and its install folder.
registered_pid=$(/usr/sbin/lsof -nP -iTCP:8787 -sTCP:LISTEN -t | head -1)
test "$registered_pid" = "$engine_pid"
command_line=$(ps -p "$engine_pid" -o command=)
[[ "$command_line" == *"ShortForge.app/Contents/Frameworks/PythonRuntime/bin/python"* && "$command_line" == *"-m engine"* ]]
kill "$engine_pid"
for attempt in {1..60}; do
  if ! /usr/sbin/lsof -nP -iTCP:8787 -sTCP:LISTEN >/dev/null; then break; fi
  sleep 0.25
done
if /usr/sbin/lsof -nP -iTCP:8787 -sTCP:LISTEN >/dev/null; then
  echo "The fixture engine still owns its port." >&2; exit 1
fi
engine_pid=""
# A missing program resource must be restored, proving Installer applied its
# payload. The original notice is retained in case the disposable test fails.
test -s "$notice"
cp "$notice" "$SHORTFORGE_SMOKE_EXPECTED.notice"
sudo /bin/rm "$notice"
install_package "$pkg"
test -s "$notice"
if [[ "$SHORTFORGE_SMOKE_COMPARE" == "equal" ]]; then
  cmp "$SHORTFORGE_SMOKE_EXPECTED.notice" "$notice"
fi
echo "Apple's Installer restored the removed program resource."
"$py" -I -B - <<'PYVERSION'
import json, os, plistlib, subprocess
from pathlib import Path
contents=Path("/Applications/ShortForge.app/Contents")
info=plistlib.loads((contents/"Info.plist").read_bytes())
release=json.loads((contents/"Resources/shortforge/desktop-release.json").read_text())
receipt=plistlib.loads(subprocess.check_output(["/usr/sbin/pkgutil","--pkg-info-plist","io.github.Naeem001-rgb.ShortForge.pkg"]))
assert receipt["pkg-version"]==f"{release['version']}.{release['release']}",receipt["pkg-version"]
new=tuple(map(int,info["CFBundleVersion"].split(".")))
old=tuple(map(int,os.environ["SHORTFORGE_SMOKE_PRIOR_BUILD"].split(".")))
if os.environ["SHORTFORGE_SMOKE_COMPARE"]=="newer": assert new>old,(old,new)
else: assert new==old,(old,new)
print("Verified freshly installed Apple receipt", receipt["pkg-version"],"and bundle build",info["CFBundleVersion"])
PYVERSION

# Launch Services delivers the real URL event to the newly installed app.
# The fixture environment is passed only to the application under test.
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
"$py" -I -B - <<'PYRESTORE'
import hashlib, json, os
from pathlib import Path
import httpx
from engine.core import db, concat
from engine.core.concat_rpc import ConcatRPC
expected=json.loads(Path(os.environ["SHORTFORGE_SMOKE_EXPECTED"]).read_text())
origin="http://127.0.0.1:8787"
with httpx.Client(base_url=origin,headers={"Origin":origin},trust_env=False) as c:
    assert c.get("/api/health").raise_for_status().json()["status"]=="ok"
    login=c.post("/api/security/account/local",json={"password":"shortforge-install-test"}).raise_for_status()
    c.headers["X-ShortForge-Session"]=login.headers["X-ShortForge-Session"]
    clips=c.get("/api/clips").raise_for_status().json()["clips"]
    assert [(clip["id"],clip["title"]) for clip in clips]==[(expected["id"],expected["title"])]
    details=c.get("/api/clips/"+expected["id"]).raise_for_status().json()
    actual={a["id"]:hashlib.sha256(c.get(a["url"]).raise_for_status().content).hexdigest() for a in details["assets"]}
    assert actual==expected["assets"]
binary=concat.find_binary()
project,created=concat.prepare_project(binary,db.get_clip(expected["id"]))
assert not created and hashlib.sha256((project/"concat.json").read_bytes()).hexdigest()==expected["project"]
with ConcatRPC(binary,concat.rpc_env()) as editor:
    editor.call("project_open",{"path":str(project)})
    timeline=editor.call("timeline_read",{"path":str(project)})
    assert any(c.get("name")=="Mac acceptance edit" for c in timeline["timeline"]["clips"])
    editor.call("project_close",{"path":str(project),"save":False})
print("Verified cold URL launch and byte-for-byte clip, source, and Studio edit preservation after Apple's Installer completed.")
PYRESTORE


# The buyer artifact above is cross-built. Separately validate the native
# compiler and Apple packaging path that publisher signing uses.
"$py" -B "$(dirname "$0")/native_tools_check.py" "$app" "$arch"
