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
