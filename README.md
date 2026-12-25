# takeout-date-fixer

Restore the dates on photos and videos exported with **Google Takeout**.

Takeout strips the capture date from many files and puts it in a separate
`.json` file next to each one. Your gallery then sorts everything by the day you
downloaded it. This script reads those JSON files and puts the real date back.

* **One command.** Give it the folder your Takeout is in: any folder name, any language, unpacked or still zipped.
* **Python standard library only** (3.9+). No packages to install.
* Shows what it will do and roughly how long it takes, then asks before changing anything.

## Quick start

1. Install [Python](https://www.python.org/downloads/) 3.9 or newer.
2. Install ExifTool, which writes the date *inside* each file. Google Photos and phones read that one.
   Windows: `winget install OliverBetz.ExifTool` · macOS: `brew install exiftool` · Debian/Ubuntu: `sudo apt install libimage-exiftool-perl`
3. Download this repo (green **Code** button → **Download ZIP**, then unzip it) and open a terminal in its folder.
   On Windows 11: open the folder, right-click an empty spot, **Open in Terminal**.
4. Run it on the folder where your Takeout is:

```bash
python takeout.py "D:\wherever\your takeout is"
```

(On macOS and Linux the command may be `python3`.) Without a path it asks for one.
Add `--dry-run` to only look.

### Prefer a window with buttons?

```bash
python takeout_gui.py
```

![The window: choose your Takeout, choose what happens to the originals, press Check, then Start](docs/window.png)

1. Choose the folder (or one zip) your Takeout is in.
2. Choose what happens to the originals:
   * **Keep the originals and make a duplicate with correct dates.** Needs double the space. Your folder stays as it is;
     the corrected copy goes into `<your folder> - fixed dates` next to it.
   * **Delete the wrong-date ones and keep only the correct-date photos.** Needs no extra space. The dates are corrected
     in the photos you have.
3. **Check** shows what will happen and how long it takes. **Start** does it.

Zip files you downloaded are never deleted. On Debian/Ubuntu the window needs `sudo apt install python3-tk`.

### Step by step in pictures (command)

The output is from a real run on a small made-up Takeout (two zips in `T:\My Downloads`).

![Step 1: run "winget install OliverBetz.ExifTool", then check "python --version" and "exiftool -ver"](docs/1-install.png)

![Step 2: run "python takeout.py" with your folder, answer y to unpack, read the preview, answer y to start](docs/2-run.png)

![Step 3: wait for "Done: 8 of 8 photos/videos have their date back"; the last line shows where the photos are](docs/3-done.png)

![Step 4: before, every file had the export date; after, each has its real date, also inside the file](docs/4-before-after.png)

### What it does

It works on your Downloads folder, the `Takeout` folder, a single album or one
`.zip`/`.tgz`/`.tar` (the other parts next to it are included). Then it:

1. **Unpacks the archives** if you haven't, all parts together, into `Takeout-extracted`. The archives
   stay as they are. It checks the free space first.
2. **Finds the Google Photos folders by what's in them**, not by their names. Documents, a Drive
   export and your own photo folders are left alone.
3. **Shows a preview and a time estimate**, and asks before it starts. While it works it shows the time left.
4. **Restores the dates**, and writes date and GPS inside the files.
5. **Moves the used JSON files into `takeout_json_backup.zip`**, so only your photos and videos remain.
   JSON files stay where they are if ExifTool is missing or part of the export seems to be missing.

No photo or video is deleted unless you add `--dedupe`. You can run it again safely,
for example after adding a missing part.

**How long does it take?** On a fast SSD, 5,000 normal photos take about a minute or two. Large
videos and external or network drives take longer, because every file is rewritten.

| Option | What it does |
|--------|--------------|
| `--dry-run` | Show the plan and time estimate, change nothing |
| `--yes` | Don't ask |
| `--keep-original` | Change nothing in your folder, make a corrected duplicate next to it (needs double the space) |
| `--any-photos` | Also accept photos without Google's JSON files, such as an album from Google Drive: uses the date inside each file, else the one in its name. The window offers this by itself |
| `--dedupe` | Also delete byte-identical copies, keeping one (Takeout puts album photos in two folders) |
| `--keep-json` | Leave the JSON files in place |
| `--extract-to FOLDER` | Unpack onto another drive |
| `--exiftool PATH` | Use this ExifTool if it isn't found automatically |

## The separate scripts

`takeout.py` uses these two. Run them yourself only if you want more control.

### fix_takeout_dates.py: only restore dates

Unpack **all** archives into the same folder first: a photo and its JSON can be in different parts.

```bash
python fix_takeout_dates.py "D:\Takeout\Google Photos" --dry-run
python fix_takeout_dates.py "D:\Takeout\Google Photos" --exif
```

ExifTool is found on PATH, in its usual install folders, or next to the script. If you use the zip
from exiftool.org on Windows, keep its `exiftool_files` folder next to it and rename
`exiftool(-k).exe` to `exiftool.exe`.

`--delete-json` deletes the used sidecars after a successful run, and **refuses to**
if you asked for `--exif` and ExifTool is unusable or wrote fewer than 90% of the
files. Sidecars of individual files ExifTool couldn't write are kept. Deleting is
permanent and the JSON is the only copy of GPS data, descriptions and favourites,
so keep your original Takeout archives until you've checked the result.

### prepare_for_upload.py: strip a folder down to photos and videos

`prepare_for_upload.py` (keep it next to `fix_takeout_dates.py`) restores the
dates and then strips the folder down to photos and videos only:

1. Restores dates (same options as above, including `--exif`).
2. Saves all JSON files to `takeout_json_backup.zip` next to the folder
   (`--no-json-backup` to skip), then deletes every `.json`, `metadata.json`, leftover `*_exiftool_tmp` files,
   `unmatched.txt`, `Thumbs.db`, `desktop.ini`, `.DS_Store` and any other non-media file.
   **Only point it at the `Google Photos` folder**: documents or game saves from a
   Drive export count as non-media files and would be deleted.
3. Renames Pixel motion clips (`.MV` / `.MP`, really MP4) to `.mp4` so Google Photos
   accepts them (`--keep-ext` to skip).
4. Removes empty folders.
5. Optional: `--dedupe` deletes byte-identical copies (Takeout puts the same photo in
   `Photos from YYYY` *and* in album folders); `--drop-edited` deletes `-edited`
   copies when the original is in the same folder.

```bash
python prepare_for_upload.py "D:\Takeout\Google Photos" --dry-run --dedupe
python prepare_for_upload.py "D:\Takeout\Google Photos" --dedupe --exif
```

It asks you to type `yes` before deleting (`--yes` skips that), stops without
deleting anything if `--exif` was requested and ExifTool is unusable or wrote fewer
than 90% of the files, and writes
`upload_prep_report.txt` next to the folder (not inside it) listing what was
deleted and which files still have no date. Deleting is permanent.

## Where each date comes from

In order of trust:

| # | Source | Notes |
|---|--------|-------|
| 1 | JSON next to the file | Handles `.supplemental-metadata.json`, names truncated by Google, `(1)` duplicates, `-edited` copies, Live Photo videos, Pixel `.MV`/`.MP` motion clips |
| 2 | JSON in another folder | Matched by the original filename inside the JSON; only used when unambiguous |
| 3 | EXIF already inside a JPEG | Camera's own date |
| 4 | Date in the filename | `IMG_20260213_165553`, `PXL_…`, `IMG20221211222953`, `IMG_260106_193115`, `1708145044972.jpg`, `IMG-20230101-WA0001` (no time, so 12:00) |
| 5 | `--folder-year` (opt-in) | `Photos from 2023` → 1 Jan 2023. Last resort, approximate |

Files with no source are listed at the end (`takeout.py`) or in `unmatched.txt` (`fix_takeout_dates.py`).

**Incomplete exports.** The summary counts JSON files whose photo isn't in the folder
at all. If there are many, part of the export (`-001`, `-002`, ...) is probably
missing, and the script warns you.

**Filename beats a JSON date that is too late.** Google's JSON is sometimes the
*upload* time (typical for WhatsApp files and old backups, where hundreds of files
share one backup day) or the *end* of a long video. So the filename wins if:

* the name has a date **and** time (`video_20260322_104430`) and the JSON is more than 5 minutes **later**, or
* the name has only a date (`IMG-20220806-WA0000`) and the JSON is more than 36 hours **later**.

The JSON wins if it is **earlier** (the name is then when an edited copy or collage
was saved), or if the two differ by exact quarter hours: that's the same moment
named in another timezone (travel, or Pixel `PXL_` names, which are in UTC).

GPS from the JSON is still used. These files are counted as `filename-over-json`.

**Time zones.** Google's JSON times are UTC. Photos get the date written as
*local* wall-clock time plus your computer's UTC offset (e.g. `19:44:43` with
`OffsetTimeOriginal=+05:30`). A photo taken in another timezone keeps the right
moment, but shows the clock time of your computer's timezone.
Videos get UTC, as the QuickTime format requires. Dates in filenames are treated
as local time, so a `PXL_` file with no JSON and no EXIF can be off by your UTC
offset. When reading a date already inside a JPEG, its `OffsetTime*` tag
is honoured.

Versions 1.x and 2.0 stamped photos as UTC (`+00:00`), which can show the wrong clock
time in galleries. With `--exif`, those are recognised (`OffsetTimeOriginal` is UTC
but `OffsetTimeDigitized` isn't) and rewritten to local time.

## Options of fix_takeout_dates.py

| Option | What it does |
|--------|--------------|
| `--dry-run` | Show what would happen, change nothing |
| `--exif` | Write date/GPS into files with ExifTool (found automatically) |
| `--exiftool PATH` | Use this ExifTool (implies `--exif`) |
| `--jobs N` | Run N ExifTool processes in parallel (default: up to 4) |
| `--quiet` | Dry run: print only the summary, not every file |
| `--skip-unchanged` | Re-runs: don't rewrite EXIF for files whose modified date already equals the restored date (UTC-stamped photos are still fixed) |
| `--folder-year` | Last-resort year from `Photos from YYYY` folders |
| `--no-filename-dates` | Don't fall back to dates in filenames |
| `--delete-json` | Delete used JSON sidecars when done (guarded, see above) |
| `--exif-from-mtime` | **Recovery.** JSON already deleted? Write EXIF from each file's current modified date |

## Recovery: I already deleted the JSON files

If a previous run already set the file dates, they still sit in each file's
modified time. Run:

```bash
python fix_takeout_dates.py "D:\Takeout\Google Photos" --exif-from-mtime --exif --dry-run
```

then again without `--dry-run`. It skips files that already have an EXIF date and
files newer than the Takeout export (they never got a real date). GPS from deleted
JSON can't be recovered this way, so re-extract the zips if you need it.

## Limitations

* Only JPEG EXIF is *read* (to find existing dates); ExifTool *writes* whatever it supports.
  Some formats (e.g. `.avi`, `.mkv`, `.wmv`) can't be written; those still get file dates.
* The created date (not just modified) is set on Windows; on macOS only if Xcode's `SetFile` is installed.
* Photos with no JSON, no EXIF and no date in the filename stay undated.
* `fix_takeout_dates.py` handles albums that duplicate a photo per folder and doesn't
  de-duplicate; use `--dedupe` of the other two scripts for that.

## Development

```bash
python -m unittest discover -s tests -v
```

GitHub Actions runs the tests on Windows, macOS and Linux after every push. Tests that need ExifTool or a screen are
skipped where those are missing.

## License

MIT
