"""
OpenMixer Potato - Automated GitHub Release & Executable Asset Publisher
Reads HTTPS GitHub credentials silently from Windows Credential Manager (`git credential fill`)
WITHOUT ever printing, logging, or exposing the token, then creates/updates release `v<APP_VERSION>`
on `adi20110908/openmixer` and uploads `OpenMixer.exe` + `OpenMixer_Setup_v<APP_VERSION>.exe`.
"""

import glob
import json
import os
import re
import sys
import subprocess
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from version import APP_NAME, APP_VERSION_TAG, SETUP_EXE_NAME

REPO = "adi20110908/openmixer"
API_BASE = f"https://api.github.com/repos/{REPO}"


def _get_github_token() -> str:
    proc = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        text=True,
        capture_output=True,
        check=True,
    )
    kv = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
    tok = kv.get("password", "").strip()
    if not tok:
        raise RuntimeError("No GitHub credential found via `git credential fill`.")
    return tok


def _extract_release_notes(tag: str) -> str:
    chg = os.path.join(ROOT, "CHANGELOG.md")
    if not os.path.isfile(chg):
        return f"{APP_NAME} {tag}"
    text = open(chg, "r", encoding="utf-8").read()
    m = re.search(rf"(##\s+{re.escape(tag)}.*?)(?=\n##\s+v|\Z)", text, re.S)
    if m:
        return m.group(1).strip()
    return f"{APP_NAME} {tag}"


def _api_json(url: str, token: str, method: str = "GET", payload: dict | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "OpenMixer-Release-Publisher",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def _upload_asset(upload_url_tmpl: str, token: str, filepath: str):
    fname = os.path.basename(filepath)
    upload_base = upload_url_tmpl.split("{", 1)[0]
    url = f"{upload_base}?name={urllib.parse.quote(fname)}"
    body = open(filepath, "rb").read()
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/octet-stream",
            "User-Agent": "OpenMixer-Release-Publisher",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        res = json.loads(resp.read().decode("utf-8"))
        return res.get("name"), res.get("size"), res.get("browser_download_url")


def main() -> int:
    token = _get_github_token()
    tag = APP_VERSION_TAG
    notes = _extract_release_notes(tag)

    assets = [
        os.path.join(ROOT, "OpenMixer.exe"),
        os.path.join(ROOT, SETUP_EXE_NAME),
    ]
    for a in assets:
        if not os.path.isfile(a):
            raise FileNotFoundError(f"Missing release asset: {a}")

    # Include any built Linux release packages (.deb, .rpm, .AppImage) if present in linux/dist/
    linux_dist = os.path.join(ROOT, "linux", "dist")
    for pattern in ("*.deb", "*.rpm", "*.AppImage"):
        for pkg in sorted(glob.glob(os.path.join(linux_dist, pattern))):
            if os.path.isfile(pkg):
                assets.append(pkg)

    release = None
    try:
        release = _api_json(f"{API_BASE}/releases/tags/{tag}", token)
        release = _api_json(
            f"{API_BASE}/releases/{release['id']}",
            token,
            method="PATCH",
            payload={"tag_name": tag, "target_commitish": "main", "name": f"{APP_NAME} {tag}", "body": notes},
        )
    except urllib.error.HTTPError as e:
        if e.code == 404:
            release = _api_json(
                f"{API_BASE}/releases",
                token,
                method="POST",
                payload={"tag_name": tag, "target_commitish": "main", "name": f"{APP_NAME} {tag}", "body": notes},
            )
        else:
            raise

    existing = {a["name"]: a["id"] for a in release.get("assets", [])}
    for asset_path in assets:
        aname = os.path.basename(asset_path)
        if aname in existing:
            req = urllib.request.Request(
                f"{API_BASE}/releases/assets/{existing[aname]}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "OpenMixer-Release-Publisher",
                },
                method="DELETE",
            )
            urllib.request.urlopen(req, timeout=30).close()

        name, size, dl_url = _upload_asset(release["upload_url"], token, asset_path)
        print(f"UPLOADED_ASSET: {name} ({size} bytes) -> {dl_url}")

    print(f"RELEASE_OK: {release.get('tag_name')} -> {release.get('html_url')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
