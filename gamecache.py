#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 kadafi916 and Claude (Anthropic). See LICENSE.
"""gamecache: keep SD card copies of the games you play from a network share.

Runs on the MiSTer (Python 3.9, no third-party modules). Online, cached games
are bind-mounted over their paths on the share, so MiSTer reads them from the
SD card. Offline (the share is unreachable for any reason: away from home, no
network, NAS off), the whole cache is mounted where the share would be, so the
same paths (recents, favorites, MGLs) keep working.

See README.md and gamecache.ini for the settings. Needs:
  cifs_mount.sh  https://github.com/MiSTer-devel/Scripts_MiSTer
  mrext Remote and PlayLog  https://github.com/wizzomafizzo/mrext
  systems.json from Zaparoo Core's catalog  https://github.com/ZaparooProject/zaparoo-core
"""

import configparser
import fcntl
import fnmatch
import glob
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime

VERSION = "0.6.3"

MISTER_ROOT = "/media/fat"
SCRIPTS_DIR = MISTER_ROOT + "/Scripts"
INI_PATH = os.environ.get("GAMECACHE_INI", SCRIPTS_DIR + "/gamecache.ini")
RUN_DIR = os.environ.get("GAMECACHE_RUN", "/tmp/gamecache")
LOG_PATH = os.environ.get("GAMECACHE_LOG", "/tmp/gamecache.log")
SRC_VIEW = RUN_DIR + "/src"
SYSTEMS_JSON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "systems.json")
VIEWS_DIR = RUN_DIR + "/views"  # tmpfs: exFAT can't hold the symlinks
LOCK_PATH = RUN_DIR + "/daemon.lock"
PID_PATH = RUN_DIR + "/daemon.pid"
WAKE_PATH = RUN_DIR + "/wake"
REQUEST_PATH = RUN_DIR + "/request"
STATUS_PATH = RUN_DIR + "/status.json"
FORCED_OFFLINE_PATH = RUN_DIR + "/forced-offline"  # tmpfs: a reboot goes back to automatic
HELD_PATH = RUN_DIR + "/held"  # the share was unmounted by hand: leave it alone until remounted
CORENAME_PATH = "/tmp/CORENAME"
CIFS_INI = SCRIPTS_DIR + "/cifs_mount.ini"
CIFS_SCRIPT = SCRIPTS_DIR + "/cifs_mount.sh"
USER_STARTUP = MISTER_ROOT + "/linux/user-startup.sh"
WRAPPER = SCRIPTS_DIR + "/gamecache.sh"
STARTUP_MARK = "# gamecache"

CHUNK = 4 * 1024 * 1024
RECENT_RECORD = 1536  # MiSTer recents: dir[1024] + name[256] + label[256]
FAIL_RETRY_SECONDS = 6 * 3600

DEFAULT_INI = """\
; gamecache settings. Changes are picked up at the next check (no restart needed).
; Sizes: GB = 1024^3 bytes. Lists are comma separated. yes/no for switches.
[gamecache]

; --- Where things live ---
cache_dir = /media/fat/gamecache     ; cached copies, pins.txt and state.json
share_dir = /media/fat/cifs/games    ; where cifs_mount.sh mounts the share

; --- How much to keep ---
max_size_gb = 60      ; cache size cap (0 = no cap, limited only by min_free_gb)
min_free_gb = 10      ; always leave this much free on the SD card
max_games = 0         ; most games to keep, pins not counted (0 = no limit)

; --- Which games ---
rank = recent         ; what wins when space runs out: recent | plays | time | score
                      ; score = (minutes played + 10 x plays), halved every 30 days since last played
min_plays = 1         ; PlayLog launches needed before a game is cached
min_minutes = 5       ; total PlayLog minutes needed (skips games only tried briefly)
recent_days = 0       ; only games played in the last N days (0 = any time)
min_size_mb = 0       ; only games at least this big, e.g. 64 for CD images only (pins exempt)
include_systems =     ; share folders to cache, e.g. PSX,Saturn,MegaCD (empty = all)
exclude_systems =     ; share folders never cached
exclude_paths =       ; globs on the path under the share, e.g. */Translations/*
other_discs = yes     ; a played "(Disc 1)" also caches its other discs from the same folder
                      ; (same name, region and revision), so a disc swap works offline
pin_folders = _@Favorites   ; main menu folders whose launchers (MGL) are pinned: every share
                            ; game they start is cached and kept, like pins.txt (empty = off)

; MiSTer's recent-files lists, for games played before PlayLog was running.
; These skip min_plays and min_minutes.
use_recents = yes
recents_days = 30           ; ignore lists not touched in this many days
recents_per_list = 3        ; entries taken from the top of each list
recents_exclude_ext = bor,png,txt,cfg,mgl,mra,sav

; Per-system files the cores need offline (BIOS and the like), taken from the
; top of each system folder that has a cached game.
support_files = *.rom,*bios*,boot*,*.lo,*.sfix,*.sp1,*.xml
support_max_mb = 8

; --- Behaviour ---
use_cache_online = yes   ; read cached games from the SD card even when the share is connected
offline_mode = yes       ; mount the cache in place of the share when it is unreachable
offline_wait = 240       ; seconds to wait at boot for cifs_mount.sh before going offline
auto_reconnect = yes     ; switch back to the share when it is reachable again (in the menu)
auto_offline = yes       ; switch to the cache if the share drops while powered on (in the menu)
copy_during_play = no    ; no = copy only while in the MiSTer menu, so games don't compete for the network
quiet_cores = PSX,Saturn,MegaCD,TGFX16,NEOGEO,CDi,3DO,PCFX,DVD
                         ; cores (name prefixes) that are never disturbed, even with copy_during_play = yes.
                         ; And whenever an optical drive is open (physical CD / DVD Main builds),
                         ; gamecache does nothing at all.
bwlimit_kb = 0           ; copy speed limit in KB/s (0 = none)
check_interval = 60      ; seconds between share checks (a quick connect to the server)
sync_interval = 900      ; seconds between full checks for newly played games
                         ; (a full check also runs every time you return to the menu)
refresh_changed = yes    ; recopy a cached game when it changes on the share
evict = yes              ; remove games that drop out of the ranking (never while offline)
keep_days = 0            ; 0 = keep cached games until space runs out (max_size_gb / min_free_gb), then the
                         ; lowest-ranked go first. N = also drop a game N days after it was last played.
stats_url = http://127.0.0.1:8182/api/playlog/games   ; mrext Remote's PlayLog API
server =                 ; share server; empty = SERVER from cifs_mount.ini
dry_run = no             ; log what would happen without copying, mounting or deleting

; --- Browsing ---
; A main menu folder of launchers (MGL files) for every cached game, one
; subfolder per system. Must start with _ (MiSTer only lists those in the
; main menu, without the _). _@Cached shows as "@Cached", above Arcade,
; Computer and Console. Works online and offline. Empty = off.
menu_folder = _@Cached

; A folder inside each system folder that lists just that system's cached
; games (as links), e.g. cifs/games/PSX/Cached. Empty = off. Online this
; creates the empty folder on the share itself (so the share must be
; writable from the MiSTer), removed again when the system has no cached
; games left or this is turned off.
cached_folder =
"""


# --------------------------------------------------------------------------
# Logging

def log(msg):
    line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 512 * 1024:
            with open(LOG_PATH, "rb") as fh:
                fh.seek(-256 * 1024, os.SEEK_END)
                tail = fh.read()
            with open(LOG_PATH, "wb") as fh:
                fh.write(tail)
        with open(LOG_PATH, "a") as fh:
            fh.write(line)
    except OSError:
        pass
    if sys.stdout.isatty() or os.environ.get("GAMECACHE_ECHO"):
        sys.stdout.write(line)
        sys.stdout.flush()


# --------------------------------------------------------------------------
# Configuration

def _parse_ini_defaults():
    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    cp.read_string(DEFAULT_INI)
    return dict(cp["gamecache"])


DEFAULTS = _parse_ini_defaults()


class Config:
    def __init__(self, path=None, overrides=None):
        self.values = dict(DEFAULTS)
        cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
        path = path or INI_PATH
        if os.path.exists(path):
            try:
                cp.read(path)
                if cp.has_section("gamecache"):
                    for k, v in cp["gamecache"].items():
                        self.values[k] = v
            except configparser.Error as e:
                log("config error in %s: %s (using defaults)" % (path, e))
        if overrides:
            self.values.update(overrides)

    def str(self, key):
        return self.values.get(key, "").strip()

    def bool(self, key):
        return self.str(key).lower() in ("1", "yes", "true", "on")

    def int(self, key):
        try:
            return int(float(self.str(key) or 0))
        except ValueError:
            log("bad number for %s: %r" % (key, self.str(key)))
            return int(float(DEFAULTS.get(key, "0") or 0))

    def float(self, key):
        try:
            return float(self.str(key) or 0)
        except ValueError:
            return float(DEFAULTS.get(key, "0") or 0)

    def list(self, key):
        return [x.strip() for x in self.str(key).split(",") if x.strip()]

    @property
    def cache_dir(self):
        return self.str("cache_dir").rstrip("/")

    @property
    def files_dir(self):
        return self.cache_dir + "/files"

    @property
    def partial_dir(self):
        return self.cache_dir + "/partial"

    @property
    def share_dir(self):
        return self.str("share_dir").rstrip("/")

    @property
    def dry(self):
        return self.bool("dry_run")


def cifs_server():
    try:
        with open(CIFS_INI) as fh:
            for line in fh:
                m = re.match(r'\s*SERVER\s*=\s*"?([^"\s]+)"?', line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return ""


# --------------------------------------------------------------------------
# Paths and game units

def share_rel(path, share_dir):
    """Path under the share, from an absolute path or a /media/fat-relative one."""
    if not path:
        return None
    share_dir = share_dir.rstrip("/")
    if not path.startswith("/"):
        path = MISTER_ROOT + "/" + path
    path = os.path.normpath(path)
    if path.startswith(share_dir + "/"):
        return path[len(share_dir) + 1:]
    return None


def unit_root(rel):
    """The file that holds a game: a path inside a zip maps to the zip."""
    parts = rel.split("/")
    for i, part in enumerate(parts[:-1]):
        if part.lower().endswith(".zip"):
            return "/".join(parts[: i + 1])
    return rel


def system_of(rel):
    return rel.split("/", 1)[0]


def folder_name(cfg):
    """The cached_folder setting, or "" when off or not a plain folder name."""
    name = cfg.str("cached_folder").strip().strip("/")
    if "/" in name or name in (".", ".."):
        return ""
    return name


def view_to_unit(unit, name):
    """Map a game opened through the cached folder (PSX/Cached/x.chd) back to
    its real path on the share (PSX/x.chd)."""
    parts = unit.split("/")
    if name and len(parts) > 2 and parts[1].lower() == name.lower():
        return "/".join([parts[0]] + parts[2:])
    return unit


def fold_view_paths(cands, name):
    out = {}
    for unit, c in cands.items():
        u = view_to_unit(unit, name)
        prev = out.get(u)
        if prev is None:
            c.unit = u
            out[u] = c
            continue
        prev.plays += c.plays
        prev.seconds += c.seconds
        prev.last = max(prev.last, c.last)
        prev.pinned = prev.pinned or c.pinned
    return out


def view_entries(units, name):
    """system -> paths (under the system folder) to link in its cached folder.
    Every file of a game is linked, so cue sheets and m3u lists still find
    their tracks and discs next to them."""
    out = {}
    if not name:
        return out
    for unit, e in units.items():
        system = system_of(unit)
        for f in e.get("files", []):
            parts = f.split("/")
            if len(parts) < 2 or parts[0] != system or parts[1].lower() == name.lower():
                continue
            out.setdefault(system, set()).add("/".join(parts[1:]))
    return out


def sync_links(view, rests, target_root):
    """Make the tree under view hold exactly a symlink per path in rests,
    each pointing at the same path under target_root."""
    os.makedirs(view, exist_ok=True)
    for dirpath, dirs, files in os.walk(view):
        for f in files + [d for d in dirs if os.path.islink(os.path.join(dirpath, d))]:
            path = os.path.join(dirpath, f)
            rest = os.path.relpath(path, view)
            if rest not in rests or os.readlink(path) != os.path.join(target_root, rest):
                os.remove(path)
    for rest in rests:
        path = os.path.join(view, rest)
        if not os.path.islink(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            os.symlink(os.path.join(target_root, rest), path)
    for dirpath, dirs, files in os.walk(view, topdown=False):
        if dirpath != view and not os.listdir(dirpath):
            os.rmdir(dirpath)


# --------------------------------------------------------------------------
# Main menu launchers (MGL)

_systems = None


def load_systems(path=SYSTEMS_JSON):
    global _systems
    if _systems is None:
        try:
            with open(path) as fh:
                _systems = json.load(fh)["systems"]
        except (OSError, ValueError, KeyError) as e:
            log("can't read %s: %s" % (path, e))
            _systems = []
    return _systems


def menu_name(cfg):
    name = cfg.str("menu_folder").strip().strip("/")
    if not name.startswith("_") or "/" in name or name in ("_", "_.", "_.."):
        return ""
    return name


def find_slot(systems, folder, game):
    """The core and file slot that loads game (a path under the share) from
    the share folder `folder`, as mrext and Zaparoo would launch it."""
    ext = os.path.splitext(game)[1].lower()
    folder = folder.lower()
    for system in systems:
        if folder in (f.lower() for f in system["folders"]):
            for slot in system["slots"]:
                if ext in slot["exts"]:
                    return system, slot
    return None, None


# Core builds whose file menu differs from the catalog's, by core file name.
# Main loads the last file (by name) that matches "<rbf>_" or "<rbf>.", so
# with GBA_accuracy_*.rbf installed (the accuracy branch, which adds borders)
# every _Console/GBA launcher gets it, and it takes the ROM in slot 1
# ("FS1,GBA") where the standard core uses slot 0 ("FS,GBA").
VARIANT_SLOTS = {"gba_accuracy": {".gba": 1}}


def resolve_rbf(rbf, root=MISTER_ROOT):
    """The core file Main loads for an MGL's <rbf>, picked the way Main's
    get_rbf (support/arcade/mra_loader.cpp) does. "" if none."""
    folder, _, name = (root + "/" + rbf).rpartition("/")
    n, best = len(name), ""
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return ""
    for e in entries:
        f = e.name
        if (f.lower().endswith(".rbf") and f[:n].lower() == name.lower() and f[n:n + 1] in ("_", ".")
                and f > best and not e.is_dir()):
            best = f
    return best


def variant_slot(rbf_file, ext, slot):
    low = rbf_file.lower()
    for prefix, exts in VARIANT_SLOTS.items():
        if low.startswith(prefix) and ext in exts:
            return dict(slot, index=exts[ext])
    return slot


def _xml(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def mgl_text(system, slot, path):
    out = "<mistergamedescription>\n\t<rbf>%s</rbf>\n" % _xml(system["rbf"])
    if system.get("setname"):
        out += "\t<setname%s>%s</setname>\n" % (' same_dir="1"' if system.get("same_dir") else "",
                                                _xml(system["setname"]))
    out += '\t<file delay="%d" type="%s" index="%d" path="../../../../..%s"/>\n' % (
        slot["delay"], slot["type"], slot["index"], _xml(path))
    reset = slot.get("reset") or [0, 0]
    if reset[0] > 0:
        out += '\t<reset delay="%d" hold="%d"/>\n' % (reset[0], reset[1])
    return out + "</mistergamedescription>"


def mgl_paths(path):
    """Absolute paths of the files an MGL loads. Paths are absolute, or climb
    to / with ../ (as Zaparoo and gamecache write them); paths relative to a
    core's own games folder are skipped."""
    try:
        with open(path, errors="replace") as fh:
            text = fh.read(65536)
    except OSError:
        return []
    out = []
    for m in re.finditer(r'<file\b[^>]*?\bpath="([^"]+)"', text):
        p = m.group(1).replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
        p = re.sub(r"^(?:\.\./)*\.\.(?=/)", "", p)
        if p.startswith("/"):
            out.append(os.path.normpath(p))
    return out


def mgl_target(path):
    """The game an MGL from the menu folder launches (absolute), or None."""
    paths = mgl_paths(path)
    return paths[0] if paths else None


def folder_units(folders, share_dir, max_depth=3):
    """Share games launched by the MGL files in main-menu folders such as
    _@Favorites (relative to /media/fat, or absolute). Linked MGL files are
    read; linked folders are not entered, so link loops can't trap it."""
    units = []
    for folder in folders:
        top = folder if folder.startswith("/") else os.path.join(MISTER_ROOT, folder)
        top = top.rstrip("/")
        for dirpath, dirnames, filenames in os.walk(top):
            if dirpath[len(top):].count("/") >= max_depth:
                dirnames[:] = []
            for name in sorted(filenames):
                if not name.lower().endswith(".mgl"):
                    continue
                for p in mgl_paths(os.path.join(dirpath, name)):
                    rel = share_rel(p, share_dir)
                    if rel and unit_root(rel) not in units:
                        units.append(unit_root(rel))
    return units


def launch_paths(unit, files_dir, limit=8):
    """Paths under the share that start a cached game: the unit itself, or
    the loadable files inside a cached zip."""
    if not unit.lower().endswith(".zip"):
        return [unit]
    try:
        with zipfile.ZipFile(os.path.join(files_dir, unit)) as z:
            names = [n for n in z.namelist() if not n.endswith("/")]
    except (OSError, zipfile.BadZipFile):
        return []
    return [unit + "/" + n for n in names[:limit * 4]]


_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def menu_entries(units, systems, files_dir, share_dir, root=MISTER_ROOT):
    """menu path (_System/Name.mgl) -> MGL text for every cached game."""
    out, cores = {}, {}
    for unit in sorted(units):
        folder = system_of(unit)
        made = 0
        for game in launch_paths(unit, files_dir):
            system, slot = find_slot(systems, folder, game)
            if system is None:
                continue
            if system["rbf"] not in cores:
                cores[system["rbf"]] = resolve_rbf(system["rbf"], root)
            slot = variant_slot(cores[system["rbf"]], os.path.splitext(game)[1].lower(), slot)
            base = _BAD_NAME.sub("_", os.path.splitext(os.path.basename(game))[0]).strip() or "game"
            key = "_%s/%s.mgl" % (folder, base)
            n = 2
            while key in out:
                key = "_%s/%s (%d).mgl" % (folder, base, n)
                n += 1
            out[key] = mgl_text(system, slot, os.path.join(share_dir, game))
            made += 1
            if made >= 8:
                break
    return out


def parse_cue(text):
    names = []
    for line in text.splitlines():
        s = line.strip()
        if not s.upper().startswith("FILE "):
            continue
        rest = s[5:].strip()
        if rest.startswith('"'):
            end = rest.find('"', 1)
            name = rest[1:end] if end > 0 else rest[1:]
        else:
            name = rest.rsplit(None, 1)[0] if len(rest.split()) > 1 else rest
        if name:
            names.append(name)
    return names


def parse_gdi(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    names = []
    for l in lines[1:]:
        if '"' in l:
            a = l.find('"')
            b = l.find('"', a + 1)
            if b > a:
                names.append(l[a + 1:b])
        else:
            f = l.split()
            if len(f) >= 5:
                names.append(f[4])
    return names


def parse_m3u(text):
    return [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]


class Resolver:
    """Finds files under the share root with their real names (the server and
    exFAT ignore case, but bind targets and copies should use the real name)."""

    def __init__(self, root):
        self.root = root
        self._listings = {}

    def listing(self, rel_dir):
        if rel_dir not in self._listings:
            try:
                self._listings[rel_dir] = os.listdir(os.path.join(self.root, rel_dir) if rel_dir else self.root)
            except OSError:
                self._listings[rel_dir] = None
        return self._listings[rel_dir]

    def real(self, rel):
        rel = os.path.normpath(rel).lstrip("/")
        if os.path.exists(self.abspath(rel)):
            return rel  # names from MiSTer, PlayLog and cue sheets are used as given
        out = []
        for part in rel.split("/"):
            if part in ("", "."):
                continue
            names = self.listing("/".join(out))
            if names is None:
                return None
            if part in names:
                out.append(part)
                continue
            low = part.lower()
            match = [n for n in names if n.lower() == low]
            if not match:
                return None
            out.append(match[0])
        return "/".join(out)

    def abspath(self, rel):
        return os.path.join(self.root, rel)

    def isfile(self, rel):
        return os.path.isfile(self.abspath(rel))


def _clean_ref(ref):
    ref = ref.replace("\\", "/").strip()
    if not ref or ref.startswith("/") or ".." in ref.split("/"):
        return None
    return ref


# "(Disc 2)", "(Disc 2 of 4)", "[Disk B]", "(CD2)", as in Redump and No-Intro names.
# Also a bare "_disc2" / " Disc 2" / "-cd2" at the end of the name (before the extension).
_DISC_TAG = re.compile(r"\s*[\(\[](?:disc|disk|cd)\s*(?:\d{1,2}|[a-h])(?:\s+of\s+\d{1,2})?[\)\]]"
                       r"|[\s_.-](?:disc|disk|cd)[\s_]?\d{1,2}(?=\.[^.]+$)", re.I)


def disc_key(name):
    """The file name without its disc tag (lower case), or None if it has none."""
    if len(_DISC_TAG.findall(name)) != 1:
        return None
    return _DISC_TAG.sub("", name).lower()


def other_discs(res, real):
    """The other discs of a multi-disc game in the same folder, in name order."""
    folder, name = os.path.split(real)
    key = disc_key(name)
    if not key:
        return []
    names = res.listing(folder) or []
    return [os.path.join(folder, n) if folder else n for n in sorted(names)
            if n != name and disc_key(n) == key]


def unit_files(res, rel, depth=0, discs=False):
    """All files a game needs: the file itself plus tracks from cue/gdi/ccd,
    discs from m3u and, with discs=True, the game's other "(Disc N)" files.
    Raises FileNotFoundError when the game is missing."""
    real = res.real(rel)
    if real is None or not res.isfile(real):
        raise FileNotFoundError(rel)
    files = [real]
    if discs and depth == 0:
        for sib in other_discs(res, real):
            try:
                files.extend(unit_files(res, sib, depth + 1))
            except FileNotFoundError:
                pass
    ext = os.path.splitext(real)[1].lower()
    base = os.path.dirname(real)
    refs = []
    if ext in (".cue", ".gdi", ".m3u"):
        with open(res.abspath(real), "r", errors="replace") as fh:
            text = fh.read(1 << 20)
        refs = {".cue": parse_cue, ".gdi": parse_gdi, ".m3u": parse_m3u}[ext](text)
    elif ext == ".ccd":
        stem = os.path.splitext(os.path.basename(real))[0]
        refs = [stem + ".img", stem + ".sub"]
    for ref in refs:
        ref = _clean_ref(ref)
        if not ref:
            continue
        sub = os.path.normpath(os.path.join(base, ref)) if base else os.path.normpath(ref)
        if ext == ".m3u":
            if depth < 2:
                try:
                    files.extend(unit_files(res, sub, depth + 1))
                except FileNotFoundError:
                    log("m3u entry missing: %s" % sub)
            continue
        r = res.real(sub)
        if r and res.isfile(r):
            files.append(r)
        elif ext != ".ccd":
            log("track missing for %s: %s" % (real, sub))
    seen = set()
    return [f for f in files if not (f in seen or seen.add(f))]


def support_files(res, system, patterns, max_bytes):
    names = res.listing(system) or []
    out = []
    for name in sorted(names):
        rel = system + "/" + name
        low = name.lower()
        if not any(fnmatch.fnmatch(low, p.lower()) for p in patterns):
            continue
        try:
            if res.isfile(rel) and os.path.getsize(res.abspath(rel)) <= max_bytes:
                out.append(rel)
        except OSError:
            pass
    return out


# --------------------------------------------------------------------------
# Play statistics

@dataclass
class Candidate:
    unit: str
    name: str = ""
    last: float = 0.0
    plays: int = 0
    seconds: int = 0
    source: str = "playlog"
    pinned: bool = False
    cached: bool = False


def parse_time(s):
    if not s:
        return 0.0
    s = s.strip().replace("Z", "+00:00")
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?([+-]\d\d:\d\d)?$", s)
    if not m:
        return 0.0
    frac = ((m.group(2) or "") + "000000")[:7] if m.group(2) else ""  # 3.9 wants 6 digits
    try:
        return datetime.fromisoformat(m.group(1) + frac + (m.group(3) or "")).timestamp()
    except ValueError:
        return 0.0


def playlog_candidates(games, share_dir, menu_dir=""):
    out = {}
    for g in games:
        path = g.get("path", "")
        if menu_dir and path.lower().endswith(".mgl") and path.startswith(menu_dir + "/"):
            path = mgl_target(path) or path  # launched from the menu folder
        rel = share_rel(path, share_dir)
        if not rel:
            continue
        unit = unit_root(rel)
        c = out.get(unit)
        if c is None:
            c = out[unit] = Candidate(unit, g.get("name") or os.path.basename(unit))
        c.plays += int(g.get("plays") or 0)
        c.seconds += int(g.get("time") or 0)
        c.last = max(c.last, parse_time(g.get("lastPlayed")))
    return out


def fetch_playlog(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        data = json.load(r)
    return data.get("games") or []


def read_recents(config_dir, share_dir, days, per_list, exclude_ext, now=None):
    now = now or time.time()
    share_prefix = share_rel_prefix(share_dir)
    out = {}
    for path in glob.glob(os.path.join(config_dir, "*_recent_*.cfg")):
        try:
            mtime = os.path.getmtime(path)
            if days and now - mtime > days * 86400:
                continue
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            continue
        taken = 0
        for i in range(0, len(data) - RECENT_RECORD + 1, RECENT_RECORD):
            if taken >= per_list:
                break
            rec = data[i:i + RECENT_RECORD]
            d = rec[:1024].split(b"\0")[0].decode("utf-8", "replace")
            n = rec[1024:1280].split(b"\0")[0].decode("utf-8", "replace")
            if not d or not n:
                continue
            taken += 1
            if os.path.splitext(n)[1].lower().lstrip(".") in exclude_ext:
                continue
            if not (d + "/").startswith(share_prefix + "/"):
                continue
            rel = share_rel(d + "/" + n, share_dir)
            if not rel:
                continue
            unit = unit_root(rel)
            last = mtime - taken
            c = out.get(unit)
            if c is None or c.last < last:
                out[unit] = Candidate(unit, os.path.splitext(os.path.basename(unit))[0], last, 1, 0, "recents")
    return out


def share_rel_prefix(share_dir):
    share_dir = share_dir.rstrip("/")
    if share_dir.startswith(MISTER_ROOT + "/"):
        return share_dir[len(MISTER_ROOT) + 1:]
    return share_dir


def read_pins(path, share_dir):
    pins = []
    try:
        with open(path) as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                rel = share_rel(s, share_dir) if s.startswith("/") else s
                if rel:
                    pins.append(unit_root(rel))
    except OSError:
        pass
    return pins


def rank_key(rank, now):
    if rank == "plays":
        return lambda c: (c.plays, c.last)
    if rank == "time":
        return lambda c: (c.seconds, c.last)
    if rank == "score":
        def score(c):
            age_days = max(0.0, (now - c.last) / 86400.0) if c.last else 3650.0
            return ((c.seconds / 60.0 + 10.0 * c.plays) * 0.5 ** (age_days / 30.0), c.last)
        return score
    return lambda c: (c.last, c.plays)


def eligible(c, cfg, now):
    if c.pinned:
        return True
    sysname = system_of(c.unit).lower()
    inc = [s.lower() for s in cfg.list("include_systems")]
    exc = [s.lower() for s in cfg.list("exclude_systems")]
    if inc and sysname not in inc:
        return False
    if sysname in exc:
        return False
    low = c.unit.lower()
    if any(fnmatch.fnmatch(low, p.lower()) for p in cfg.list("exclude_paths")):
        return False
    if c.cached:
        # Already on the SD card: kept until space is needed (or keep_days
        # pass without it being played, when set). No re-copy churn when it
        # slips out of a recents list or PlayLog's thresholds.
        keep = cfg.int("keep_days")
        if keep and c.last and now - c.last > keep * 86400:
            return False
    elif c.source == "playlog":
        if c.plays < cfg.int("min_plays"):
            return False
        if c.seconds < cfg.int("min_minutes") * 60:
            return False
    days = cfg.int("recent_days")
    if days and c.last and now - c.last > days * 86400:
        return False
    return True


def choose(cands, cfg, sizes, support_size, budget, now):
    """Pick the games to keep. sizes(unit) -> bytes or None; support_size(system)
    -> bytes of that system's support files. Returns (desired, skipped)."""
    pinned = [c for c in cands if c.pinned]
    others = sorted((c for c in cands if not c.pinned and eligible(c, cfg, now)),
                    key=rank_key(cfg.str("rank"), now), reverse=True)
    min_size = cfg.int("min_size_mb") * 1024 * 1024
    max_games = cfg.int("max_games")
    desired, skipped = [], []
    total, count, systems = 0, 0, set()
    for c in pinned + others:
        size = sizes(c.unit)
        if size is None:
            skipped.append((c, "not on the share"))
            continue
        if not c.pinned:
            if size < min_size:
                continue
            if max_games and count >= max_games:
                skipped.append((c, "max_games reached"))
                continue
        sysname = system_of(c.unit)
        extra = 0 if sysname in systems else (support_size(sysname) or 0)
        if budget is not None and total + size + extra > budget:
            skipped.append((c, "does not fit"))
            continue
        desired.append(c)
        total += size + extra
        systems.add(sysname)
        if not c.pinned:
            count += 1
    return desired, skipped


# --------------------------------------------------------------------------
# Mounts

def _unescape(s):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


def mountinfo():
    """List of (target, fstype, root, devid) in mount order."""
    out = []
    try:
        with open("/proc/self/mountinfo") as fh:
            for line in fh:
                pre, _, post = line.partition(" - ")
                f = pre.split()
                p = post.split()
                out.append((_unescape(f[4]), p[0] if p else "", _unescape(f[3]), f[2]))
    except OSError:
        pass
    return out


def top_mount(path, info=None):
    info = info if info is not None else mountinfo()
    top = None
    for m in info:
        if m[0] == path:
            top = m
    return top


def mount_targets():
    return set(m[0] for m in mountinfo())


def run(cmd, cfg=None, timeout=60):
    if cfg is not None and cfg.dry:
        log("dry run: " + " ".join(cmd))
        return True
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        log("command failed: %s: %s" % (" ".join(cmd), e))
        return False
    if r.returncode != 0:
        log("command failed (%d): %s: %s" % (r.returncode, " ".join(cmd), r.stdout.strip()))
        return False
    return True


def bind(src, target, cfg):
    return run(["mount", "--bind", src, target], cfg)


def umount(target, cfg, lazy=False):
    return run(["umount"] + (["-l"] if lazy else []) + [target], cfg)


# --------------------------------------------------------------------------
# State

class State:
    def __init__(self, path):
        self.path = path
        self.data = {"units": {}, "support": {}, "failed": {}, "folders": {}}
        try:
            with open(path) as fh:
                d = json.load(fh)
            for k in self.data:
                self.data[k] = d.get(k, {})
        except (OSError, ValueError):
            pass

    @property
    def units(self):
        return self.data["units"]

    @property
    def support(self):
        return self.data["support"]

    @property
    def failed(self):
        return self.data["failed"]

    @property
    def folders(self):
        """system -> cached_folder name that may exist on the share or in the cache."""
        return self.data["folders"]

    def save(self):
        tmp = self.path + ".tmp"
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(tmp, "w") as fh:
            json.dump(self.data, fh, indent=1, sort_keys=True)
        os.replace(tmp, self.path)

    def size(self):
        """Bytes on the SD card. A file in several entries (the discs of one
        game cached from different discs) counts once."""
        sizes, other = {}, 0
        for e in list(self.units.values()) + list(self.support.values()):
            stats = e.get("stats")
            if not stats:
                other += e.get("size", 0)
                continue
            for rel, st in stats.items():
                sizes[rel] = st[0]
        return other + sum(sizes.values())

    def all_files(self):
        files = set()
        for u in self.units.values():
            files.update(u.get("files", []))
        for s in self.support.values():
            files.update(s.get("files", []))
        return files


# --------------------------------------------------------------------------
# Copying

class Paused(Exception):
    pass


_DISC_DEV = re.compile(r"^/dev/(sr\d+|sg\d+|scd\d+|cdrom|dvd)")


def disc_in_use():
    """True while a MiSTer program (Main, or the physical CD / DVD builds of
    it) has an optical drive open."""
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/comm" % pid) as fh:
                if not fh.read().startswith("MiSTer"):
                    continue
            fds = os.listdir("/proc/%s/fd" % pid)
        except OSError:
            continue
        for fd in fds:
            try:
                if _DISC_DEV.match(os.readlink("/proc/%s/fd/%s" % (pid, fd))):
                    return True
            except OSError:
                pass
    return False


def in_menu():
    """In the MiSTer menu with no optical drive in use."""
    try:
        with open(CORENAME_PATH) as fh:
            core = fh.read().strip()
    except OSError:
        core = ""
    return core in ("MENU", "") and not disc_in_use()


# RetroAchievements core names that differ from the standard core's CORENAME.
RA_CORE_NAMES = {"turbografx16": "TGFX16"}


def busy(cfg):
    """Why gamecache must leave the MiSTer alone right now, or "" if it may
    work. A drive in use and the quiet_cores always win, whatever
    copy_during_play says."""
    try:
        with open(CORENAME_PATH) as fh:
            core = fh.read().strip()
    except OSError:
        core = ""
    if disc_in_use():
        return "optical drive in use"
    if core in ("MENU", ""):
        return ""
    base = core
    if core.upper().startswith("RA_"):  # RetroAchievements cores (odelot's MiSTer_RA)
        base = RA_CORE_NAMES.get(core[3:].lower(), core[3:])
    if any(base.lower().startswith(q.lower()) for q in cfg.list("quiet_cores") if q):
        return "disc core running (%s)" % core
    if not cfg.bool("copy_during_play"):
        return "core running (%s)" % core
    return ""


def same_stat(a, b):
    return a[0] == b[0] and abs(a[1] - b[1]) <= 2


def local_changes(entry, files_dir):
    """Files of a cached game whose SD copy no longer matches what was copied
    from the share, because something (a computer core saving to its disk
    image) wrote to it. Those changes exist only on the SD card."""
    out = []
    for rel, rec in sorted(entry.get("stats", {}).items()):
        try:
            st = os.stat(os.path.join(files_dir, rel))
        except OSError:
            continue
        if not same_stat(rec, [st.st_size, int(st.st_mtime)]):
            out.append(rel)
    return out


def drop_cache(*files):
    """Copied data won't be read again soon: don't let it push MiSTer's own
    files out of its small RAM."""
    if not hasattr(os, "posix_fadvise"):
        return
    for f in files:
        try:
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError:
            pass


def copy_file(src, dst, cfg, should_stop, part=None):
    """Copy src to dst through a resumable partial file (kept outside the game
    tree, so half-copied files never show up offline)."""
    st = os.stat(src)
    want = [st.st_size, int(st.st_mtime)]
    part = part or dst + ".part"
    meta = part + ".src"
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.makedirs(os.path.dirname(part), exist_ok=True)
    pos = 0
    if os.path.exists(part):
        try:
            with open(meta) as fh:
                if same_stat(json.load(fh), want):
                    pos = os.path.getsize(part)
        except (OSError, ValueError):
            pos = 0
    if pos > st.st_size:
        pos = 0
    with open(meta, "w") as fh:
        json.dump(want, fh)
    limit = cfg.int("bwlimit_kb") * 1024
    started, done = time.monotonic(), 0
    buf = bytearray(CHUNK)  # one buffer for the whole copy
    view = memoryview(buf)
    with open(src, "rb", buffering=0) as fi, open(part, "r+b" if pos else "wb", buffering=0) as fo:
        fi.seek(pos)
        fo.seek(pos)
        fo.truncate()
        while True:
            if should_stop():
                raise Paused()
            n = fi.readinto(buf)
            if not n:
                break
            w = 0
            while w < n:
                w += fo.write(view[w:n])
            done += n
            drop_cache(fi, fo)
            if limit:
                ahead = done / float(limit) - (time.monotonic() - started)
                if ahead > 0:
                    time.sleep(ahead)
        os.fsync(fo.fileno())
        drop_cache(fi, fo)
    if os.path.getsize(part) != st.st_size:
        raise IOError("size mismatch after copy: %s" % src)
    os.utime(part, (st.st_atime, st.st_mtime))
    os.replace(part, dst)
    try:
        os.remove(meta)
    except OSError:
        pass
    return want


def remove_empty_dirs(path, stop):
    while path.startswith(stop + "/"):
        try:
            os.rmdir(path)
        except OSError:
            return
        path = os.path.dirname(path)


# --------------------------------------------------------------------------
# The cache

class Cache:
    def __init__(self, cfg, overrides=None):
        self.cfg = cfg
        self.overrides = overrides
        self.state = State(cfg.cache_dir + "/state.json")
        self.status = {"mode": "starting", "copying": None, "pending": [], "skipped": [],
                       "last_sync": None, "message": ""}
        self.stop_flag = False
        self.restart = False
        self.unreachable = 0
        # Set by an "offline" request, cleared by "online"; survives service restarts.
        self.forced_offline = os.path.exists(FORCED_OFFLINE_PATH)
        self.held = os.path.exists(HELD_PATH)
        self.last_mode = None
        self.warned = set()

    # -- environment ------------------------------------------------------

    def server(self):
        return self.cfg.str("server") or cifs_server()

    def reachable(self):
        host = self.server()
        if not host:
            return False
        try:
            socket.create_connection((host, 445), timeout=3).close()
            return True
        except OSError:
            return False

    def share_mount(self, info=None):
        m = top_mount(self.cfg.share_dir, info)
        if m is None:
            return None
        if m[1] == "cifs":
            return "cifs"
        if m[2].rstrip("/").endswith("/" + os.path.relpath(self.cfg.files_dir, MISTER_ROOT)):
            return "offline"
        return "other"

    def write_status(self):
        self.status["cache_bytes"] = self.state.size()
        self.status["cached_games"] = len(self.state.units)
        self.status["updated"] = time.time()
        try:
            os.makedirs(RUN_DIR, exist_ok=True)
            with open(STATUS_PATH + ".tmp", "w") as fh:
                json.dump(self.status, fh, indent=1)
            os.replace(STATUS_PATH + ".tmp", STATUS_PATH)
        except OSError:
            pass

    def should_stop(self):
        if self.stop_flag or os.path.exists(REQUEST_PATH):
            return True
        return bool(busy(self.cfg))

    # -- modes ------------------------------------------------------------

    def ensure_src_view(self):
        """A plain bind of the share root without the per-game binds on top,
        to read the real share files."""
        info = mountinfo()
        share = top_mount(self.cfg.share_dir, info)
        view = top_mount(SRC_VIEW, info)
        if share is None or share[1] != "cifs":
            return False
        if view is not None and view[3] == share[3] and view[2] == share[2]:
            return True
        if view is not None:
            umount(SRC_VIEW, None, lazy=True)
        os.makedirs(SRC_VIEW, exist_ok=True)
        return run(["mount", "--bind", self.cfg.share_dir, SRC_VIEW])

    def drop_binds(self, lazy=True):
        prefix = self.cfg.share_dir + "/"
        targets = [m[0] for m in mountinfo() if m[0].startswith(prefix)]
        for t in sorted(targets, key=len, reverse=True):
            umount(t, self.cfg, lazy=lazy)

    def go_offline(self):
        if not self.cfg.bool("offline_mode"):
            self.status["mode"] = "no share"
            return
        log("going offline: mounting the cache at %s" % self.cfg.share_dir)
        self.drop_binds()
        if top_mount(SRC_VIEW):
            umount(SRC_VIEW, None, lazy=True)
        while self.share_mount() == "cifs":
            if not umount(self.cfg.share_dir, self.cfg, lazy=True) or self.cfg.dry:
                break
        os.makedirs(self.cfg.files_dir, exist_ok=True)
        os.makedirs(self.cfg.share_dir, exist_ok=True)
        if self.share_mount() != "offline":
            bind(self.cfg.files_dir, self.cfg.share_dir, self.cfg)
        self.status["mode"] = "offline"

    def go_online(self):
        log("share reachable: switching back to the network share")
        if self.share_mount() == "offline":
            umount(self.cfg.share_dir, self.cfg)
        if self.cfg.dry:
            return
        if os.path.exists(CIFS_SCRIPT):
            run(["bash", CIFS_SCRIPT], timeout=180)
        if self.share_mount() == "cifs":
            self.status["mode"] = "online"
            self.unreachable = 0
            self.sync()
        else:
            log("share did not mount; staying offline")
            self.go_offline()

    def detect_mode(self, boot_wait=0):
        deadline = time.monotonic() + boot_wait
        while time.monotonic() < deadline and self.share_mount() != "cifs" and cifs_mount_running():
            time.sleep(2)
        sm = self.share_mount()
        if self.forced_offline and sm != "offline":
            self.go_offline()
        elif sm == "cifs":
            self.status["mode"] = "online"
        elif sm == "offline":
            self.status["mode"] = "offline"
        elif self.held:
            self.status["mode"] = "share unmounted by hand"
        elif self.state.units or self.state.support:
            self.go_offline()
        else:
            self.status["mode"] = "no share"
        self.last_mode = self.share_mount()
        log("mode: %s" % self.status["mode"])

    # -- sync ---------------------------------------------------------------

    def budget(self):
        os.makedirs(self.cfg.cache_dir, exist_ok=True)
        st = os.statvfs(self.cfg.cache_dir)
        free = st.f_bavail * st.f_frsize
        avail = self.state.size() + free - self.cfg.float("min_free_gb") * 1024 ** 3
        cap = self.cfg.float("max_size_gb") * 1024 ** 3
        return max(0, min(cap, avail) if cap > 0 else avail)

    def candidates(self, res, now):
        cfg = self.cfg
        cands, stats_ok = {}, True
        try:
            menu_dir = os.path.join(MISTER_ROOT, menu_name(cfg)) if menu_name(cfg) else ""
            cands.update(fold_view_paths(playlog_candidates(fetch_playlog(cfg.str("stats_url")),
                                                            cfg.share_dir, menu_dir), folder_name(cfg)))
        except Exception as e:  # noqa: BLE001 - any failure means no stats this round
            log("PlayLog stats unavailable: %s" % e)
            stats_ok = False
        if cfg.bool("use_recents"):
            recents = read_recents(MISTER_ROOT + "/config", cfg.share_dir, cfg.int("recents_days"),
                                   cfg.int("recents_per_list"),
                                   [e.lower() for e in cfg.list("recents_exclude_ext")], now)
            for unit, c in fold_view_paths(recents, folder_name(cfg)).items():
                if unit not in cands:
                    cands[unit] = c
        pins = [(u, "pin") for u in read_pins(cfg.cache_dir + "/pins.txt", cfg.share_dir)]
        folders = [f for f in cfg.list("pin_folders") if f.strip("/") != menu_name(cfg)]  # not our own
        pins += [(u, "favorite") for u in folder_units(folders, cfg.share_dir)]
        for unit, source in pins:
            unit = view_to_unit(unit, folder_name(cfg))
            c = cands.get(unit) or Candidate(unit, os.path.basename(unit), source=source)
            c.pinned = True
            cands[unit] = c
        # Real names, so case differences don't make duplicates.
        out = {}
        for unit, c in cands.items():
            if unit in self.state.units:
                out.setdefault(unit, c)
                continue
            real = res.real(unit)
            if real is None:
                out.setdefault(unit, c)
                continue
            c.unit = real
            prev = out.get(real)
            if prev is None:
                out[real] = c
            else:
                prev.pinned = prev.pinned or c.pinned
                prev.plays += c.plays if c.source == "playlog" else 0
                prev.seconds += c.seconds
                prev.last = max(prev.last, c.last)
        # Cached games stay candidates even when no source lists them now.
        moved = False
        for unit, e in self.state.units.items():
            c = out.get(unit)
            if c is None:
                c = out[unit] = Candidate(unit, e.get("name") or os.path.basename(unit),
                                          e.get("last") or e.get("cached_at", 0), source="cached")
            elif c.last > e.get("last", 0):
                e["last"] = c.last
                moved = True
            c.cached = True
            if local_changes(e, cfg.files_dir):
                c.pinned = True  # changed on the SD card: never dropped to make room
                c.source = "modified on SD"
        if moved and not cfg.dry:
            self.state.save()  # only when a cached game was played again
        return list(out.values()), stats_ok

    def sync(self):
        cfg = self.cfg
        if self.share_mount() != "cifs" or not self.ensure_src_view():
            return
        res = Resolver(SRC_VIEW)
        now = time.time()
        cands, stats_ok = self.candidates(res, now)
        files_memo, support_memo = {}, {}

        def unit_files_of(unit):
            if unit not in files_memo:
                try:
                    files = unit_files(res, unit, discs=cfg.bool("other_discs"))
                    files_memo[unit] = (files, sum(os.path.getsize(res.abspath(f)) for f in files))
                except (OSError, FileNotFoundError):
                    files_memo[unit] = None
            return files_memo[unit]

        def size_of(unit):
            u = self.state.units.get(unit)
            if u:
                return u.get("size", 0)
            r = unit_files_of(unit)
            return r[1] if r else None

        def support_of(system):
            if system not in support_memo:
                files = support_files(res, system, cfg.list("support_files"),
                                      cfg.int("support_max_mb") * 1024 * 1024)
                support_memo[system] = (files, sum(os.path.getsize(res.abspath(f)) for f in files))
            return support_memo[system]

        def support_size(system):
            if system in self.state.support:
                return self.state.support[system].get("size", 0)
            return support_of(system)[1]

        desired, skipped = choose(cands, cfg, size_of, support_size, self.budget(), now)
        want = [c.unit for c in desired]
        want_set = set(want)
        self.status["skipped"] = [[c.unit, why] for c, why in skipped][:50]

        # Evict what fell out of the ranking.
        if stats_ok and cfg.bool("evict"):
            for unit in [u for u in self.state.units if u not in want_set]:
                self.evict(unit)
            keep_systems = set(system_of(u) for u in self.state.units) | set(system_of(u) for u in want)
            for system in [s for s in self.state.support if s not in keep_systems]:
                self.evict_support(system)

        if stats_ok:
            self.prune_partials(want, unit_files_of, support_of)

        # Recopy games that changed on the share.
        if cfg.bool("refresh_changed"):
            for unit in [u for u in self.state.units if u in want_set]:
                if self.changed(res, self.state.units[unit]):
                    log("changed on the share, recopying: %s" % unit)
                    self.evict(unit)

        self.apply_binds()  # games already cached are used while the rest copy

        def incomplete(unit):
            """A cached disc whose other discs aren't cached with it yet (cached
            before other_discs was on, or a disc added to the share since)."""
            if not cfg.bool("other_discs") or not disc_key(os.path.basename(unit)):
                return False
            r = unit_files_of(unit)
            return bool(r) and not set(r[0]) <= set(self.state.units[unit].get("files", []))

        pending = [u for u in want if u not in self.state.units or incomplete(u)]
        self.status["pending"] = pending
        self.write_status()
        for unit in pending:
            if self.should_stop():
                break
            fail = self.state.failed.get(unit)
            if fail and now - fail.get("at", 0) < FAIL_RETRY_SECONDS:
                continue
            r = unit_files_of(unit)
            if not r:
                continue
            system = system_of(unit)
            if system not in self.state.support:
                sfiles, _ = support_of(system)
                if not self.cache_files(sfiles, support=system):
                    break
            name = next((c.name for c in desired if c.unit == unit), unit)
            if not self.cache_files(r[0], unit=unit, name=name):
                break
            self.status["pending"] = [u for u in want if u not in self.state.units]
            self.write_status()

        if cfg.bool("use_cache_online"):
            self.apply_binds()
        else:
            self.drop_binds()
        self.status["last_sync"] = time.time()
        self.status["pending"] = [u for u in want if u not in self.state.units]
        self.status["copying"] = None
        self.write_status()

    def prune_partials(self, want, unit_files_of, support_of):
        """Delete half-copied files no wanted game needs any more (a copy cut
        off by a reboot, then the game dropped out of the ranking)."""
        root = self.cfg.partial_dir
        parts = []
        for d, _, names in os.walk(root):
            parts += [os.path.join(d, n) for n in names if n.endswith(".part")]
        if not parts:
            return
        keep = set(self.state.all_files())
        for unit in want:
            if unit in self.state.units and not disc_key(os.path.basename(unit)):
                continue  # cached whole (a disc may still be missing its other discs)
            r = unit_files_of(unit)
            if r is None:
                return  # share unreadable for a wanted game: keep everything
            keep.update(r[0])
            system = system_of(unit)
            if system not in self.state.support:
                keep.update(support_of(system)[0])
        for part in parts:
            rel = os.path.relpath(part, root)[:-len(".part")]
            if rel in keep:
                continue
            if self.cfg.dry:
                log("dry run: delete partial copy %s" % rel)
                continue
            log("deleting partial copy no longer wanted: %s" % rel)
            for p in (part, part + ".src"):
                try:
                    os.remove(p)
                except OSError:
                    pass
            remove_empty_dirs(os.path.dirname(part), root)

    def changed(self, res, entry):
        for rel, rec in entry.get("stats", {}).items():
            try:
                st = os.stat(res.abspath(rel))
            except OSError:
                return False  # gone or unreadable on the share: keep the copy
            if not same_stat(rec, [st.st_size, int(st.st_mtime)]):
                return True
        return False

    def cache_files(self, files, unit=None, support=None, name=""):
        cfg = self.cfg
        label = unit or ("support files for " + support)
        stats, total = {}, 0
        for i, rel in enumerate(files):
            dst = os.path.join(cfg.files_dir, rel)
            src = os.path.join(SRC_VIEW, rel)
            self.status["copying"] = {"unit": label, "file": rel, "index": i + 1, "count": len(files)}
            self.write_status()
            if cfg.dry:
                log("dry run: copy %s" % rel)
                stats[rel] = [os.path.getsize(src), 0]
                continue
            try:
                have = os.stat(dst) if os.path.exists(dst) else None
                srcst = os.stat(src)
                if have and same_stat([have.st_size, int(have.st_mtime)], [srcst.st_size, int(srcst.st_mtime)]):
                    stats[rel] = [srcst.st_size, int(srcst.st_mtime)]  # finished earlier or shared
                else:
                    log("copying %s" % rel)
                    stats[rel] = copy_file(src, dst, cfg, self.should_stop,
                                           os.path.join(cfg.partial_dir, rel + ".part"))
                total += stats[rel][0]
            except Paused:
                log("copy paused (core running or a request came in): %s" % rel)
                return False
            except OSError as e:
                log("copy failed for %s: %s" % (label, e))
                if unit:
                    self.state.failed[unit] = {"at": time.time(), "error": str(e)}
                    self.state.save()
                return True  # move on to the next game
        entry = {"files": files, "stats": stats, "size": total, "cached_at": time.time()}
        if cfg.dry:
            return True
        if unit:
            entry["name"] = name
            entry["system"] = system_of(unit)
            self.state.units[unit] = entry
            self.state.failed.pop(unit, None)
            log("cached %s (%.1f MB)" % (unit, total / 1048576.0))
        else:
            self.state.support[support] = entry
        self.state.save()
        self.apply_binds(files)  # use it right away, not at the end of a long sync
        if unit:
            self.update_views()
            self.update_menu()
        return True

    def apply_binds(self, files=None):
        if self.share_mount() != "cifs" or not self.cfg.bool("use_cache_online"):
            return
        targets = mount_targets()
        for rel in sorted(self.state.all_files() if files is None else files):
            target = os.path.join(self.cfg.share_dir, rel)
            src = os.path.join(self.cfg.files_dir, rel)
            if target in targets or not os.path.exists(src):
                continue
            if not os.path.exists(target):
                continue  # gone from the share; keep the copy for offline use
            bind(src, target, self.cfg)

    def unbind_files(self, files):
        targets = mount_targets()
        for rel in files:
            target = os.path.join(self.cfg.share_dir, rel)
            while target in targets:
                if not umount(target, self.cfg, lazy=True) or self.cfg.dry:
                    break
                targets = mount_targets()

    def delete_files(self, files):
        keep = set()
        for u in self.state.units.values():
            keep.update(u.get("files", []))
        for s in self.state.support.values():
            keep.update(s.get("files", []))
        for rel in files:
            if rel in keep:
                continue
            path = os.path.join(self.cfg.files_dir, rel)
            if self.cfg.dry:
                log("dry run: delete %s" % rel)
                continue
            part = os.path.join(self.cfg.partial_dir, rel + ".part")
            for p in (path, part, part + ".src"):
                try:
                    os.remove(p)
                except OSError:
                    pass
            remove_empty_dirs(os.path.dirname(path), self.cfg.files_dir)
            remove_empty_dirs(os.path.dirname(part), self.cfg.partial_dir)

    def evict(self, unit, force=False):
        entry = self.state.units.get(unit)
        if not entry:
            return
        changed = local_changes(entry, self.cfg.files_dir)
        if changed and not force:
            if unit not in self.warned:
                self.warned.add(unit)
                log("keeping %s: changed on the SD card since it was copied (%s). Copy it back to the share "
                    "to keep the changes, or 'gamecache.sh evict --force' to discard them."
                    % (unit, ", ".join(os.path.basename(f) for f in changed)))
            return
        log("removing %s%s" % (unit, " (discarding changes made on the SD card)" if changed else ""))
        files = entry.get("files", [])
        shared = set()
        for u, e in self.state.units.items():
            if u != unit:
                shared.update(e.get("files", []))
        if self.share_mount() == "cifs":
            self.unbind_files([f for f in files if f not in shared])  # other discs may still use them
        if self.cfg.dry:
            return
        del self.state.units[unit]
        self.delete_files(files)
        self.state.save()

    def evict_support(self, system):
        entry = self.state.support.get(system)
        if not entry:
            return
        files = entry.get("files", [])
        if self.share_mount() == "cifs":
            self.unbind_files(files)
        if self.cfg.dry:
            return
        del self.state.support[system]
        self.delete_files(files)
        self.state.save()

    # -- cached folders -------------------------------------------------------

    def update_views(self):
        """Keep a <system>/<cached_folder> folder of links to the cached games,
        a tmpfs tree bind-mounted on an empty folder (on the share when
        online, in the cache when offline). Only call it when the share
        answers, or offline: it touches share paths."""
        cfg = self.cfg
        mode = self.share_mount()
        if mode not in ("cifs", "offline") or cfg.dry:
            return
        if mode == "cifs" and not self.ensure_src_view():
            return
        name = folder_name(cfg)
        want = view_entries(self.state.units, name)
        folders = self.state.folders
        targets = mount_targets()
        before = dict(folders)
        warned = self.__dict__.setdefault("_view_warned", set())

        for system, used in list(folders.items()):
            if system in want and used == name:
                continue
            mp = os.path.join(cfg.share_dir, system, used)
            while mp in targets:
                if not umount(mp, cfg, lazy=True):
                    break
                targets = mount_targets()
            shutil.rmtree(os.path.join(VIEWS_DIR, system), ignore_errors=True)
            try:
                os.rmdir(os.path.join(cfg.files_dir, system, used))
                remove_empty_dirs(os.path.join(cfg.files_dir, system), cfg.files_dir)
            except OSError:
                pass
            if mode == "cifs":  # the share's empty folder can only go while it's mounted
                try:
                    os.rmdir(os.path.join(SRC_VIEW, system, used))
                except FileNotFoundError:
                    pass
                except OSError as e:
                    log("left %s/%s on the share: %s" % (system, used, e))
                del folders[system]
                log("removed the %s folder from %s" % (used, system))

        for system, rests in sorted(want.items()):
            sync_links(os.path.join(VIEWS_DIR, system), rests, os.path.join(cfg.share_dir, system))
            mp = os.path.join(cfg.share_dir, system, name)
            if mp in targets:
                continue
            backing = os.path.join(SRC_VIEW if mode == "cifs" else cfg.files_dir, system, name)
            try:
                if os.path.lexists(backing):
                    if not os.path.isdir(backing) or os.path.islink(backing) or os.listdir(backing):
                        if backing not in warned:
                            warned.add(backing)
                            log("not using %s/%s: something else is already there" % (system, name))
                        continue
                else:
                    os.makedirs(backing)
            except OSError as e:
                if backing not in warned:  # e.g. a read-only share: say so once
                    warned.add(backing)
                    log("can't make %s/%s: %s" % (system, name, e))
                continue
            folders[system] = name
            if bind(os.path.join(VIEWS_DIR, system), mp, cfg):
                log("%s/%s lists %d cached files" % (system, name, len(rests)))

        if folders != before:
            self.state.save()
        self.status["folders"] = sorted(s for s in want if folders.get(s) == name)

    def update_menu(self):
        """Keep the main menu folder of MGL launchers in step with the cache.
        Only .mgl files and empty folders inside it are ever removed."""
        cfg = self.cfg
        if cfg.dry:
            return
        name = menu_name(cfg)
        want = menu_entries(self.state.units, load_systems(), cfg.files_dir, cfg.share_dir) if name else {}
        sig = (name, hash(tuple(sorted(want.items()))))
        if sig == self.__dict__.get("_menu_sig"):
            return  # nothing changed since the last write
        used = self.state.data.get("menu") or ""
        roots = [r for r in {used, name} if r]
        for r in roots:
            root = os.path.join(MISTER_ROOT, r)
            keep = want if r == name else {}
            for dirpath, dirs, files in os.walk(root, topdown=False):
                for f in files:
                    path = os.path.join(dirpath, f)
                    if f.lower().endswith(".mgl") and os.path.relpath(path, root) not in keep:
                        try:
                            os.remove(path)
                        except OSError:
                            pass
                try:
                    if not os.listdir(dirpath):
                        os.rmdir(dirpath)
                except OSError:
                    pass
        written = 0
        for rel, text in want.items():
            path = os.path.join(MISTER_ROOT, name, rel)
            try:
                with open(path) as fh:
                    if fh.read() == text:
                        continue
            except OSError:
                pass
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as fh:
                    fh.write(text)
                written += 1
            except OSError as e:
                log("can't write %s: %s" % (path, e))
        if written:
            log("menu %s: %d launchers (%d new or changed)" % (name, len(want), written))
        if used != name:
            self.state.data["menu"] = name
            self.state.save()
        self._menu_sig = sig

    # -- main loop ----------------------------------------------------------

    def handle_request(self):
        try:
            with open(REQUEST_PATH) as fh:
                req = fh.read().strip()
            os.remove(REQUEST_PATH)
        except OSError:
            return
        log("request: %s" % req)
        if req == "offline":
            self.set_held(False)
            self.set_forced_offline(True)
            self.go_offline()
        elif req == "online":
            self.set_held(False)
            self.set_forced_offline(False)
            self.go_online()
        elif req.startswith("evict! "):
            self.evict(view_to_unit(req[7:], folder_name(self.cfg)), force=True)
            self.write_status()
        elif req.startswith("evict "):
            self.evict(view_to_unit(req[6:], folder_name(self.cfg)))
            self.write_status()

    def set_held(self, on):
        self.held = on
        try:
            if on:
                open(HELD_PATH, "w").close()
            elif os.path.exists(HELD_PATH):
                os.remove(HELD_PATH)
        except OSError:
            pass

    def set_forced_offline(self, on):
        self.forced_offline = on
        try:
            if on:
                open(FORCED_OFFLINE_PATH, "w").close()
            elif os.path.exists(FORCED_OFFLINE_PATH):
                os.remove(FORCED_OFFLINE_PATH)
        except OSError:
            pass

    def tick(self, full=True):
        cfg = self.cfg
        self.handle_request()
        why = busy(cfg)
        if self.unreachable == 0 and not disc_in_use():
            # Binding cached games is a few mount calls and no copying, so it
            # happens right away, even while a quiet core runs: a game started
            # soon after boot would otherwise leave every game loading from the
            # share until the next sync in the menu.
            self.apply_binds()
        if why:
            self.status["paused"] = why
            self.write_status()
            return
        self.status["paused"] = ""
        mode = self.share_mount()
        if mode is None and self.last_mode == "cifs" and not self.held:
            # The share went away under us without gamecache doing it:
            # cifs_umount.sh or a plain umount. Respect that.
            log("the share was unmounted by hand: leaving it alone until it is mounted again "
                "(cifs_mount.sh) or 'gamecache.sh online'")
            self.set_held(True)
            if top_mount(SRC_VIEW):
                umount(SRC_VIEW, None, lazy=True)  # drop our hold on the CIFS connection too
        elif mode == "cifs" and self.held:
            log("the share is mounted again")
            self.set_held(False)
        if mode == "cifs":
            self.status["mode"] = "online"
            if cfg.bool("auto_offline") and not self.reachable():
                self.unreachable += 1
                log("share server not answering (%d/3)" % self.unreachable)
                if self.unreachable >= 3 and in_menu():
                    self.go_offline()
                return
            self.unreachable = 0
            if full:
                self.sync()
                self.update_views()
                self.update_menu()
        elif mode == "offline":
            self.status["mode"] = "offline (manual)" if self.forced_offline else "offline"
            if cfg.bool("auto_reconnect") and not self.forced_offline and in_menu() and self.reachable():
                self.go_online()
            self.update_views()
            self.update_menu()
        elif self.held:
            self.status["mode"] = "share unmounted by hand"
        else:
            self.status["mode"] = "no share"
            if cfg.bool("offline_mode") and (self.state.units or self.state.support) and not cifs_mount_running():
                self.go_offline()
        self.last_mode = self.share_mount()
        self.write_status()

    def loop(self, once=False):
        def stop(*_):
            self.stop_flag = True
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        last_core, full, last_full = None, True, 0.0
        code, seen = code_stamp(), None
        while not self.stop_flag:
            self.cfg = Config(overrides=self.overrides)
            full = full or time.time() - last_full >= self.cfg.int("sync_interval")
            # tick() does nothing while a core runs, so a full check waits for the menu
            ran = full and not busy(self.cfg)
            try:
                self.tick(full)
            except Exception as e:  # noqa: BLE001 - keep the daemon alive
                log("error: %r" % e)
            if ran:
                full, last_full = False, time.time()
            if once:
                return
            now_code = code_stamp()
            if now_code != code:
                # An update (Downloader, update_all, the install command) replaced
                # this file. Restart on it once it has stayed the same for a whole
                # check and the menu is showing, so no copy or game is cut short.
                if now_code == seen and in_menu() and code_ok():
                    log("new version installed: restarting")
                    self.restart = True
                    return
                seen = now_code
            wake = _mtime(WAKE_PATH)
            deadline = time.monotonic() + max(10, self.cfg.int("check_interval"))
            while not self.stop_flag and time.monotonic() < deadline:
                time.sleep(2)
                core = _corename()
                if core != last_core:
                    entered_menu = core == "MENU" and last_core is not None
                    last_core = core
                    if entered_menu:
                        time.sleep(5)
                        full = True
                        break
                if _mtime(WAKE_PATH) != wake or os.path.exists(REQUEST_PATH):
                    full = True
                    break


def code_stamp():
    try:
        st = os.stat(os.path.abspath(__file__))
        return (st.st_size, st.st_mtime)
    except OSError:
        return None


def code_ok():
    """The file on disk is complete Python (not a half-written download)."""
    path = os.path.abspath(__file__)
    try:
        with open(path, "rb") as fh:
            compile(fh.read(), path, "exec")
        return True
    except (OSError, SyntaxError, ValueError) as e:
        log("not restarting on %s: %s" % (path, e))
        return False


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _corename():
    try:
        with open(CORENAME_PATH) as fh:
            return fh.read().strip()
    except OSError:
        return ""


def cifs_mount_running():
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as fh:
                if b"cifs_mount.sh" in fh.read():
                    return True
        except OSError:
            pass
    return False


# --------------------------------------------------------------------------
# Commands

def daemon_pid():
    try:
        with open(PID_PATH) as fh:
            pid = int(fh.read().strip())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def take_lock():
    os.makedirs(RUN_DIR, exist_ok=True)
    fh = open(LOCK_PATH, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return None
    return fh


def lighten():
    """Stay out of the way: lowest CPU priority, idle I/O priority, and off
    CPU 1, where MiSTer Main pins itself."""
    try:
        os.nice(19 - os.nice(0))
    except OSError:
        pass
    try:
        if len(os.sched_getaffinity(0)) > 1:
            os.sched_setaffinity(0, {0})
    except (AttributeError, OSError, ValueError):
        pass
    if shutil.which("ionice"):
        run(["ionice", "-c", "3", "-p", str(os.getpid())])


def cmd_daemon(args):
    lock = take_lock()
    if lock is None:
        print("gamecache is already running")
        return 1
    with open(PID_PATH, "w") as fh:
        fh.write(str(os.getpid()))
    lighten()
    overrides = {"dry_run": "yes"} if "--dry-run" in args else None
    cfg = Config(overrides=overrides)
    cache = Cache(cfg, overrides)
    os.makedirs(cfg.files_dir, exist_ok=True)
    once = "--once" in args
    log("gamecache %s started%s" % (VERSION, " (dry run)" if cfg.dry else ""))
    cache.detect_mode(0 if once else cfg.int("offline_wait"))
    cache.write_status()
    cache.loop(once=once)
    if cache.restart:
        lock.close()
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__), "daemon"])
    log("gamecache stopped")
    try:
        os.remove(PID_PATH)
    except OSError:
        pass
    return 0


def cmd_service(args):
    action = args[0] if args else "status"
    if action == "start":
        if daemon_pid():
            print("gamecache service already running")
            return 0
        env = dict(os.environ)
        env.pop("MREXT_APP_PATH", None)
        with open(os.devnull, "rb") as dn_in, open(os.devnull, "wb") as dn_out:
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "daemon"],
                             stdin=dn_in, stdout=dn_out, stderr=dn_out, env=env,
                             start_new_session=True, close_fds=True)
        for _ in range(20):
            time.sleep(0.25)
            if daemon_pid():
                print("gamecache service running")
                return 0
        print("gamecache service did not start; see " + LOG_PATH)
        return 1
    if action == "stop":
        pid = daemon_pid()
        if not pid:
            print("gamecache service not running")
            return 0
        os.kill(pid, signal.SIGTERM)
        for _ in range(60):
            time.sleep(0.5)
            if not daemon_pid():
                print("gamecache service stopped")
                return 0
        print("gamecache service did not stop")
        return 1
    if action == "restart":
        cmd_service(["stop"])
        return cmd_service(["start"])
    print("gamecache service %s" % ("running" if daemon_pid() else "not running"))
    return 0


def human(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%.0f %s" if unit in ("B", "KB") else "%.1f %s") % (n, unit)
        n /= 1024


def cmd_status(args):
    cfg = Config()
    state = State(cfg.cache_dir + "/state.json")
    try:
        with open(STATUS_PATH) as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        st = {}
    pid = daemon_pid()
    print("gamecache %s: service %s, mode %s" % (VERSION, "running" if pid else "NOT running",
                                                 st.get("mode", "unknown")))
    try:
        vfs = os.statvfs(cfg.cache_dir)
        free = vfs.f_bavail * vfs.f_frsize
    except OSError:
        free = 0
    cap = cfg.float("max_size_gb")
    print("cache: %s in %d games (cap %s), SD free %s (keeping %s GB free)" % (
        human(state.size()), len(state.units), ("%g GB" % cap) if cap else "none", human(free),
        cfg.str("min_free_gb")))
    if st.get("copying"):
        c = st["copying"]
        print("copying: %s (file %s of %s)" % (c.get("unit"), c.get("index"), c.get("count")))
    if st.get("pending"):
        why = busy(cfg)
        print("waiting to copy: %d games%s" % (len(st["pending"]), " (paused: %s)" % why if why else ""))
    modified = [u for u, e in state.units.items() if local_changes(e, cfg.files_dir)]
    if modified:
        print("changed on the SD card: %d game%s (kept, never removed; copy back to the share to keep the "
              "changes):" % (len(modified), "" if len(modified) == 1 else "s"))
        for u in modified:
            print("  " + u)
    if st.get("folders"):
        name = folder_name(cfg)
        print("cached folders: %s" % ", ".join("%s/%s" % (s, name) for s in st["folders"]))
    if st.get("last_sync"):
        print("last check: %s" % time.strftime("%Y-%m-%d %H:%M", time.localtime(st["last_sync"])))
    if "--all" in args or "list" in args:
        print()
        rows = sorted(state.units.items(), key=lambda kv: kv[1].get("cached_at", 0), reverse=True)
        for unit, u in rows:
            print("  %9s  %s" % (human(u.get("size")), unit))
        for unit in st.get("pending", []):
            print("  %9s  %s" % ("pending", unit))
        for s, u in sorted(state.support.items()):
            print("  %9s  %s (support files)" % (human(u.get("size")), s))
        for unit, f in state.failed.items():
            print("  %9s  %s: %s" % ("failed", unit, f.get("error")))
    return 0


def cmd_plan(args):
    """Show what a sync would keep, without changing anything."""
    cfg = Config()
    cache = Cache(cfg)
    root = SRC_VIEW if top_mount(SRC_VIEW) else cfg.share_dir
    if cache.share_mount() == "offline":
        print("offline: the plan needs the share")
        return 1
    res = Resolver(root)
    now = time.time()
    cands, stats_ok = cache.candidates(res, now)
    memo = {}

    def size_of(unit):
        if unit in cache.state.units:
            return cache.state.units[unit].get("size", 0)
        if unit not in memo:
            try:
                memo[unit] = sum(os.path.getsize(res.abspath(f)) for f in unit_files(res, unit, discs=cfg.bool("other_discs")))
            except (OSError, FileNotFoundError):
                memo[unit] = None
        return memo[unit]

    def support_size(system):
        files = support_files(res, system, cfg.list("support_files"), cfg.int("support_max_mb") * 1048576)
        return sum(os.path.getsize(res.abspath(f)) for f in files)

    budget = cache.budget()
    desired, skipped = choose(cands, cfg, size_of, support_size, budget, now)
    print("budget %s, PlayLog stats %s, %d candidates" % (human(budget), "ok" if stats_ok else "UNAVAILABLE",
                                                           len(cands)))
    total = 0
    for c in desired:
        size = size_of(c.unit) or 0
        total += size
        flag = "cached" if c.unit in cache.state.units else "copy"
        print("  keep  %-6s %9s  %s  [%s%s]" % (flag, human(size), c.unit, c.source, ", pinned" if c.pinned else ""))
    for unit in cache.state.units:
        if unit not in set(c.unit for c in desired):
            print("  drop         %9s  %s" % (human(cache.state.units[unit].get("size")), unit))
    for c, why in skipped:
        print("  skip  %s: %s" % (c.unit, why))
    print("total kept: %s" % human(total))
    return 0


def poke(request=None):
    os.makedirs(RUN_DIR, exist_ok=True)
    if request:
        with open(REQUEST_PATH, "w") as fh:
            fh.write(request)
    with open(WAKE_PATH, "w") as fh:
        fh.write(str(time.time()))


def cmd_pin(args, add=True):
    cfg = Config()
    path = " ".join(args).strip()
    if not path or path == "last":
        try:
            games = fetch_playlog(cfg.str("stats_url"))
        except Exception as e:  # noqa: BLE001
            print("PlayLog stats unavailable: %s" % e)
            return 1
        games = [g for g in games if share_rel(g.get("path", ""), cfg.share_dir)]
        if not games:
            print("no games from the share in PlayLog yet")
            return 1
        path = max(games, key=lambda g: parse_time(g.get("lastPlayed"))).get("path")
    rel = share_rel(path, cfg.share_dir) if path.startswith("/") else path
    if not rel:
        print("not on the share: %s" % path)
        return 1
    unit = view_to_unit(unit_root(rel), folder_name(cfg))
    pins_path = cfg.cache_dir + "/pins.txt"
    pins = read_pins(pins_path, cfg.share_dir)
    if add and unit not in pins:
        pins.append(unit)
    elif not add:
        pins = [p for p in pins if p != unit]
    os.makedirs(cfg.cache_dir, exist_ok=True)
    with open(pins_path, "w") as fh:
        fh.write("# One game per line, as a path under the share (or a full /media/fat/cifs/games path).\n")
        fh.writelines(p + "\n" for p in pins)
    print("%s %s" % ("pinned" if add else "unpinned", unit))
    poke()
    return 0


def cmd_install(args):
    if not os.path.exists(INI_PATH):
        with open(INI_PATH, "w") as fh:
            fh.write(DEFAULT_INI)
        print("wrote " + INI_PATH)
    try:
        with open(USER_STARTUP) as fh:
            text = fh.read()
    except OSError:
        text = "#!/bin/sh\n"
    if STARTUP_MARK not in text:
        if not text.endswith("\n"):
            text += "\n"
        text += ('\n%s\n[[ -e "%s" ]] && "%s" service $1\n' % (STARTUP_MARK, WRAPPER, WRAPPER))
        with open(USER_STARTUP, "w") as fh:
            fh.write(text)
        print("added the boot entry to " + USER_STARTUP)
    # A restart picks up new code when install is run again to update.
    return cmd_service(["restart" if daemon_pid() else "start"])


def cmd_uninstall(args):
    cmd_service(["stop"])
    cfg = Config()
    try:
        with open(USER_STARTUP) as fh:
            lines = fh.read().split("\n")
        out, skip = [], False
        for line in lines:
            if line.strip() == STARTUP_MARK:
                skip = True
                continue
            if skip:
                skip = False
                if "gamecache" in line:
                    continue
            out.append(line)
        with open(USER_STARTUP, "w") as fh:
            fh.write("\n".join(out))
        print("removed the boot entry")
    except OSError:
        pass
    cache = Cache(cfg)
    cache.drop_binds(lazy=True)
    online = cache.share_mount() == "cifs"
    for system, used in list(cache.state.folders.items()):
        for d in ([os.path.join(cfg.share_dir, system, used)] if online else []) + \
                [os.path.join(cfg.files_dir, system, used)]:
            try:
                os.rmdir(d)
            except OSError:
                pass
        if online:
            del cache.state.folders[system]
    if online:
        cache.state.save()
    shutil.rmtree(VIEWS_DIR, ignore_errors=True)
    cfg.values["menu_folder"] = ""  # remove the menu launchers
    cache.update_menu()
    if top_mount(SRC_VIEW):
        umount(SRC_VIEW, None, lazy=True)
    print("binds removed. The cached games are still in %s (delete it to free the space)." % cfg.cache_dir)
    return 0


USAGE = """gamecache %s: SD card copies of the games you play from the network share.

  gamecache.sh                 status, and check for new games now
  gamecache.sh status [--all]  status (--all lists every cached game)
  gamecache.sh plan            what would be cached or removed, without doing it
  gamecache.sh sync            check now
  gamecache.sh pin [PATH|last] always keep a game (last = the last game played)
  gamecache.sh unpin PATH
  gamecache.sh evict [--force] PATH
                               remove one game now (it may come back if it still ranks);
                               --force also discards changes made to it on the SD card
  gamecache.sh offline|online  switch between the cache and the share now
  gamecache.sh service start|stop|restart|status
  gamecache.sh install|uninstall
  gamecache.sh daemon [--once] [--dry-run]

Settings: %s   Log: %s""" % (VERSION, INI_PATH, LOG_PATH)


def installed():
    try:
        with open(USER_STARTUP) as fh:
            return any(l.strip() == STARTUP_MARK for l in fh)
    except OSError:
        return False


def main(argv):
    if not argv and not installed():
        # First run, e.g. from the Scripts menu after Downloader or update_all
        # put the files on the SD card: set it up.
        print("gamecache %s: first run, installing\n" % VERSION)
        code = cmd_install([])
        print("\nInstalled. Settings: %s\nIt starts at every boot. Run gamecache again for its status." % INI_PATH)
        return code
    if not argv:
        cmd_status(["--all"])
        if daemon_pid():
            poke()
            print("\nchecking for new games now")
        return 0
    cmd, args = argv[0], argv[1:]
    if cmd in ("-service", "service"):
        return cmd_service(args)
    if cmd == "daemon":
        return cmd_daemon(args)
    if cmd == "status":
        return cmd_status(args)
    if cmd == "list":
        return cmd_status(["--all"])
    if cmd == "plan":
        return cmd_plan(args)
    if cmd == "sync":
        poke()
        print("check requested" if daemon_pid() else "service not running")
        return 0
    if cmd == "pin":
        return cmd_pin(args, True)
    if cmd == "unpin":
        return cmd_pin(args, False)
    if cmd == "evict":
        cfg = Config()
        force = "--force" in args
        p = " ".join(a for a in args if a != "--force")
        rel = share_rel(p, cfg.share_dir) if p.startswith("/") else p
        if not rel:
            print("not on the share: %s" % p)
            return 1
        poke(("evict! " if force else "evict ") + unit_root(rel))
        return 0
    if cmd in ("offline", "online"):
        poke(cmd)
        print("requested %s mode" % cmd if daemon_pid() else "service not running")
        return 0
    if cmd == "install":
        return cmd_install(args)
    if cmd == "uninstall":
        return cmd_uninstall(args)
    if cmd in ("version", "--version"):
        print(VERSION)
        return 0
    print(USAGE)
    return 0 if cmd in ("help", "-h", "--help") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
