import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import fix_takeout_dates as f  # noqa: E402
SCRIPT = os.path.join(ROOT, "prepare_for_upload.py")
MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 12


def sidecar(path, title, ts):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"title": title, "photoTakenTime": {"timestamp": str(ts)}}, fh)


def write(path, data=b""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


class NewMatching(unittest.TestCase):
    def find(self, media, *jsons):
        return f.find_json(media, [(*f.normalise_key(n), n) for n in jsons], {})

    def test_pixel_motion_clip(self):
        n = "PXL_20250825_093240172.MV.jpg.supplemental-metadata.json"
        self.assertEqual(self.find("PXL_20250825_093240172.MV", n), n)

    def test_case_insensitive(self):
        self.assertEqual(self.find("IMG_1.JPG", "img_1.jpg.json"), "img_1.jpg.json")

    def test_truncated_media_name(self):
        n = "a_very_long_original_file_name_from_ca.json"
        self.assertEqual(self.find("a_very_long_original_file_name_from_camera.jpg", n), n)

    def test_title_index(self):
        idx = [(*f.normalise_key("x.json"), "x.json")]
        self.assertEqual(f.find_json("photo.jpg", idx, {"photo.jpg": "x.json"}), "x.json")


class Timezones(unittest.TestCase):
    def jpeg(self, d, stamp, offset=None):
        """Minimal JPEG with DateTimeOriginal (+ OffsetTimeOriginal)."""
        import struct
        n = 2 if offset else 1
        ifd_off = 26                                   # IFD0 = 8 + 2 + 12 + 4
        data_off = ifd_off + 2 + 12 * n + 4
        tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", 1)
        tiff += struct.pack("<HHII", 0x8769, 4, 1, ifd_off) + b"\x00" * 4
        tiff += struct.pack("<H", n) + struct.pack("<HHII", 0x9003, 2, 20, data_off)
        if offset:
            tiff += struct.pack("<HHII", 0x9011, 2, 7, data_off + 20)
        tiff += b"\x00" * 4 + stamp.encode() + b"\x00" + (offset.encode() + b"\x00" if offset else b"")
        seg = b"Exif\x00\x00" + tiff
        p = os.path.join(d, "x.jpg")
        with open(p, "wb") as fh:
            fh.write(b"\xff\xd8\xff\xe1" + struct.pack(">H", len(seg) + 2) + seg + b"\xff\xd9")
        return p

    def test_exif_offset_is_honoured(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d:
            p = self.jpeg(d, "2025:08:26 14:14:43", "+00:00")
            want = int(datetime(2025, 8, 26, 14, 14, 43, tzinfo=timezone.utc).timestamp())
            self.assertEqual(f.read_exif_date(p)["ts"], want)
            utc_here = f.local_offset(want) == "+00:00"
            self.assertEqual(bool(f.read_exif_date(p).get("utc_stamped")), not utc_here)

    def test_camera_really_on_utc_not_flagged(self):
        import struct
        date = b"2025:01:05 10:00:00\x00"
        tiff = b"II*\x00" + struct.pack("<IH", 8, 1)
        tiff += struct.pack("<HHII", 0x8769, 4, 1, 26) + b"\x00" * 4
        tiff += struct.pack("<H", 3) + struct.pack("<HHII", 0x9003, 2, 20, 68)
        tiff += struct.pack("<HHII", 0x9011, 2, 7, 88) + struct.pack("<HHII", 0x9012, 2, 7, 88)
        tiff += b"\x00" * 4 + date + b"+00:00\x00"
        ts, old_stamp = f._exif_from_tiff(tiff)
        self.assertEqual(ts, 1736071200)
        self.assertFalse(old_stamp)

    def test_local_offset_not_flagged(self):
        from datetime import datetime
        with tempfile.TemporaryDirectory() as d:
            ts = int(datetime(2025, 8, 26, 14, 14, 43).timestamp())
            p = self.jpeg(d, "2025:08:26 14:14:43", f.local_offset(ts))
            m = f.read_exif_date(p)
            self.assertEqual(m["ts"], ts)
            self.assertFalse(m.get("utc_stamped"))

    def test_exif_without_offset_is_local(self):
        from datetime import datetime
        with tempfile.TemporaryDirectory() as d:
            p = self.jpeg(d, "2025:08:26 14:14:43")
            self.assertEqual(f.read_exif_date(p)["ts"], int(datetime(2025, 8, 26, 14, 14, 43).timestamp()))

    def test_photo_exif_written_as_local_time_with_offset(self):
        from datetime import datetime
        ts = int(datetime(2025, 8, 26, 19, 44, 43).timestamp())
        args = f.exif_args("a.jpg", {"ts": ts, "lat": 0, "lon": 0})
        self.assertIn("-AllDates=2025:08:26 19:44:43", args)
        self.assertIn(f"-OffsetTimeOriginal={f.local_offset(ts)}", args)

    def test_video_stays_utc(self):
        args = f.exif_args("a.mp4", {"ts": 0, "lat": 0, "lon": 0})
        self.assertIn("-QuickTime:CreateDate=1970:01:01 00:00:00", args)

    def test_parse_offset(self):
        self.assertEqual(f.parse_offset("+05:30").utcoffset(None).total_seconds(), 19800)
        self.assertEqual(f.parse_offset("-0400").utcoffset(None).total_seconds(), -14400)
        self.assertIsNone(f.parse_offset("   "))
        self.assertIsNone(f.parse_offset(None))


class NameBeatsJson(unittest.TestCase):
    def ts(self, *a):
        from datetime import datetime
        return int(datetime(*a).timestamp())

    def test_whatsapp_upload_date_loses(self):
        meta = {"ts": self.ts(2022, 11, 27, 8, 41), "lat": 1.0, "lon": 2.0}
        got = f.name_beats_json("IMG-20220124-WA0018.jpg", meta)
        self.assertEqual(got["ts"], self.ts(2022, 1, 24, 12, 0))
        self.assertEqual(got["lat"], 1.0)                       # GPS kept

    def test_whatsapp_same_day_json_kept(self):
        meta = {"ts": self.ts(2023, 9, 29, 17, 53), "lat": 0, "lon": 0}
        self.assertIsNone(f.name_beats_json("VID-20230929-WA0011.mp4", meta))

    def test_earlier_json_kept(self):
        meta = {"ts": self.ts(2024, 6, 2, 18, 13), "lat": 0, "lon": 0}
        self.assertIsNone(f.name_beats_json("VID-20240624-WA0002.3gp", meta))

    def test_long_video_end_time_loses(self):
        meta = {"ts": self.ts(2026, 3, 22, 11, 37, 31), "lat": 0, "lon": 0}
        self.assertEqual(f.name_beats_json("video_20260322_104430.mp4", meta)["ts"],
                         self.ts(2026, 3, 22, 10, 44, 30))

    def test_copy_saved_later_keeps_json(self):
        meta = {"ts": self.ts(2025, 12, 25, 17, 20, 44), "lat": 0, "lon": 0}
        self.assertIsNone(f.name_beats_json("IMG_20251226_005513.jpg", meta))

    def test_other_timezone_keeps_json(self):
        for h, mi in ((4, 30), (-2, -30), (5, 30)):      # 5:30 = PXL_ name in UTC, in India
            meta = {"ts": self.ts(2025, 12, 14, 19, 52, 33) + h * 3600 + mi * 60}
            self.assertIsNone(f.name_beats_json("PXL_20251214_195233123.jpg", meta))

    def test_agreeing_json_kept(self):
        meta = {"ts": self.ts(2025, 11, 25, 17, 47, 43), "lat": 0, "lon": 0}
        self.assertIsNone(f.name_beats_json("IMG_20251125_174743.jpg", meta))

    def test_no_date_in_name(self):
        self.assertIsNone(f.name_beats_json("VIDEO0085.mp4", {"ts": 1, "lat": 0, "lon": 0}))


class PrepareForUpload(unittest.TestCase):
    def run_script(self, root, *extra):
        return subprocess.run([sys.executable, SCRIPT, root, "--yes", *extra],
                              capture_output=True, text=True)

    def make_tree(self, d):
        root = os.path.join(d, "Google Photos")
        a = os.path.join(root, "Photos from 2020")
        write(os.path.join(a, "one.jpg"), b"one")
        sidecar(os.path.join(a, "one.jpg.supplemental-metadata.json"), "one.jpg", 1500000000)
        write(os.path.join(a, "one-edited.jpg"), b"one edited")
        write(os.path.join(a, "PXL_20200101_101010123.MV"), MP4)
        write(os.path.join(a, "x.mp4_exiftool_tmp"), b"junk")
        write(os.path.join(root, "Album", "one.jpg"), b"one")       # exact duplicate
        write(os.path.join(root, "Album", "metadata.json"), b"{}")
        write(os.path.join(root, "Empty", "Sub", "Thumbs.db"), b"x")
        return root

    def listing(self, root):
        return sorted(os.path.relpath(os.path.join(p, n), root).replace("\\", "/")
                      for p, _d, files in os.walk(root) for n in files)

    def test_dry_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.make_tree(d)
            before = self.listing(root)
            r = self.run_script(root, "--dry-run", "--dedupe", "--drop-edited")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.listing(root), before)

    def test_leaves_only_media(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.make_tree(d)
            r = self.run_script(root)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertEqual(self.listing(root), [
                "Album/one.jpg",
                "Photos from 2020/PXL_20200101_101010123.mp4",
                "Photos from 2020/one-edited.jpg",
                "Photos from 2020/one.jpg",
            ])
            self.assertFalse(os.path.exists(os.path.join(root, "Empty")))
            self.assertEqual(int(os.path.getmtime(
                os.path.join(root, "Photos from 2020", "one.jpg"))), 1500000000)
            self.assertTrue(os.path.exists(os.path.join(d, "upload_prep_report.txt")))

    def test_json_backed_up_before_delete(self):
        import zipfile
        with tempfile.TemporaryDirectory() as d:
            root = self.make_tree(d)
            for want in ("takeout_json_backup.zip", "takeout_json_backup(1).zip"):
                r = self.run_script(root)
                self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
                with zipfile.ZipFile(os.path.join(d, want)) as z:
                    self.assertIn("Photos from 2020/one.jpg.supplemental-metadata.json", z.namelist())
                sidecar(os.path.join(root, "Photos from 2020",
                                     "one.jpg.supplemental-metadata.json"), "one.jpg", 1500000000)

    def test_missing_export_part_warns(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.make_tree(d)
            self.assertNotIn("INCOMPLETE", self.run_script(root, "--dry-run").stdout)
            sidecar(os.path.join(root, "Album", "gone.jpg.json"), "gone.jpg", 1500000000)
            self.assertIn("INCOMPLETE", self.run_script(root, "--dry-run").stdout)

    def test_dedupe_and_drop_edited(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.make_tree(d)
            r = self.run_script(root, "--dedupe", "--drop-edited")
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            media = self.listing(root)
            self.assertEqual(sum(m.endswith("one.jpg") for m in media), 1)
            self.assertNotIn("Photos from 2020/one-edited.jpg", media)

    def test_nothing_deleted_when_exiftool_unusable(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.make_tree(d)
            before = self.listing(root)
            r = self.run_script(root, "--exif", "--exiftool", os.path.join(d, "missing-exiftool"))
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(self.listing(root), before)


if __name__ == "__main__":
    unittest.main()
