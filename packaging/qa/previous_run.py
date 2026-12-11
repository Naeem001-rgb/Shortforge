"""Find the preceding QA installer for a real native upgrade test in this repository."""

import json
import os
import re
import subprocess
import urllib.parse
import urllib.request


def result(path, params=None):
    server = os.environ["GITHUB_API_URL"]
    repo = os.environ["GITHUB_REPOSITORY"]
    uri = f"{server}/repos/{repo}/actions/{path}"
    if params:
        uri += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        uri,
        headers={
            "Authorization": "Bearer " + os.environ["GH_TOKEN"],
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as response:
        return json.load(response)


def baseline():
    supplied = os.getenv("REQUESTED_BASELINE", "")
    if supplied:
        if not re.fullmatch(r"[1-9][0-9]{0,19}", supplied):
            raise ValueError("The previous run must be a numeric GitHub run ID.")
        candidates = [result("runs/" + supplied)]
    else:
        sha = os.getenv("PREVIOUS_SHA", "")
        if not re.fullmatch(r"[0-9a-f]{40}", sha) or sha == "0" * 40:
            return None
        args = {"head_sha": sha, "event": "push", "status": "success", "per_page": 5}
        candidates = result("workflows/native-installers.yml/runs", args)[
            "workflow_runs"
        ]
        if not candidates:
            # A corrective push can follow a failed run. Reuse the preceding
            # successful build from this branch when its QA files still exist.
            args.pop("head_sha")
            args["branch"] = os.environ["GITHUB_REF_NAME"]
            args["per_page"] = 10
            candidates = result("workflows/native-installers.yml/runs", args)[
                "workflow_runs"
            ]
    for run in candidates:
        if (
            run["head_repository"]["full_name"] != os.environ["GITHUB_REPOSITORY"]
            or run["path"] != ".github/workflows/native-installers.yml"
            or run["conclusion"] != "success"
        ):
            continue
        artifacts = result(f"runs/{run['id']}/artifacts")["artifacts"]
        names = {a["name"] for a in artifacts if not a["expired"]}
        for prefix in ("qa-only-r1-", "qa-only-"):
            if all(
                prefix + target in names
                for target in ("windows-x64", "mac-intel", "mac-arm64")
            ):
                return run["id"], prefix
    if supplied:
        raise ValueError("That run has no complete, unexpired previous QA build.")
    return None


def reusable_windows_build():
    """A test-only correction can exercise the exact MSI which just ran."""
    sha = os.getenv("PREVIOUS_SHA", "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or sha == "0" * 40:
        return None
    changes = subprocess.run(
        ["git", "diff", "--name-only", sha, "HEAD"], capture_output=True, text=True
    )
    files = set(changes.stdout.splitlines())
    allowed = {
        ".github/workflows/native-installers.yml",
        "packaging/qa/previous_run.py",
        "packaging/windows/check_runtime.py",
        "packaging/windows/standard_buyer.py",
        "packaging/windows/standard_user.ps1",
        "packaging/windows/acceptance.ps1",
    }
    if (
        changes.returncode
        or not files
        or not files <= allowed
        or not any(f.startswith("packaging/windows/") for f in files)
    ):
        return None
    for previous in subprocess.check_output(
        ["git", "rev-list", "--first-parent", "-n", "8", sha], text=True
    ).splitlines():
        changed = subprocess.check_output(
            ["git", "diff", "--name-only", previous, "HEAD"], text=True
        ).splitlines()
        if not set(changed) <= allowed:
            break
        runs = result(
            "workflows/native-installers.yml/runs",
            {
                "head_sha": previous,
                "branch": os.environ["GITHUB_REF_NAME"],
                "event": "push",
                "per_page": 5,
            },
        )["workflow_runs"]
        for run in runs:
            if run["head_repository"]["full_name"] == os.environ["GITHUB_REPOSITORY"]:
                artifacts = result(f"runs/{run['id']}/artifacts")["artifacts"]
                if any(
                    a["name"] == "qa-only-r2-windows-x64" and not a["expired"]
                    for a in artifacts
                ):
                    return run["id"]
    return None


if __name__ == "__main__":
    previous_build = reusable_windows_build()
    if previous_build:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            print("windows_build=" + str(previous_build), file=f)
    match = baseline()
    if match:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            print("id=" + str(match[0]), file=f)
            print("prefix=" + match[1], file=f)
        print("Upgrading from native QA run", match[0])
    else:
        print("Verifying a clean install and reopen. No prior QA release was selected.")
