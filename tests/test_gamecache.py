import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("GAMECACHE_LOG", os.path.join(tempfile.gettempdir(), "gamecache-test.log"))
import gamecache as gc  # noqa: E402

SHARE = "/media/fat/cifs/games"


class Paths(unittest.TestCase):
    def test_share_rel(self):
        self.assertEqual(gc.share_rel(SHARE + "/PSX/a.chd", SHARE), "PSX/a.chd")
        self.assertEqual(gc.share_rel("cifs/games/PSX/a.chd", SHARE), "PSX/a.chd")
        self.assertIsNone(gc.share_rel("/media/fat/games/PSX/a.chd", SHARE))
        self.assertIsNone(gc.share_rel(SHARE, SHARE))

    def test_unit_root(self):
        self.assertEqual(gc.unit_root("MegaDrive/T/x.zip/x.md"), "MegaDrive/T/x.zip")
        self.assertEqual(gc.unit_root("PSX/USA/x.cue"), "PSX/USA/x.cue")
        self.assertEqual(gc.unit_root("A/b.ZIP/c/d.bin"), "A/b.ZIP")


class Parsers(unittest.TestCase):
    def test_cue(self):
        text = 'FILE "Game (Track 1).bin" BINARY\n  TRACK 01 MODE2/2352\nfile track2.bin BINARY\nREM x\n'
        self.assertEqual(gc.parse_cue(text), ["Game (Track 1).bin", "track2.bin"])

    def test_gdi(self):
        text = '3\n1 0 4 2352 track01.bin 0\n2 600 0 2352 "track 02.raw" 0\n3 45000 4 2352 track03.bin 0\n'
        self.assertEqual(gc.parse_gdi(text), ["track01.bin", "track 02.raw", "track03.bin"])

    def test_m3u(self):
        self.assertEqual(gc.parse_m3u("#EXTM3U\nDisc 1.chd\n\nDisc 2.chd\n"), ["Disc 1.chd", "Disc 2.chd"])

    def test_time(self):
        t = gc.parse_time("2026-12-15T18:48:40.42319362-08:00")
        from datetime import datetime, timedelta, timezone
        want = datetime(2026, 12, 15, 18, 48, 40, 423193, tzinfo=timezone(timedelta(hours=-8))).timestamp()
        self.assertAlmostEqual(t, want, places=3)
        self.assertAlmostEqual(gc.parse_time("2026-12-15T18:48:40.5Z") % 1, 0.5, places=3)
        self.assertEqual(gc.parse_time(""), 0.0)


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, rel, data=b"x"):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)

    def test_cue_unit(self):
        self.put("PSX/G/G.cue", b'FILE "G (Track 1).bin" BINARY\nFILE "G (Track 2).bin" BINARY\n')
        self.put("PSX/G/G (Track 1).bin", b"a" * 10)
        self.put("PSX/G/G (Track 2).bin", b"b" * 5)
        files = gc.unit_files(gc.Resolver(self.root), "PSX/G/G.cue")
        self.assertEqual(files, ["PSX/G/G.cue", "PSX/G/G (Track 1).bin", "PSX/G/G (Track 2).bin"])

    def test_case_fallback(self):
        self.put("PSX/G/G.cue", b'FILE "TRACK.BIN" BINARY\n')
        self.put("PSX/G/track.bin")
        res = gc.Resolver(self.root)
        files = gc.unit_files(res, "PSX/G/G.cue")
        # Case-insensitive filesystems report the cue's spelling; case-sensitive ones the real one.
        self.assertEqual(len(files), 2)
        self.assertEqual(files[1].lower(), "psx/g/track.bin")

    def test_m3u_unit(self):
        self.put("PSX/M/M.m3u", b"D1.cue\nD2.chd\n")
        self.put("PSX/M/D1.cue", b'FILE "D1.bin" BINARY\n')
        self.put("PSX/M/D1.bin")
        self.put("PSX/M/D2.chd")
        files = gc.unit_files(gc.Resolver(self.root), "PSX/M/M.m3u")
        self.assertEqual(files, ["PSX/M/M.m3u", "PSX/M/D1.cue", "PSX/M/D1.bin", "PSX/M/D2.chd"])

    def test_other_discs(self):
        ff = "PSX/USA/Final Fantasy IX (USA) (Disc %d)%s.chd"
        for n in range(1, 5):
            self.put(ff % (n, ""))
            self.put(ff % (n, " (Rev 1)"))
        self.put("PSX/USA/Final Fantasy IX (USA) (Disc 1).cue")  # other format: not a disc of the chd
        self.put("PSX/USA/Final Fantasy Origins (USA).chd")
        res = gc.Resolver(self.root)
        files = gc.unit_files(res, ff % (2, " (Rev 1)"), discs=True)
        self.assertEqual(files, [ff % (2, " (Rev 1)")] + [ff % (n, " (Rev 1)") for n in (1, 3, 4)])
        self.assertEqual(gc.unit_files(res, ff % (2, " (Rev 1)")), [ff % (2, " (Rev 1)")])  # option off
        self.assertEqual(gc.unit_files(res, "PSX/USA/Final Fantasy Origins (USA).chd", discs=True),
                         ["PSX/USA/Final Fantasy Origins (USA).chd"])

    def test_other_discs_cue(self):
        for n in (1, 2):
            self.put("PSX/G/G (Disc %d).cue" % n, b'FILE "G (Disc %d) (Track 1).bin" BINARY\n' % n)
            self.put("PSX/G/G (Disc %d) (Track 1).bin" % n)
        files = gc.unit_files(gc.Resolver(self.root), "PSX/G/G (Disc 1).cue", discs=True)
        self.assertEqual(files, ["PSX/G/G (Disc 1).cue", "PSX/G/G (Disc 2).cue", "PSX/G/G (Disc 2) (Track 1).bin",
                                 "PSX/G/G (Disc 1) (Track 1).bin"])

    def test_shared_discs_count_once(self):
        st = gc.State(os.path.join(self.root, "state.json"))
        st.units["PSX/A (Disc 1).chd"] = {"size": 30, "stats": {"PSX/A (Disc 1).chd": [10, 0], "PSX/A (Disc 2).chd": [20, 0]}}
        st.units["PSX/A (Disc 2).chd"] = {"size": 30, "stats": {"PSX/A (Disc 2).chd": [20, 0], "PSX/A (Disc 1).chd": [10, 0]}}
        self.assertEqual(st.size(), 30)

    def test_disc_key(self):
        self.assertEqual(gc.disc_key("A (USA) (Disc 2 of 3).chd"), gc.disc_key("A (USA) (Disc 1 of 3).chd"))
        self.assertEqual(gc.disc_key("A [Disk B].zip"), "a.zip")
        self.assertEqual(gc.disc_key("A (CD2).chd"), "a.chd")
        self.assertEqual(gc.disc_key("Alien.1979.CDi-MrVCD_disc2.chd"), "alien.1979.cdi-mrvcd.chd")
        self.assertIsNone(gc.disc_key("Disc Station (USA).chd"))
        self.assertIsNone(gc.disc_key("Discworld.chd"))
        self.assertIsNone(gc.disc_key("A (Disc 1) (Disc 2).chd"))

    def test_missing(self):
        with self.assertRaises(FileNotFoundError):
            gc.unit_files(gc.Resolver(self.root), "PSX/none.chd")

    def test_unsafe_refs_ignored(self):
        self.put("PSX/G/G.cue", b'FILE "../../etc/passwd" BINARY\nFILE "/abs.bin" BINARY\n')
        self.assertEqual(gc.unit_files(gc.Resolver(self.root), "PSX/G/G.cue"), ["PSX/G/G.cue"])

    def test_support(self):
        self.put("TGFX16-CD/cd_bios.rom", b"r" * 100)
        self.put("TGFX16-CD/big.rom", b"r" * 3000)
        self.put("TGFX16-CD/game.chd")
        out = gc.support_files(gc.Resolver(self.root), "TGFX16-CD", ["*.rom"], 1000)
        self.assertEqual(out, ["TGFX16-CD/cd_bios.rom"])

    def test_recents(self):
        def rec(d, n):
            return d.encode().ljust(1024, b"\0") + n.encode().ljust(256, b"\0") + b"\0" * 256
        data = (rec("cifs/games/Jaguar/R/AvP.zip", "AvP.j64") + rec("cifs/games/GBA/Borders", "x.bor")
                + rec("games/NES", "local.nes") + rec("cifs/games/PSX/USA", "FF.cue"))
        cfgdir = os.path.join(self.root, "config")
        os.makedirs(cfgdir)
        with open(os.path.join(cfgdir, "Jaguar_recent_1.cfg"), "wb") as fh:
            fh.write(data.ljust(24576, b"\0"))
        out = gc.read_recents(cfgdir, SHARE, 30, 3, ["bor"])
        self.assertEqual(sorted(out), ["Jaguar/R/AvP.zip"])
        out = gc.read_recents(cfgdir, SHARE, 30, 4, ["bor"])
        self.assertEqual(sorted(out), ["Jaguar/R/AvP.zip", "PSX/USA/FF.cue"])
        self.assertTrue(out["Jaguar/R/AvP.zip"].last > out["PSX/USA/FF.cue"].last)


class Choose(unittest.TestCase):
    def cfg(self, **kw):
        c = gc.Config(path="/nonexistent.ini", overrides={k: str(v) for k, v in kw.items()})
        return c

    def test_rank_budget_and_filters(self):
        now = time.time()
        cands = [
            gc.Candidate("PSX/a.chd", last=now - 10, plays=1, seconds=600),
            gc.Candidate("PSX/b.chd", last=now - 5, plays=3, seconds=60),       # too short
            gc.Candidate("Saturn/c.cue", last=now - 1, plays=2, seconds=900),
            gc.Candidate("NES/d.zip", last=now - 100, plays=9, seconds=9000),
            gc.Candidate("PSX/e.chd", last=now - 2, source="recents", plays=1),
            gc.Candidate("SNES/pin.zip", pinned=True, source="pin"),
        ]
        sizes = {"PSX/a.chd": 500, "PSX/b.chd": 500, "Saturn/c.cue": 700, "NES/d.zip": 1,
                 "PSX/e.chd": 400, "SNES/pin.zip": 2}
        desired, skipped = gc.choose(cands, self.cfg(), sizes.get, lambda s: 0, 1200, now)
        self.assertEqual([c.unit for c in desired], ["SNES/pin.zip", "Saturn/c.cue", "PSX/e.chd", "NES/d.zip"])
        self.assertIn(("PSX/a.chd", "does not fit"), [(c.unit, w) for c, w in skipped])

        desired, _ = gc.choose(cands, self.cfg(rank="plays"), sizes.get, lambda s: 0, None, now)
        self.assertEqual(desired[1].unit, "NES/d.zip")

        desired, _ = gc.choose(cands, self.cfg(include_systems="PSX", min_size_mb=0), sizes.get,
                               lambda s: 0, None, now)
        self.assertEqual([c.unit for c in desired], ["SNES/pin.zip", "PSX/e.chd", "PSX/a.chd"])

        desired, _ = gc.choose(cands, self.cfg(max_games=1), sizes.get, lambda s: 0, None, now)
        self.assertEqual([c.unit for c in desired], ["SNES/pin.zip", "Saturn/c.cue"])

    def test_support_counted_once_per_system(self):
        now = time.time()
        cands = [gc.Candidate("PSX/a.chd", last=now, plays=1, seconds=600, source="recents"),
                 gc.Candidate("PSX/b.chd", last=now - 1, plays=1, seconds=600, source="recents")]
        desired, _ = gc.choose(cands, self.cfg(), lambda u: 100, lambda s: 50, 250, now)
        self.assertEqual(len(desired), 2)

    def test_playlog_candidates_merge_zip(self):
        games = [
            {"path": SHARE + "/MD/x.zip/x.md", "plays": 2, "time": 100, "lastPlayed": "2026-12-15T10:00:00-08:00"},
            {"path": SHARE + "/MD/x.zip/x (alt).md", "plays": 1, "time": 50, "lastPlayed": "2026-12-16T10:00:00-08:00"},
            {"path": "/media/fat/games/NES/local.nes", "plays": 5, "time": 999},
        ]
        out = gc.playlog_candidates(games, SHARE)
        self.assertEqual(list(out), ["MD/x.zip"])
        self.assertEqual((out["MD/x.zip"].plays, out["MD/x.zip"].seconds), (3, 150))


class Copy(unittest.TestCase):
    def test_copy_and_resume(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, "s.bin"), os.path.join(d, "out", "s.bin")
            with open(src, "wb") as fh:
                fh.write(os.urandom(gc.CHUNK * 2 + 123))
            cfg = gc.Config(path="/nonexistent.ini")
            calls = {"n": 0}

            def stop_after_one():
                calls["n"] += 1
                return calls["n"] > 1
            with self.assertRaises(gc.Paused):
                gc.copy_file(src, dst, cfg, stop_after_one)
            self.assertEqual(os.path.getsize(dst + ".part"), gc.CHUNK)
            gc.copy_file(src, dst, cfg, lambda: False)
            with open(src, "rb") as a, open(dst, "rb") as b:
                self.assertEqual(a.read(), b.read())
            self.assertFalse(os.path.exists(dst + ".part"))
            self.assertEqual(int(os.path.getmtime(dst)), int(os.path.getmtime(src)))


class Ini(unittest.TestCase):
    def test_defaults_parse(self):
        c = gc.Config(path="/nonexistent.ini")
        self.assertEqual(c.int("max_size_gb"), 60)
        self.assertTrue(c.bool("use_cache_online"))
        self.assertEqual(c.list("support_files")[0], "*.rom")
        self.assertEqual(c.str("stats_url"), "http://127.0.0.1:8182/api/playlog/games")



class CachedFolder(unittest.TestCase):
    def test_view_to_unit(self):
        self.assertEqual(gc.view_to_unit("PSX/Cached/USA/x.chd", "Cached"), "PSX/USA/x.chd")
        self.assertEqual(gc.view_to_unit("PSX/cached/x.chd", "Cached"), "PSX/x.chd")
        self.assertEqual(gc.view_to_unit("PSX/x.chd", "Cached"), "PSX/x.chd")
        self.assertEqual(gc.view_to_unit("PSX/Cached/x.chd", ""), "PSX/Cached/x.chd")

    def test_fold(self):
        a = gc.Candidate("PSX/x.chd", "x", 10, 2, 60)
        b = gc.Candidate("PSX/Cached/x.chd", "x", 20, 1, 30)
        out = gc.fold_view_paths({a.unit: a, b.unit: b}, "Cached")
        self.assertEqual(list(out), ["PSX/x.chd"])
        c = out["PSX/x.chd"]
        self.assertEqual((c.plays, c.seconds, c.last), (3, 90, 20))

    def test_entries(self):
        units = {"PSX/USA/g.cue": {"files": ["PSX/USA/g.cue", "PSX/USA/g (Track 1).bin"]},
                 "SNES/s.sfc": {"files": ["SNES/s.sfc"]}}
        self.assertEqual(gc.view_entries(units, "Cached"),
                         {"PSX": {"USA/g.cue", "USA/g (Track 1).bin"}, "SNES": {"s.sfc"}})
        self.assertEqual(gc.view_entries(units, ""), {})

    def test_sync_links(self):
        with tempfile.TemporaryDirectory() as d:
            view = os.path.join(d, "v")
            gc.sync_links(view, {"USA/g.cue", "USA/g.bin", "a.chd"}, "/share/PSX")
            self.assertEqual(os.readlink(os.path.join(view, "USA/g.cue")), "/share/PSX/USA/g.cue")
            gc.sync_links(view, {"a.chd"}, "/share/PSX")
            self.assertEqual(os.listdir(view), ["a.chd"])  # stale links and empty dirs gone
            gc.sync_links(view, {"a.chd"}, "/elsewhere")
            self.assertEqual(os.readlink(os.path.join(view, "a.chd")), "/elsewhere/a.chd")



class Menu(unittest.TestCase):
    SYSTEMS = [
        {"id": "PSX", "rbf": "_Console/PSX", "folders": ["PSX"],
         "slots": [{"exts": [".cue", ".chd"], "type": "s", "delay": 1, "index": 1, "reset": [0, 0]}]},
        {"id": "GameboyColor", "rbf": "_Console/Gameboy", "folders": ["GAMEBOY", "GBC"], "setname": "GBC",
         "slots": [{"exts": [".gbc"], "type": "f", "delay": 2, "index": 1, "reset": [0, 0]}]},
    ]

    def test_bundled_table(self):
        systems = gc.load_systems()
        self.assertTrue(systems)
        s, slot = gc.find_slot(systems, "megadrive", "MegaDrive/x.zip/x.md")
        self.assertEqual(s["rbf"], "_Console/MegaDrive")
        self.assertEqual(gc.find_slot(systems, "PSX", "PSX/readme.txt"), (None, None))
        # Slots checked on hardware (Main 20261203 needs an exact match)
        for folder, game, index in (("NES", "NES/x.nes", 0), ("SNES", "SNES/x.sfc", 1),
                                    ("GBA", "GBA/x.gba", 0), ("MegaDrive", "MegaDrive/x.md", 1)):
            self.assertEqual(gc.find_slot(systems, folder, game)[1]["index"], index, folder)

    def test_mgl_text_and_target(self):
        s, slot = gc.find_slot(self.SYSTEMS, "GBC", "GBC/a & b.gbc")
        text = gc.mgl_text(s, slot, SHARE + "/GBC/a & b.gbc")
        self.assertEqual(text, '<mistergamedescription>\n\t<rbf>_Console/Gameboy</rbf>\n'
                               '\t<setname>GBC</setname>\n'
                               '\t<file delay="2" type="f" index="1" '
                               'path="../../../../../media/fat/cifs/games/GBC/a &amp; b.gbc"/>\n'
                               '</mistergamedescription>')
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.mgl")
            with open(p, "w") as fh:
                fh.write(text)
            self.assertEqual(gc.mgl_target(p), SHARE + "/GBC/a & b.gbc")

    def test_entries_and_zip(self):
        import zipfile
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "GBC"))
            with zipfile.ZipFile(os.path.join(d, "GBC/z.zip"), "w") as z:
                z.writestr("Game: One.gbc", b"x")
                z.writestr("readme.txt", b"x")
            units = {"GBC/z.zip": {}, "PSX/USA/g.cue": {}, "PSX/g.cue": {}, "PSX/notes.txt": {}}
            out = gc.menu_entries(units, self.SYSTEMS, d, SHARE)
            self.assertEqual(sorted(out), ["_GBC/Game_ One.mgl", "_PSX/g (2).mgl", "_PSX/g.mgl"])
            self.assertIn("/GBC/z.zip/Game: One.gbc", out["_GBC/Game_ One.mgl"])

    def test_playlog_from_menu(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "_PSX", "g.mgl")
            os.makedirs(os.path.dirname(p))
            s, slot = gc.find_slot(self.SYSTEMS, "PSX", "PSX/g.chd")
            with open(p, "w") as fh:
                fh.write(gc.mgl_text(s, slot, SHARE + "/PSX/g.chd"))
            out = gc.playlog_candidates([{"path": p, "plays": 2, "time": 60}], SHARE, d)
            self.assertEqual(list(out), ["PSX/g.chd"])

    def test_resolve_rbf_and_variant_slot(self):
        with tempfile.TemporaryDirectory() as d:
            core = os.path.join(d, "_Console")
            os.makedirs(core)
            for f in ("GBA_20260530.rbf", "GBA2P_20250916.rbf", "NES_20260823.rbf"):
                open(os.path.join(core, f), "w").close()
            self.assertEqual(gc.resolve_rbf("_Console/GBA", d), "GBA_20260530.rbf")
            self.assertEqual(gc.resolve_rbf("_Console/SNES", d), "")
            entries = gc.menu_entries(["GBA/a.gba"], gc.load_systems(), d, SHARE, root=d)
            self.assertIn('index="0"', entries["_GBA/a.mgl"])
            # Main picks the last match by name: the accuracy build wins, slot 1
            open(os.path.join(core, "GBA_accuracy_20250629.rbf"), "w").close()
            self.assertEqual(gc.resolve_rbf("_Console/GBA", d), "GBA_accuracy_20250629.rbf")
            entries = gc.menu_entries(["GBA/a.gba"], gc.load_systems(), d, SHARE, root=d)
            self.assertIn('index="1"', entries["_GBA/a.mgl"])
            entries = gc.menu_entries(["NES/a.nes"], gc.load_systems(), d, SHARE, root=d)
            self.assertIn('index="0"', entries["_NES/a.mgl"])

    def test_mgl_paths(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.mgl")
            with open(p, "w") as fh:
                fh.write('<mistergamedescription><rbf>_Console/Paprium</rbf>\n'
                         '<file delay="1" type="f" index="0" path="/media/fat/games/P/fw.bin"/>\n'
                         '<file delay="1" type="f" index="1" path="../../../../..' + SHARE + '/a/b &amp; c.md"/>\n'
                         '<file delay="1" type="f" index="2" path="../../../../../media/fat/x.bin"/>\n'
                         '<file delay="1" type="f" index="3" path="Relative/skipped.md"/>\n'
                         '</mistergamedescription>')
            self.assertEqual(gc.mgl_paths(p), ["/media/fat/games/P/fw.bin", SHARE + "/a/b & c.md",
                                               "/media/fat/x.bin"])
            self.assertEqual(gc.mgl_paths(os.path.join(d, "missing.mgl")), [])

    def test_folder_units(self):
        def mgl(path, target):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write('<mistergamedescription>\n\t<file delay="1" type="f" index="0" path="%s"/>\n'
                         '</mistergamedescription>' % target)

        with tempfile.TemporaryDirectory() as d:
            fav = os.path.join(d, "_@Favorites")
            mgl(fav + "/a.mgl", SHARE + "/SNES/RA/Yoshi.zip/Yoshi.sfc")
            mgl(fav + "/b.MGL", "../../../../.." + SHARE + "/Saturn/JAP/DoDonPachi.chd")
            mgl(fav + "/a copy.mgl", SHARE + "/SNES/RA/Yoshi.zip/Yoshi.sfc")       # duplicate
            mgl(fav + "/backup.mgl~", SHARE + "/NES/old.nes")                       # not an MGL
            mgl(fav + "/sd.mgl", "/media/fat/games/Paprium/Paprium.md")             # not on the share
            mgl(fav + "/Sub/c.mgl", SHARE + "/N64/GoldenEye.zip/GoldenEye.z64")     # subfolders read
            other = os.path.join(d, "elsewhere")
            mgl(other + "/linked.mgl", SHARE + "/GBA/Apotris.gba")
            os.symlink(other + "/linked.mgl", fav + "/linked.mgl")                  # linked file: read
            mgl(other + "/inner/hidden.mgl", SHARE + "/PSX/hidden.chd")
            os.symlink(other + "/inner", fav + "/inner")                            # linked folder: skipped
            os.symlink(fav, fav + "/Sub/loop")                                      # loop: skipped
            self.assertEqual(sorted(gc.folder_units([fav, os.path.join(d, "_missing")], SHARE)),
                             ["GBA/Apotris.gba", "N64/GoldenEye.zip", "SNES/RA/Yoshi.zip",
                              "Saturn/JAP/DoDonPachi.chd"])

    def test_menu_name(self):
        class C:
            def __init__(self, v):
                self.v = v

            def str(self, _):
                return self.v
        self.assertEqual(gc.menu_name(C("_@Cached")), "_@Cached")
        self.assertEqual(gc.menu_name(C("@Cached")), "")
        self.assertEqual(gc.menu_name(C("_a/b")), "")
        self.assertEqual(gc.menu_name(C("")), "")



class Busy(unittest.TestCase):
    def check(self, core, disc=False, during_play="no"):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "CORENAME")
            with open(p, "w") as fh:
                fh.write(core)
            old = gc.CORENAME_PATH, gc.disc_in_use
            gc.CORENAME_PATH, gc.disc_in_use = p, (lambda: disc)
            try:
                cfg = gc.Config(path=os.path.join(d, "none.ini"), overrides={"copy_during_play": during_play})
                return gc.busy(cfg)
            finally:
                gc.CORENAME_PATH, gc.disc_in_use = old

    def test_rules(self):
        self.assertEqual(self.check("MENU"), "")
        self.assertIn("drive", self.check("MENU", disc=True))
        self.assertIn("core running", self.check("SNES"))
        self.assertEqual(self.check("SNES", during_play="yes"), "")
        self.assertIn("disc core", self.check("PSX", during_play="yes"))
        self.assertIn("disc core", self.check("DVD_Player", during_play="yes"))
        self.assertIn("disc core", self.check("RA_TurboGrafx16", during_play="yes"))
        self.assertEqual(self.check("RA_NES", during_play="yes"), "")
        self.assertIn("drive", self.check("SNES", disc=True, during_play="yes"))


class BindsDuringPlay(unittest.TestCase):
    """A game started right after boot (a quiet core, so nothing else runs)
    still gets the cached games bound; only the optical drive stops that."""

    def run_tick(self, core, disc=False):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "CORENAME")
            with open(p, "w") as fh:
                fh.write(core)
            cfg = gc.Config(path=os.path.join(d, "none.ini"), overrides={"cache_dir": d + "/cache"})
            cache = gc.Cache(cfg)
            calls = []
            cache.apply_binds = lambda files=None: calls.append(files)
            cache.write_status = lambda: None
            cache.handle_request = lambda: None
            old = gc.CORENAME_PATH, gc.disc_in_use
            gc.CORENAME_PATH, gc.disc_in_use = p, (lambda: disc)
            try:
                cache.tick()
            finally:
                gc.CORENAME_PATH, gc.disc_in_use = old
            return cache, calls

    def test_quiet_core_binds_but_does_nothing_else(self):
        cache, calls = self.run_tick("TGFX16")
        self.assertEqual(calls, [None])
        self.assertIn("disc core", cache.status["paused"])

    def test_drive_in_use_leaves_everything_alone(self):
        _, calls = self.run_tick("MENU", disc=True)
        self.assertEqual(calls, [])


class Partials(unittest.TestCase):
    """Half-copied files of games no longer wanted are deleted; those of wanted
    games (and their other discs and support files) are kept to resume."""

    def test_prune(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = gc.Config(path=os.path.join(d, "none.ini"), overrides={"cache_dir": d + "/cache"})
            cache = gc.Cache(cfg)
            names = ["N64/old.zip", "Saturn/want.chd", "PSX/A (Disc 2).chd", "N64/boot.rom"]
            for rel in names:
                p = os.path.join(cfg.partial_dir, rel + ".part")
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "w").close()
                open(p + ".src", "w").close()
            cache.state.units["PSX/A (Disc 1).chd"] = {"files": ["PSX/A (Disc 1).chd"]}
            files = {"Saturn/want.chd": ["Saturn/want.chd"],
                     "PSX/A (Disc 1).chd": ["PSX/A (Disc 1).chd", "PSX/A (Disc 2).chd"]}
            want = list(files)
            cache.prune_partials(want, lambda u: (files[u], 1),
                                 lambda s: (["N64/boot.rom"] if s == "N64" else [], 0))
            left = sorted(os.path.relpath(os.path.join(r, n), cfg.partial_dir)
                          for r, _, ns in os.walk(cfg.partial_dir) for n in ns)
            self.assertEqual(left, ["PSX/A (Disc 2).chd.part", "PSX/A (Disc 2).chd.part.src",
                                    "Saturn/want.chd.part", "Saturn/want.chd.part.src"])
            self.assertFalse(os.path.exists(os.path.join(cfg.partial_dir, "N64")))

    def test_unreadable_share_keeps_everything(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = gc.Config(path=os.path.join(d, "none.ini"), overrides={"cache_dir": d + "/cache"})
            cache = gc.Cache(cfg)
            p = os.path.join(cfg.partial_dir, "N64/old.zip.part")
            os.makedirs(os.path.dirname(p))
            open(p, "w").close()
            cache.prune_partials(["Saturn/x.chd"], lambda u: None, lambda s: ([], 0))
            self.assertTrue(os.path.exists(p))


class Sticky(unittest.TestCase):
    def test_cached_games_kept(self):
        now = time.time()
        cfg = gc.Config(path="/nonexistent.ini")
        fresh = gc.Candidate("PSX/a.chd", "a", now - 5 * 86400, source="cached", cached=True)
        stale = gc.Candidate("PSX/b.chd", "b", now - 200 * 86400, source="cached", cached=True)
        short = gc.Candidate("PSX/c.chd", "c", now, plays=1, seconds=30, cached=True)  # PlayLog, 30 s
        self.assertTrue(gc.eligible(fresh, cfg, now))
        self.assertTrue(gc.eligible(stale, cfg, now))  # keep_days = 0: kept until space runs out
        dated = gc.Config(path="/nonexistent.ini", overrides={"keep_days": "90"})
        self.assertFalse(gc.eligible(stale, dated, now))  # 200 days > 90
        self.assertTrue(gc.eligible(short, cfg, now))  # cached: thresholds don't apply
        short.cached = False
        self.assertFalse(gc.eligible(short, cfg, now))


class Modified(unittest.TestCase):
    def test_local_changes(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "Amstrad", "game.dsk")
            os.makedirs(os.path.dirname(p))
            with open(p, "wb") as fh:
                fh.write(b"x" * 100)
            os.utime(p, (1700000000, 1700000000))
            entry = {"stats": {"Amstrad/game.dsk": [100, 1700000000]}}
            self.assertEqual(gc.local_changes(entry, d), [])
            os.utime(p, (1700000001, 1700000001))  # within exFAT's 2 s
            self.assertEqual(gc.local_changes(entry, d), [])
            with open(p, "r+b") as fh:  # a core saving to its disk image
                fh.write(b"y")
            self.assertEqual(gc.local_changes(entry, d), ["Amstrad/game.dsk"])
            os.remove(p)  # missing copies are not "changed"
            self.assertEqual(gc.local_changes(entry, d), [])


if __name__ == "__main__":
    unittest.main()


class Release(unittest.TestCase):
    def test_db(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
        import build_release as br
        db = br.build_db("0" * 40, timestamp=1)
        self.assertEqual((db["v"], db["db_id"], db["timestamp"]), (1, "kadafi916/mister-gamecache", 1))
        self.assertIn("Scripts/.config/gamecache/gamecache.py", db["files"])
        for dest, f in db["files"].items():
            parent = dest.rpartition("/")[0]
            self.assertIn(parent, db["folders"])
            with open(os.path.join(br.ROOT, br.FILES[dest]), "rb") as fh:
                data = fh.read()
            self.assertEqual(f["size"], len(data))
            self.assertTrue(f["url"].endswith("/" + "0" * 40 + "/" + br.FILES[dest]))
        self.assertEqual(br.version(), gc.VERSION)

    def test_installed(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "user-startup.sh")
            old = gc.USER_STARTUP
            gc.USER_STARTUP = path
            try:
                self.assertFalse(gc.installed())
                with open(path, "w") as fh:
                    fh.write("#!/bin/sh\n# gamecache\nx\n")
                self.assertTrue(gc.installed())
            finally:
                gc.USER_STARTUP = old

    def test_code_ok(self):
        self.assertTrue(gc.code_ok())
        self.assertIsNotNone(gc.code_stamp())
