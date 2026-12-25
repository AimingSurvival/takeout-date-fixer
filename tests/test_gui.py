"""Clicks through the window with real buttons. Skipped where no window can open."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_takeout import TS, listing, mtime, sidecar, write  # noqa: E402
try:
    import tkinter
    tkinter.Tk().destroy()
    import takeout_gui as g
except (Exception, SystemExit):  # no tkinter, or no screen
    g = None


@unittest.skipUnless(g, "needs a screen and tkinter")
class Window(unittest.TestCase):
    def setUp(self):
        self.win = g.tk.Tk()
        self.app = g.App(self.win)
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, "My pics")
        self.photo = write(self.src, "P/a.png")
        write(self.src, "P/a.png.json", sidecar("a.png"))

    def tearDown(self):
        self.win.destroy()
        self.tmp.cleanup()

    def wait(self):
        end = time.time() + 60
        while self.app.proc and time.time() < end:
            self.win.update()
            time.sleep(0.02)
        self.assertIsNone(self.app.proc)

    def go(self, choice, answer=True):
        self.app.path.set(self.src)
        self.app.choice.set(choice)
        self.app.main.invoke()
        self.wait()
        self.assertEqual(self.app.main["text"], "Start", self.app.log)
        with mock.patch.object(g.messagebox, "askokcancel", return_value=answer) as asked:
            self.app.main.invoke()
        self.wait()
        return asked.called

    def test_keep_the_originals(self):
        before = mtime(self.photo)
        self.assertFalse(self.go("keep"))
        self.assertEqual(self.app.result, self.src + " - fixed dates")
        self.assertEqual(mtime(self.photo), before)
        self.assertEqual(mtime(os.path.join(self.app.result, "P", "a.png")), TS)

    def test_keep_only_the_correct_ones(self):
        self.assertTrue(self.go("replace"))
        self.assertEqual(mtime(self.photo), TS)
        self.assertEqual(os.listdir(self.tmp.name), ["My pics"])

    def test_cancel_changes_nothing(self):
        before = mtime(self.photo), listing(self.src)
        self.go("replace", answer=False)
        self.assertEqual((mtime(self.photo), listing(self.src)), before)

    def test_changing_a_choice_needs_a_new_check(self):
        self.go("replace", answer=False)
        self.app.choice.set("keep")
        self.assertEqual(self.app.main["text"], "Check")

    def test_photos_without_json_are_offered(self):
        os.remove(self.photo + ".json")
        os.rename(self.photo, os.path.join(self.src, "P", "IMG_20200101_101010.png"))
        self.app.path.set(self.src)
        self.app.main.invoke()
        self.wait()
        self.assertEqual(self.app.main["text"], "Use these photos")
        self.app.main.invoke()
        self.wait()
        self.assertEqual(self.app.main["text"], "Start", self.app.log)
        self.app.main.invoke()
        self.wait()
        self.assertEqual(listing(self.app.result), ["P/IMG_20200101_101010.png"])

    def test_wrong_folder_is_explained(self):
        self.app.path.set(os.path.join(self.tmp.name, "nope"))
        self.app.main.invoke()
        self.wait()
        self.assertIn("There is nothing at", self.app.summary)
        self.assertEqual(self.app.main["text"], "Check")


if __name__ == "__main__":
    unittest.main()
