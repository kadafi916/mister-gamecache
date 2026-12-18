#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 kadafi916 and Claude (Anthropic). See LICENSE.
"""Build systems.json (folder -> core and MGL slot) from Zaparoo Core's
mister/catalog/catalog.json (GPL-3.0), the table mrext uses to launch games.

    https://github.com/ZaparooProject/zaparoo-core/blob/main/mister/catalog/catalog.json
    https://github.com/wizzomafizzo/mrext

    python3 tools/make_systems.py path/to/catalog.json > systems.json
"""
import json
import sys

# Slots checked on real hardware that differ from the catalog. Main 20261203
# and later drop an MGL whose slot matches nothing in the core's menu.
# GBA_20260530: index 0 opens the core with no game, index 1 loads it
# (tested 2026-12-17).
OVERRIDES = {"GBA": {".gba": 1}}


def main(path):
    with open(path) as fh:
        cat = json.load(fh)
    out = []
    for sid, c in sorted(cat["systems"].items()):
        slots = []
        for s in c.get("slots", []):
            m = s.get("mgl")
            if not m:
                continue  # launches directly (mra, mgl): no MGL needed
            slots.append({"exts": [e.lower() for e in s.get("extensions", [])],
                          "type": m.get("method", "f"), "delay": m.get("delay", 0),
                          "index": next((OVERRIDES.get(sid, {})[e.lower()]
                                         for e in s.get("extensions", [])
                                         if e.lower() in OVERRIDES.get(sid, {})), m.get("index", 0)),
                          "reset": [m.get("resetDelay", 0), m.get("resetHold", 0)]})
        if not c.get("rbf") or not slots or not c.get("folders"):
            continue
        e = {"id": sid, "rbf": c["rbf"], "folders": c["folders"], "slots": slots}
        if c.get("setName"):
            e["setname"] = c["setName"]
            if c.get("setNameSameDir"):
                e["same_dir"] = True
        out.append(e)
    json.dump({"source": "Zaparoo Core mister/catalog/catalog.json (GPL-3.0)", "systems": out},
              sys.stdout, indent=0, separators=(",", ":"))
    sys.stdout.write("\n")


if __name__ == "__main__":
    main(sys.argv[1])
