"""Receive two release files. Never run game code or check out game sources."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile

WINDOWS = "AWOL-Windows-x64"
MAC = "AWOL-macOS-universal"
TARGETS = {WINDOWS: "AWOL.exe", MAC: "AWOL.app/Contents/MacOS/AWOL"}


def receive(folder, tag):
    key, cert = folder / "key", folder / "cert"
    subprocess.run(["openssl", "req", "-new", "-x509", "-nodes", "-newkey", "rsa:3072",
                    "-subj", "/CN=playtest", "-days", "1", "-keyout", key, "-out", cert],
                   check=True, stderr=subprocess.PIPE)
    subprocess.run(["git", "-c", "user.name=AWOL playtest", "-c", "user.email=actions@users.noreply.github.com",
                    "tag", "-a", "ready-" + tag, "-F", cert], check=True)
    subprocess.run(["git", "push", "origin", "refs/tags/ready-" + tag], check=True)
    delivery = "refs/tags/delivery-" + tag
    for _ in range(60):
        if subprocess.run(["git", "ls-remote", "--exit-code", "origin", delivery],
                          stdout=subprocess.DEVNULL).returncode == 0:
            break
        time.sleep(3)
    else:
        raise TimeoutError("Build delivery timed out")
    subprocess.run(["git", "fetch", "--no-tags", "origin", f"{delivery}:{delivery}"], check=True)
    message = subprocess.check_output(["git", "for-each-ref", "--format=%(contents)", delivery])
    data = subprocess.check_output(["openssl", "cms", "-decrypt", "-binary", "-inform", "DER",
                                    "-inkey", key, "-recip", cert], input=base64.b64decode(message))
    key.unlink()
    return json.loads(data)


class Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(folder, name, item):
    # The private run provides access only to this individual build, for a
    # short time. Start both downloads together and never log signed URLs.
    url = urllib.parse.urlsplit(item["url"])
    if url.scheme != "https" or not url.netloc.endswith((".blob.core.windows.net", ".actions.githubusercontent.com", ".githubusercontent.com")):
        raise ValueError("Unexpected artifact host")
    envelope = folder / name
    digest = hashlib.sha256()
    try:
        with urllib.request.build_opener(Direct).open(item["url"], timeout=120) as src, envelope.open("wb") as dst:
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(chunk)
                dst.write(chunk)
    except Exception:
        raise RuntimeError("Artifact transfer failed for " + name) from None
    if "sha256:" + digest.hexdigest() != item["digest"]:
        raise ValueError("Incorrect artifact digest for " + name)
    filename = name + ".zip"
    with zipfile.ZipFile(envelope) as archive:
        if archive.namelist() != [filename]:
            raise ValueError("Unexpected build contents")
        with archive.open(filename) as src, open(filename, "wb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
    with zipfile.ZipFile(filename) as game:
        exe = game.getinfo(TARGETS[name])
        game.getinfo("AWOL.pck" if name == WINDOWS else "AWOL.app/Contents/Resources/AWOL.pck")
        game.getinfo("Credits/Godot.txt")
        game.getinfo("START-HERE.txt")
        if name == MAC and not (exe.external_attr >> 16 & 0o111):
            raise ValueError("Missing app execute permission")
        if game.testzip():
            raise ValueError("Damaged archive")
    with open(filename, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() + "  " + filename + "\n"


if __name__ == "__main__":
    tag = os.environ["GITHUB_REF_NAME"].removeprefix("request-")
    if not re.fullmatch(r"v\d+\.\d+\.\d+-playtest-\d+-\d+", tag):
        raise ValueError("Invalid release request")
    with tempfile.TemporaryDirectory() as folder:
        files = receive(Path(folder), tag)
        if files.keys() != TARGETS.keys():
            raise ValueError("Both builds are required")
        with ThreadPoolExecutor(max_workers=2) as pool:
            checksums = "".join(pool.map(lambda name: download(Path(folder), name, files[name]), TARGETS))
    print(checksums)
    Path("SHA256SUMS.txt").write_text(checksums)
    base = f"https://github.com/okni-c/AWOL-Playtest/releases/download/{tag}"
    Path("release.md").write_text(
        f"**[Windows x64]({base}/{WINDOWS}.zip)** · **[Mac, Apple silicon and Intel]({base}/{MAC}.zip)**\n\n"
        "On Windows, extract the whole ZIP and run **AWOL.exe** with **AWOL.pck** beside it. "
        "On Mac, unzip and open **AWOL.app**. Windows builds are unsigned. Mac builds are ad hoc signed and have no Apple notarization.\n\n"
        "Choose **Begin story** for the opening flight or **Playground** for unsaved exploration. "
        "See **START-HERE.txt** for controls and **Credits** for notices. "
        "[Send feedback](https://github.com/okni-c/AWOL-Playtest/issues/new) with the release tag and steps to reproduce the issue.\n\n"
        "### SHA-256\n\n```\n" + checksums + "```\n")
