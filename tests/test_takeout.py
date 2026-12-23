"""takeout.py: any folder name, any language, archives, and nothing else touched."""
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import fix_takeout_dates as f  # noqa: E402
import takeout  # noqa: E402
SCRIPT = os.path.join(ROOT, "takeout.py")
TS = 1500000000
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
                    "0000000d49444154789c6364f8cf500f00038601805a347d6b0000000049454e44ae426082")
EXIFTOOL = f.find_exiftool()


def sidecar(title, ts=TS):
    return json.dumps({"title": title, "photoTakenTime": {"timestamp": str(ts)}}).encode()


def write(base, rel, data=PNG):
    p = os.path.join(base, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(data)
    return p


def run(*args, stdin=""):
    return subprocess.run([sys.executable, SCRIPT, *args], input=stdin, capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          env=dict(os.environ, PYTHONIOENCODING="utf-8"))


def listing(base):
    return sorted(os.path.relpath(os.path.join(p, n), base).replace("\\", "/")
                  for p, _d, files in os.walk(base) for n in files)


def data(p):
    with open(p, "rb") as fh:
        return fh.read()


def mtime(p):
    return int(os.path.getmtime(p))


class AnyFolder(unittest.TestCase):
    def check(self, album, target):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, album + "/a.png")
            write(d, album + "/a.png.supplemental-metadata.json", sidecar("a.png"))
            r = run(os.path.join(d, *target.split("/")) if target else d, "--yes")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(mtime(p), TS)

    def test_download_folder_above(self):
        self.check("Takeout/Google Photos/Photos from 2017", "")

    def test_takeout_folder(self):
        self.check("Takeout/Google Photos/Photos from 2017", "Takeout")

    def test_album_folder_itself(self):
        self.check("Takeout/Google Photos/Photos from 2017", "Takeout/Google Photos/Photos from 2017")

    def test_other_language(self):
        self.check("Takeout/Google Фото/Фото за 2017", "")

    def test_renamed_and_flat(self):
        self.check("my old stuff (final) 100%", "")

    def test_path_without_quotes(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, "my old stuff/a.png")
            write(d, "my old stuff/a.png.json", sidecar("a.png"))
            r = run(*os.path.join(d, "my old stuff").split(" "), "--yes")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(mtime(p), TS)

    def test_path_typed_at_the_prompt(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, "x/a.png")
            write(d, "x/a.png.json", sidecar("a.png"))
            r = run(stdin=f'"{d}"\ny\n')
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(mtime(p), TS)

    def test_clean_path(self):
        self.assertEqual(takeout.clean_path(['D:\\My Takeout"']), "D:\\My Takeout")

    def test_wrong_path_and_no_photos(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIn("nothing at", run(os.path.join(d, "nope")).stderr)
            write(d, "holiday.png")
            r = run(d, "--yes")
            self.assertIn("No Google Photos JSON", r.stderr)
            self.assertEqual(listing(d), ["holiday.png"])


class LeavesOthersAlone(unittest.TestCase):
    def test_drive_and_own_photos_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "Takeout/Photos/P/a.png")
            write(d, "Takeout/Photos/P/a.png.json", sidecar("a.png"))
            write(d, "Takeout/Photos/P/package.json", b'{"name": "x"}')
            others = [write(d, "Takeout/Drive/world/level.json", b'{"title": "x"}'),
                      write(d, "Takeout/Drive/world/region.mca", b"game"),
                      write(d, "Takeout/Drive/thesis.docx", b"doc"),
                      write(d, "My camera/IMG_20200101_101010.png")]
            before = [mtime(p) for p in others]
            r = run(d, "--yes", "--dedupe")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual([mtime(p) for p in others], before)
            self.assertIn("Takeout/Photos/P/package.json", listing(d))

    def test_dry_run_and_no_answer_change_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, "P/a.png")
            write(d, "P/a.png.json", sidecar("a.png"))
            before = mtime(p), listing(d)
            r = run(d, "--dry-run")
            self.assertIn("Time: less than a minute", r.stdout)
            run(d)
            self.assertEqual((mtime(p), listing(d)), before)


class KeepOriginal(unittest.TestCase):
    def test_duplicate_is_fixed_and_original_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            src, copy = os.path.join(d, "My pics"), os.path.join(d, "My pics - fixed dates")
            p = write(src, "Family /a.png") if os.name != "nt" else write(src, "Family/a.png")
            write(src, os.path.basename(os.path.dirname(p)) + "/a.png.json", sidecar("a.png"))
            write(src, "Drive/notes.txt", b"x")
            before = mtime(p), listing(src), data(p)
            os.makedirs(copy + " (incomplete)/old")                     # from a stopped run
            r = run(src, "--yes", "--keep-original")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((mtime(p), listing(src), data(p)), before)
            fixed = [n for n in listing(copy) if n.endswith("a.png")]
            self.assertEqual([mtime(os.path.join(copy, n)) for n in fixed], [TS])
            self.assertFalse(any("notes" in n for n in listing(copy)))
            self.assertEqual(sorted(os.listdir(d)), ["My pics", "My pics - fixed dates"])
            run(src, "--yes", "--keep-original")                        # never overwrites
            self.assertTrue(os.path.isdir(copy + " (2)"))

    def test_preview_copies_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "x/a.png")
            write(d, "x/a.png.json", sidecar("a.png"))
            r = run(os.path.join(d, "x"), "--dry-run", "--keep-original")
            self.assertIn("originals are not touched", r.stdout)
            self.assertEqual(os.listdir(d), ["x"])

    def test_leftovers_of_a_stopped_run(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "x/a.png")
            write(d, "x/a.png_exiftool_tmp", b"half")
            write(d, "x/b.png_exiftool_tmp")                            # stopped during the swap
            for n in "ab":
                write(d, f"x/{n}.png.json", sidecar(f"{n}.png"))
            r = run(d, "--yes", "--keep-json")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual([mtime(os.path.join(d, "x", n + ".png")) for n in "ab"], [TS, TS])
            self.assertFalse([n for n in listing(d) if n.endswith("_tmp")])


class AnyPhotos(unittest.TestCase):
    NAME = "IMG_20200101_101010.png"

    def test_only_when_asked(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, "Album/" + self.NAME)
            write(d, "Album/" + self.NAME + "-info.json", b'{"title": "x", "permissions": []}')
            before = mtime(p)
            self.assertIn("--any-photos", run(d, "--yes").stderr)
            self.assertEqual(mtime(p), before)
            r = run(d, "--yes", "--any-photos")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn("INCOMPLETE", r.stdout)
            self.assertEqual(time.strftime("%Y%m%d%H%M%S", time.localtime(mtime(p))), "20200101101010")
            self.assertIn("Album/" + self.NAME + "-info.json", listing(d))

    @unittest.skipUnless(EXIFTOOL, "needs ExifTool")
    def test_date_inside_beats_the_name(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, "x/Family/" + self.NAME)
            subprocess.run([EXIFTOOL, "-q", "-m", "-overwrite_original",
                            "-DateTimeOriginal=2019:05:05 05:05:05", p], check=True)
            src = os.path.join(d, "Al\u00e9 pics")                  # accents must work too
            os.rename(os.path.join(d, "x"), src)
            r = run(src, "--yes", "--any-photos", "--keep-original")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            new = os.path.join(src + " - fixed dates", "Family", self.NAME)
            self.assertEqual(time.strftime("%Y%m%d%H%M%S", time.localtime(mtime(new))), "20190505050505")


class Archives(unittest.TestCase):
    FILES = {"Takeout/Google Fotos/Fotos von 2017/a.png": PNG,
             "Takeout/Google Fotos/Family /b.png": PNG}
    JSONS = {"Takeout/Google Fotos/Fotos von 2017/a.png.supplemental-metadata.json": sidecar("a.png"),
             "Takeout/Google Fotos/Family /b.png.supplemental-metadata.json": sidecar("b.png", TS + 5)}

    def zip(self, path, files):
        with zipfile.ZipFile(path, "w") as z:
            for n, data in files.items():
                z.writestr(n, data)

    def tgz(self, path, files):
        with tarfile.open(path, "w:gz") as t:
            for n, data in files.items():
                i = tarfile.TarInfo(n)
                i.size = len(data)
                t.addfile(i, io.BytesIO(data))

    def dates(self, d):
        out = os.path.join(d, "Takeout-extracted")
        return {os.path.basename(n): mtime(os.path.join(out, n))
                for n in listing(out) if n.endswith(".png")}

    def test_photo_and_json_in_different_parts(self):
        for make, ext in ((self.zip, "zip"), (self.tgz, "tgz")):
            for target in ("", f"x-001.{ext}"):              # the folder, or just one part
                with self.subTest(ext=ext, target=target), tempfile.TemporaryDirectory() as d:
                    make(os.path.join(d, f"x-001.{ext}"), self.FILES)
                    make(os.path.join(d, f"x-002.{ext}"), self.JSONS)
                    r = run(os.path.join(d, target), "--yes")
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertEqual(self.dates(d), {"a.png": TS, "b.png": TS + 5})
                    self.assertIn(f"x-001.{ext}", listing(d))

    def test_entries_cannot_escape(self):
        with tempfile.TemporaryDirectory() as d:
            self.zip(os.path.join(d, "x.zip"), {**self.FILES, **self.JSONS, "../../evil.txt": b"x"})
            sub = os.path.join(d, "out")
            r = run(d, "--yes", "--extract-to", sub)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("out/Takeout-extracted/evil.txt", listing(d))

    def test_damaged_archive_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.tgz")
            self.tgz(p, {**self.FILES, "Takeout/big.bin": os.urandom(300000)})
            with open(p, "r+b") as fh:
                fh.truncate(150000)
            r = run(d, "--yes")
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Traceback", r.stderr)
            self.assertFalse(os.path.exists(os.path.join(d, "Takeout-extracted")))

    def test_drive_only_archive_left_alone(self):
        for make, ext in ((self.zip, "zip"), (self.tgz, "tgz")):
            with self.subTest(ext=ext), tempfile.TemporaryDirectory() as d:
                make(os.path.join(d, "x-001." + ext),
                     {"Takeout/Drive/a.jpg": PNG, "Takeout/Drive/a.jpg-info.json": b"{}"})
                r = run(d, "--yes")
                self.assertIn("no Google Photos", r.stdout)
                self.assertEqual(listing(d), ["x-001." + ext])

    def test_unrelated_zip_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            self.zip(os.path.join(d, "game.zip"), {"game/readme.txt": b"x"})
            run(d, "--yes")
            self.assertEqual(listing(d), ["game.zip"])


@unittest.skipUnless(EXIFTOOL, "needs ExifTool")
class WithExifTool(unittest.TestCase):
    def test_json_zipped_and_removed_then_second_run_safe(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, "P/VID-20170714-WA0001.png")             # JSON knows the time, name doesn't
            write(d, "P/VID-20170714-WA0001.png.json", sidecar("VID-20170714-WA0001.png"))
            write(d, "P/metadata.json", b'{"title": "P", "access": "x"}')
            r = run(d, "--yes")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(listing(d), ["P/VID-20170714-WA0001.png", "takeout_json_backup.zip"])
            with zipfile.ZipFile(os.path.join(d, "takeout_json_backup.zip")) as z:
                self.assertIn("P/VID-20170714-WA0001.png.json", z.namelist())
            r = run(d, "--yes")                      # our own backup zip is not a Takeout
            self.assertIn("Nothing left to fix", r.stderr)
            self.assertEqual(listing(d), ["P/VID-20170714-WA0001.png", "takeout_json_backup.zip"])
            write(d, "P/new.png")
            write(d, "P/new.png.json", sidecar("new.png", TS + 9))
            r = run(d, "--yes")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(mtime(p), TS)
            self.assertEqual(mtime(os.path.join(d, "P", "new.png")), TS + 9)

    def test_second_run_from_the_folder_above(self):
        with tempfile.TemporaryDirectory() as d:
            files, clip = {}, "Takeout/P/video_20200101_101010.png"
            for i in range(30):
                files[f"Takeout/P/{i}.png"] = PNG
                files[f"Takeout/P/{i}.png.json"] = sidecar(f"{i}.png", TS + i)
            files[clip] = PNG
            files[clip + ".json"] = sidecar("video_20200101_101010.png")
            files["Takeout/P/gone.png.json"] = sidecar("gone.png")      # 1 orphan: stays behind
            with zipfile.ZipFile(os.path.join(d, "x.zip"), "w") as z:
                for n, data in files.items():
                    z.writestr(n, data)
            for _ in range(2):
                r = run(d, "--yes")
                self.assertEqual(mtime(os.path.join(d, "Takeout-extracted", *clip.split("/"))), TS,
                                 r.stdout + r.stderr)
            self.assertIn("Already fixed by an earlier run, skipped: 31", r.stdout)

    def test_missing_part_keeps_all_json(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "P/a.png")
            write(d, "P/a.png.json", sidecar("a.png"))
            write(d, "P/gone.png.json", sidecar("gone.png"))
            r = run(d, "--yes")
            self.assertIn("INCOMPLETE", r.stdout)
            self.assertEqual(listing(d), ["P/a.png", "P/a.png.json", "P/gone.png.json"])


class RenamedClip(unittest.TestCase):
    def test_renamed_motion_clip_still_matches(self):
        n = "PXL_1.MV.jpg.supplemental-metadata.json"
        self.assertEqual(f.FolderIndex([n]).find("PXL_1.mp4"), n)


if __name__ == "__main__":
    unittest.main()
