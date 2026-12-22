#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 kadafi916 and Claude (Anthropic). See LICENSE.
"""Build the Downloader database (db.json) and the release zip.

  tools/build_release.py --sha COMMIT [--out dist]

The database points at the files of COMMIT on raw.githubusercontent.com, so
its hashes always match what Downloader fetches. The zip holds the same files
laid out like the SD card, to unzip onto its root.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import zipfile

REPO = "kadafi916/mister-gamecache"
DB_ID = "kadafi916/mister-gamecache"  # never change: Downloader tracks installed files by it
DB_URL = "https://raw.githubusercontent.com/%s/db/db.json" % REPO

# SD card path -> file in this repo
FILES = {
    "Scripts/gamecache.sh": "gamecache.sh",
    "Scripts/.config/gamecache/gamecache.py": "gamecache.py",
    "Scripts/.config/gamecache/systems.json": "systems.json",
    "Scripts/.config/gamecache/LICENSE": "LICENSE",
    "Scripts/.config/gamecache/NOTICE": "NOTICE",
}
FOLDERS = ["Scripts", "Scripts/.config", "Scripts/.config/gamecache"]
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def version():
    with open(os.path.join(ROOT, "gamecache.py")) as fh:
        return re.search(r'^VERSION = "([^"]+)"', fh.read(), re.M).group(1)


def build_db(sha, timestamp=None):
    files = {}
    for dest, src in FILES.items():
        with open(os.path.join(ROOT, src), "rb") as fh:
            data = fh.read()
        files[dest] = {
            "hash": hashlib.md5(data).hexdigest(),
            "size": len(data),
            "url": "https://raw.githubusercontent.com/%s/%s/%s" % (REPO, sha, src),
        }
    return {
        "v": 1,
        "db_id": DB_ID,
        "db_url": DB_URL,
        "timestamp": int(timestamp if timestamp is not None else time.time()),
        "files": files,
        "folders": {f: {} for f in FOLDERS},
    }


def build_zip(path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for dest, src in FILES.items():
            info = zipfile.ZipInfo(dest, date_time=time.localtime(os.path.getmtime(os.path.join(ROOT, src)))[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o755 if dest.endswith(".sh") else 0o644) << 16
            with open(os.path.join(ROOT, src), "rb") as fh:
                z.writestr(info, fh.read())


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sha", required=True, help="commit the database points at")
    ap.add_argument("--out", default=os.path.join(ROOT, "dist"))
    a = ap.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}", a.sha):
        sys.exit("--sha must be a full commit hash")
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "db.json"), "w") as fh:
        json.dump(build_db(a.sha), fh, indent=1, sort_keys=True)
        fh.write("\n")
    zpath = os.path.join(a.out, "mister-gamecache-%s.zip" % version())
    build_zip(zpath)
    print(os.path.join(a.out, "db.json"))
    print(zpath)


if __name__ == "__main__":
    main(sys.argv[1:])
