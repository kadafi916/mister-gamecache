# mister-gamecache

**Your whole library on the NAS. The games you actually play on the SD card. Automatically.**

Keeping your MiSTer library on a network share is great: every game in one place, no juggling SD cards. Until a 600 MB CD image stutters over Wi-Fi. Or you take the MiSTer to a friend's place, or hackers exploit the latest Synology zero-day and take out your NAS, and the share is gone along with every game on it.

gamecache fixes both. It watches what you play and quietly copies those games to the SD card while you're in the menu. Then MiSTer loads them from the card instead of the network, at home and away, with nothing to set up per game.

## Why use it

- **CD games load like they're local, because they are.** PSX, Saturn, MegaCD, PC Engine CD and the rest read from the SD card instead of streaming over SMB. No more stutter on big CHD or cue/bin images.
- **Take it anywhere.** No network, Wi-Fi down, NAS switched off: the games you've been playing are still there, in the same folders, with your recents and favorites working.
- **Zero babysitting.** It learns from [mrext PlayLog](https://github.com/wizzomafizzo/mrext/blob/main/docs/playlog.md) and MiSTer's recent-file lists. It fills the card up to a reserve you choose, and when space runs out it makes room by dropping the games you've played least recently.
- **A main menu folder of everything on the card.** **@Cached** sits at the top of the main menu, one folder per system.
- **Invisible.** No paths change. Favorites, recents, MGLs, the Remote app and PlayLog all keep working as before.
- **Polite.** It copies only while you're in the menu, at the lowest priority, on the CPU core MiSTer's main program doesn't use. It never touches physical-disc play.
- **Safe.** It only ever reads from your share; the one exception is the optional `cached_folder`, which is off by default. If a game's SD copy changes (a computer core saving to its disk image), that game is kept, never silently deleted.

## How it works

- **Share connected (online):** cached games are bind-mounted over their own paths on the share, so MiSTer reads them from the SD card. That stops large CD images (CHD, cue/bin) from stuttering over the network. Nothing else changes: recents, favorites, MGLs, mrext Remote and PlayLog keep the same paths.
- **Share unavailable (offline):** whenever the share can't be reached, for any reason (away from home, no network, Wi-Fi down, the NAS off), the cache itself is mounted at `cifs/games`. The same paths still work for every cached game.

Python 3.9 standard library only, as shipped with MiSTer Linux. Nothing to compile, no packages to install.

## How it picks games

1. **PlayLog** ([mrext](https://github.com/wizzomafizzo/mrext/blob/main/docs/playlog.md)), through the [Remote API](https://github.com/wizzomafizzo/mrext/blob/main/docs/remote-api.md) (`/api/playlog/games`): plays, play time and last played for every game.
2. **MiSTer's recent-file lists** (`config/*_recent_*.cfg`), for games played before PlayLog was running.
3. **Pins** (`/media/fat/gamecache/pins.txt`): games that are always kept.
4. **Favorites** (`pin_folders = _@Favorites`): every share game launched by an MGL in your `_@Favorites` main menu folder, including its subfolders, is pinned. Add a game to Favorites and it's on the SD card after the next check; remove it and it becomes an ordinary cached game again. List more folders separated by commas, or leave it empty to turn this off. MGLs that only give a path relative to a core's games folder, and MRA files, aren't followed.

Games are ranked (`rank = recent | plays | time | score`) and cached until `max_size_gb` or `min_free_gb` is reached. Nothing is ever removed while offline.

Each game is cached as a whole:
- every track of a `.cue`, `.gdi` or `.ccd`
- every disc in a `.m3u`
- every disc of a multi-disc game: play `Final Fantasy IX (USA) (Disc 1).chd` and discs 2 to 4 are cached with it, so a disc swap works away from the share (`other_discs = yes`, suggested by [u/RetroDojo](https://www.reddit.com/user/RetroDojo/)). Discs are matched by name in the same folder, with the region and revision equal, so `(Rev 1)` discs stay apart from the original release. `(Disc 2)`, `(Disc 2 of 4)`, `[Disk B]`, `(CD2)` and a bare `_disc2` at the end of the name are recognised; discs kept in their own subfolders are not
- the whole `.zip` for paths inside a zip

Once a game is cached it stays until space runs out (`max_size_gb`, `min_free_gb`). Then the lowest-ranked games go first to make room. It isn't removed just because it slipped out of a recents list or PlayLog's thresholds. To also drop games not played for a while, set `keep_days`.

Each system that has a cached game also gets the small files at the top of its folder that cores need offline, such as `boot.rom` and `cd_bios.rom` (see `support_files`).

By default, copies run only while the MiSTer menu is showing (`copy_during_play = no`), so they don't compete with a game for the network. A copy stops as soon as a core starts and resumes from where it stopped. Games that are already cached are bind-mounted right away, even while a core runs, so a game started just after boot doesn't leave the rest loading from the network.

## Light on the MiSTer

- The service runs at the lowest CPU priority (nice 19) and idle I/O priority, pinned to CPU 0. MiSTer Main pins itself to CPU 1.
- Copies reuse one 4 MB buffer and drop copied data from the page cache, so a long copy doesn't push MiSTer's own files out of its small RAM.
- While a core runs (with `copy_during_play = no`), it only reads `/tmp/CORENAME` every 2 seconds.
- The share check every `check_interval` (60 s) is one TCP connect. The full check for newly played games (PlayLog, recents, share listings) runs every `sync_interval` (15 min) and on each return to the menu.

## Physical discs

gamecache never touches physical disc play:
- **Drive in use:** while any MiSTer program (Main, or the physical CD and DVD builds of it) has an optical drive (`/dev/sr*`, `/dev/sg*`) open, it does nothing at all: no copies, checks, mounts or mode switches.
- **Disc cores:** the cores in `quiet_cores` (PSX, Saturn, MegaCD, TGFX16, NEOGEO, CDi, 3DO, PCFX, DVD by default, matched as name prefixes, RetroAchievements `RA_` cores included) never have copies running alongside them, even with `copy_during_play = yes`. Only games already on the SD card get bind-mounted while they run, which reads nothing from the network.
- **Nothing cached from a disc:** only games on the share are cached or get launchers. Physical disc launches aren't share paths, so PlayLog and recents entries for them are ignored.

## Install

**With update_all or Downloader (recommended).** Add this to the end of `/media/fat/downloader.ini`:

```ini
[kadafi916/mister-gamecache]
db_url = https://raw.githubusercontent.com/kadafi916/mister-gamecache/db/db.json
```

Run update_all (or `downloader`), then run **gamecache** once from the Scripts menu: the first run installs it (settings file, boot entry, service). Later releases arrive with your normal updates, and the service restarts on the new version by itself the next time you're in the menu.

**From a release zip.** Download `mister-gamecache-<version>.zip` from [Releases](https://github.com/kadafi916/mister-gamecache/releases), unzip it onto the root of the SD card (it holds `Scripts/gamecache.sh` and `Scripts/.config/gamecache/`), then run **gamecache** once from the Scripts menu. To update, unzip a newer one over it.

**Over SSH.** On the MiSTer (over SSH, or F9 at the menu for a terminal), run:

```
U=https://raw.githubusercontent.com/kadafi916/mister-gamecache/main
C=/media/fat/Scripts/.config/downloader/cacert.pem; [ -s "$C" ] || C=/etc/ssl/certs/cacert.pem
mkdir -p /media/fat/Scripts/.config/gamecache && \
curl -fsSL --cacert "$C" -o /media/fat/Scripts/.config/gamecache/gamecache.py "$U/gamecache.py" && \
curl -fsSL --cacert "$C" -o /media/fat/Scripts/.config/gamecache/systems.json "$U/systems.json" && \
curl -fsSL --cacert "$C" -o /media/fat/Scripts/gamecache.sh "$U/gamecache.sh" && \
chmod +x /media/fat/Scripts/gamecache.sh && \
/media/fat/Scripts/gamecache.sh install
```

The certificates bundled with MiSTer Linux are too old for GitHub, so this uses the newer set that Downloader / update_all keeps (as MiSTer's own update scripts do). If curl reports a certificate error, run update_all once and try again. This follows `main`, not releases; run the same command again to update: your `gamecache.ini` is kept and the service restarts on the new version.

By hand: copy `gamecache.py` and `systems.json` to `/media/fat/Scripts/.config/gamecache/` and `gamecache.sh` to `/media/fat/Scripts/`, then run `/media/fat/Scripts/gamecache.sh install`.

`install` writes `/media/fat/Scripts/gamecache.ini` with every setting documented (an existing file is kept). It also adds a boot entry to `linux/user-startup.sh` and starts the service.

Requirements:
- **MiSTer Main and MiSTer Linux** ([Main_MiSTer](https://github.com/MiSTer-devel/Main_MiSTer), [Linux_Image_creator_MiSTer](https://github.com/MiSTer-devel/Linux_Image_creator_MiSTer)): the stock image provides Python 3.9 and the bind mounts. The @Cached menu uses Main's MGL launchers.
- **`cifs_mount.sh`** from [Scripts_MiSTer](https://github.com/MiSTer-devel/Scripts_MiSTer), mounting the share at `/media/fat/cifs/games`.
- **mrext [Remote](https://github.com/wizzomafizzo/mrext/blob/main/docs/remote.md) and [PlayLog](https://github.com/wizzomafizzo/mrext/blob/main/docs/playlog.md)** ([mrext](https://github.com/wizzomafizzo/mrext)), both running. Without them only the recent-file lists are used, and nothing is ever removed.

Bundled data:
- **`systems.json`** is built from [Zaparoo Core](https://github.com/ZaparooProject/zaparoo-core)'s [`mister/catalog/catalog.json`](https://github.com/ZaparooProject/zaparoo-core/blob/main/mister/catalog/catalog.json) (GPL-3.0). Nothing from Zaparoo needs to be installed. Since Main 20261203, an MGL whose file slot (`index`) doesn't match the core's menu opens the core with no game. Main loads the last core file whose name starts with the MGL's core name, so if `GBA_accuracy_*.rbf` (the GBA core with borders) is installed, every GBA launcher gets it; gamecache then writes slot 1, which that core uses, instead of the standard core's slot 0.

## Commands

```
gamecache.sh                 status, and check for new games now (also from the Scripts menu)
gamecache.sh status [--all]  --all lists every cached game
gamecache.sh plan            what would be cached or removed, changes nothing
gamecache.sh sync            check now
gamecache.sh pin [PATH|last] always keep a game (last = the last game played)
gamecache.sh unpin PATH
gamecache.sh evict PATH      remove one game now (it may come back if it still ranks)
gamecache.sh evict --force PATH  the same, even if it changed on the SD card (discards the changes)
gamecache.sh offline|online  switch now (manual offline holds until "online" or a reboot)
gamecache.sh service start|stop|restart|status
gamecache.sh uninstall       stops it, removes the binds and the boot entry, keeps the cache
```

PATH is under the share (`PSX/USA/Game.chd`) or absolute (`/media/fat/cifs/games/...`).

Files:
- log: `/tmp/gamecache.log`
- status: `/tmp/gamecache/status.json`
- cache: `/media/fat/gamecache/files/` (it mirrors the share; partial copies are in `partial/`, and those of games no longer wanted are deleted)
- state: `/media/fat/gamecache/state.json`

## Online and offline

At boot it waits for `cifs_mount.sh` (up to `offline_wait` seconds). If the share is mounted, it runs online. If not, the cache is bind-mounted at `cifs/games`.

While in the menu:
- **Offline:** if the share server answers on port 445 again (`auto_reconnect`), the cache is unmounted and `cifs_mount.sh` remounts the share.
- **Online:** if the server stops answering 3 checks in a row (`auto_offline`), it switches to the cache. With `check_interval = 60` that's about 3 minutes.
- **Unmounted by hand:** if the share disappears without gamecache doing it (`cifs_umount.sh` or `umount`), gamecache leaves it alone. It mounts nothing in its place and doesn't reconnect, until you mount the share again with `cifs_mount.sh` or run `gamecache.sh online`. A reboot goes back to automatic.

## Games changed on the SD card

Cached files are copies, and the share is never written to. If something writes to a cached file, such as a computer core saving into its `.dsk`, `.d64` or `.hdf` disk image, the change exists only on the SD card. gamecache checks every cached file against the size and date it was copied with. A game that has changed is:
- never removed to make room, and never replaced with a fresh copy from the share
- listed under "changed on the SD card" in `gamecache.sh status`
- removed only by `gamecache.sh evict --force PATH`, which discards the changes

To keep the changes, copy the file from `/media/fat/gamecache/files/` back to the share.

## @Cached in the main menu

`menu_folder = _@Cached` (the default) keeps a folder of launchers (MGL files) on the SD card: main menu → **@Cached** → system → game. It lists every cached game, sorts above Arcade, Computer and Console, and works online and offline. Nothing is written to the share.

- Each launcher loads the game from its usual `cifs/games` path, so PlayLog and recents credit the real game. mrext reads the game out of the MGL when it's launched from the menu.
- Cores and file slots come from `systems.json`, built from [Zaparoo Core](https://github.com/ZaparooProject/zaparoo-core)'s [`mister/catalog/catalog.json`](https://github.com/ZaparooProject/zaparoo-core/blob/main/mister/catalog/catalog.json) (GPL-3.0), the table [mrext](https://github.com/wizzomafizzo/mrext) uses to launch games. Rebuild it with `tools/make_systems.py catalog.json > systems.json`.
- Games inside zips get a launcher for the loadable file inside the zip (up to 8 per zip).
- Files no core loads directly (BIOS dumps, readme files) get no launcher.
- Only `.mgl` files and empty folders inside `menu_folder` are ever deleted. Set `menu_folder =` (empty) to remove the menu folder.

## Cached folder (optional, untested)

`cached_folder = Cached` adds a `Cached` folder inside each system folder that lists only that system's cached games, as links (kept in `/tmp`, since exFAT can't hold symlinks). Games opened through it count as the same game for PlayLog, recents and pins.

The folder needs an empty mount point, so online it creates `<system>/Cached` on the share itself, and removes it when the system has no cached games left. **This needs write access to the share.** A share mounted read-only or as a read-only guest can't use it (the log says "Permission denied" once per folder). It has only been tried against a read-only share, so it has never run end to end; the @Cached menu is the tested way to browse cached games.

## Limits

- **Offline, cached systems only list cached games.** A system with a cached game shows only its cached games. Other systems fall back to `/media/fat/games` on the SD card. Search results from the Remote's index still list everything; uncached games won't load.
- **Arcade isn't handled.** MRA files and their ROM zips aren't followed.
- **Saves are unaffected.** They always go to `/media/fat/saves`, so they work the same online and offline.
- **Cached copies can lag behind the share.** If a game changes on the share, the copy is refreshed at the next check (`refresh_changed`). Until then, the cached copy is what loads.

## Status

Tested on one MiSTer (DE10-Nano, Wi-Fi, a Synology SMB share) with PlayLog running: caching at home, launching cached games, switching offline and back, the @Cached menu, picking up `_@Favorites` (checked with `plan`), the optical drive guard, protection of changed files, and a manual `cifs_umount.sh` / `cifs_mount.sh`. Also tested: a cold boot with the share unreachable. Not yet tested: the `cached_folder` option.

## Tests

```
python3 -m unittest discover -s tests
```

## Releasing

Set `VERSION` in `gamecache.py`, commit, then tag and push the tag (`git tag v0.6.1 && git push github v0.6.1`). The [release workflow](.github/workflows/release.yml) runs the tests, publishes `db.json` to the `db` branch (pointing at the tagged commit's files) and makes a GitHub release with the zip. `tools/build_release.py --sha <commit>` builds both locally into `dist/`.

## License

[MIT](LICENSE): use, change and share it however you like, as long as the copyright notice crediting kadafi916 and Claude (Anthropic) stays with it. See also [NOTICE](NOTICE).

The one exception is `systems.json`. It's generated from [Zaparoo Core](https://github.com/ZaparooProject/zaparoo-core)'s catalog and stays under that project's license, GPL-3.0-or-later.

## Credits

Written by kadafi916 with [Claude](https://claude.com/claude-code) (Anthropic). Built on [mrext](https://github.com/wizzomafizzo/mrext), [Zaparoo Core](https://github.com/ZaparooProject/zaparoo-core) and the [MiSTer](https://github.com/MiSTer-devel) project.

Caching a game's other discs (`other_discs`) was suggested by [u/RetroDojo](https://www.reddit.com/user/RetroDojo/) on r/MiSTerFPGA.
