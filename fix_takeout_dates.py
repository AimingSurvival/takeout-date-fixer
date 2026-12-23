#!/usr/bin/env python3
"""
fix_takeout_dates.py - restore photo/video dates from Google Takeout JSON sidecars.

Pure Python 3.9+ standard library. Works on Windows, macOS and Linux.

What it does
  * Finds every media file in the folder tree and its matching .json sidecar
    (handles the newer ".supplemental-metadata.json" names, truncated names,
    "(1)" duplicates, "-edited" copies, Live Photo / Pixel motion videos
    (.MP / .MV) ).
  * Sets the file's modified time (and created time on Windows/macOS) to the
    original "photoTakenTime".
  * OPTIONAL: if `exiftool` is installed, also writes the date (and GPS, if
    present) into the file's metadata so every gallery app shows it correctly.
    Runs several exiftool processes in parallel (--jobs).
  * OPTIONAL: deletes the matched JSON files afterwards (--delete-json), but
    only if the run succeeded (with --exif: only if ExifTool really wrote them).
    For a fully upload-ready folder use prepare_for_upload.py instead.

Most people want takeout.py instead: one command that finds everything by itself.

Usage
  python fix_takeout_dates.py "C:\\Users\\me\\Takeout\\Google Photos" --dry-run
  python fix_takeout_dates.py "C:\\Users\\me\\Takeout\\Google Photos"
  python fix_takeout_dates.py "/path/to/Takeout" --exif --delete-json

Tip: run with --dry-run first and check unmatched.txt.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

__version__ = "2.5.0"

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".3gp", ".mts", ".m2ts",
             ".wmv", ".mpg", ".mpeg", ".webm", ".mp", ".mv"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp",
             ".tif", ".tiff", ".dng", ".raw", ".arw", ".cr2", ".cr3", ".nef",
             ".orf", ".rw2", ".avif"}
MEDIA_EXT = IMAGE_EXT | VIDEO_EXT
LIVE_IMAGE_EXT = (".jpg", ".jpeg", ".heic", ".heif", ".png")
EDIT_TAGS = ("-edited", "-bearbeitet", "-modifié", "-editado", "-modificato")
SUPP = "supplemental-metadata"
DUP_RE = re.compile(r"\((\d+)\)$")
EMPTY = {"lat": 0.0, "lon": 0.0, "alt": 0.0, "title": None}


def ext_of(name):
    return os.path.splitext(name)[1].lower()


def show(path):
    """Path without Windows' long-path prefix."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path[4:] if path.startswith("\\\\?\\") else path


def long_path(path):
    """Absolute path; on Windows with the prefix that allows > 260 characters and
    folders ending in a space (local drives and \\\\server\\share)."""
    path = os.path.abspath(path)
    if os.name != "nt" or path.startswith("\\\\?\\"):
        return path
    return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path


def human_time(sec):
    if sec < 60:
        return f"{max(1, round(sec))} sec"
    if sec < 3600:
        return f"{round(sec / 60)} min"
    return f"{int(sec // 3600)} h {int(sec % 3600 // 60)} min"


class Progress:
    """'Writing dates  42%  about 3 min left', from the work really done so far."""

    def __init__(self, label, total):
        self.label, self.total, self.done = label, max(1, total), 0
        self.start = self.last = time.monotonic()
        self.step = 0.5 if sys.stdout.isatty() or os.environ.get("TAKEOUT_GUI") else 15
        self.end = "\r" if sys.stdout.isatty() else "\n"

    def update(self, done):
        self.done = min(done, self.total)
        now = time.monotonic()
        if now - self.last < self.step:
            return
        self.last = now
        frac = self.done / self.total
        left = (f"about {human_time((now - self.start) * (1 - frac) / frac)} left"
                if frac > 0.01 else "estimating time...")
        print(f"  {self.label}  {frac:4.0%}  {left:<30}", end=self.end, flush=True)

    def finish(self):
        print(f"  {self.label}  done in {human_time(time.monotonic() - self.start):<30}", flush=True)


def _meta(ts, **extra):
    d = dict(EMPTY, ts=ts)
    d.update(extra)
    return d


# ------------------------------------------------- date from the filename
NAME_DT = re.compile(
    r"(?<!\d)((?:19|20)\d{2})[-_]?(0[1-9]|1[0-2])[-_]?(0[1-9]|[12]\d|3[01])"
    r"(?:[-_ T]?([01]\d|2[0-3])([0-5]\d)([0-5]\d)\d{0,3})?(?!\d)")
YYMMDD_RE = re.compile(
    r"(?<!\d)(\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])[_-]"
    r"([01]\d|2[0-3])([0-5]\d)([0-5]\d)(?!\d)")
EPOCH_RE = re.compile(r"^(\d{13}|\d{10})$")
_NOW = datetime.now()


def date_from_filename(name):
    """IMG_20260213_165553, PXL_20250825_090921099, IMG20221211222953,
    video_20260322_142155, IMG-20230101-WA0001 (date only -> 12:00)."""
    m = NAME_DT.search(name)
    if not m:
        return None
    y, mo, d, h, mi, se = m.groups()
    try:
        dt = datetime(int(y), int(mo), int(d), int(h or 12), int(mi or 0), int(se or 0))
        ts = int(dt.timestamp())
    except (ValueError, OverflowError, OSError):
        return None
    if ts < 0 or dt > _NOW:
        return None
    return _meta(ts, local=True)


def date_from_filename_extra(name):
    """Epoch-style names (1708145044972.jpg) and YYMMDD_HHMMSS (IMG_260106_193115)."""
    stem = os.path.splitext(name)[0]
    if EPOCH_RE.match(stem):
        v = int(stem)
        ts = v // 1000 if len(stem) == 13 else v
        if 946684800 <= ts <= _NOW.timestamp():          # 2000 .. now
            return _meta(ts)
        return None
    m = YYMMDD_RE.search(stem)
    if m:
        yy, mo, d, h, mi, se = (int(x) for x in m.groups())
        try:
            dt = datetime(2000 + yy, mo, d, h, mi, se)
        except ValueError:
            return None
        if dt <= _NOW:
            return _meta(int(dt.timestamp()), local=True)
    return None


# ------------------------------------------------- date already inside a JPEG
def _exif_from_tiff(t):
    if len(t) < 8 or t[:2] not in (b"II", b"MM"):
        return None
    bo = "little" if t[:2] == b"II" else "big"

    def rd(o, n):
        return int.from_bytes(t[o:o + n], bo)

    def ifd(off):
        out = {}
        if off + 2 > len(t):
            return out
        for k in range(rd(off, 2)):
            e = off + 2 + k * 12
            if e + 12 > len(t):
                break
            tag, typ, cnt = rd(e, 2), rd(e + 2, 2), rd(e + 4, 4)
            if typ == 2 and 0 < cnt < 64:                   # ASCII (dates, offsets)
                vo = e + 8 if cnt <= 4 else rd(e + 8, 4)
                out[tag] = t[vo:vo + cnt].split(b"\x00")[0].decode("ascii", "ignore")
            elif typ == 4 and cnt == 1:
                out[tag] = rd(e + 8, 4)
        return out

    i0 = ifd(rd(4, 4))
    ex = ifd(i0[0x8769]) if isinstance(i0.get(0x8769), int) else {}
    # (date, its OffsetTime* tag): DateTimeOriginal, CreateDate, ModifyDate
    for val, off in ((ex.get(0x9003), ex.get(0x9011)), (ex.get(0x9004), ex.get(0x9012)),
                     (i0.get(0x0132), ex.get(0x9010))):
        if isinstance(val, str) and len(val) >= 19 and not val.startswith("0000"):
            try:
                dt = datetime.strptime(val[:19], "%Y:%m:%d %H:%M:%S")
                tz = parse_offset(off)
                if tz is not None:           # the file says which timezone it is in
                    # Versions 1.x/2.0 wrote OffsetTimeOriginal=+00:00 but never
                    # OffsetTimeDigitized; a camera really on UTC writes both.
                    old_stamp = (off is ex.get(0x9011) and not tz.utcoffset(None)
                                 and parse_offset(ex.get(0x9012)) != timezone.utc)
                    return int(dt.replace(tzinfo=tz).timestamp()), old_stamp
                return int(dt.timestamp()), False  # no offset: this computer's local time
            except (ValueError, OverflowError, OSError):
                pass
    return None


OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


def parse_offset(s):
    """'+05:30' -> timezone(+5:30); anything else -> None."""
    m = OFFSET_RE.match(s.strip()) if isinstance(s, str) else None
    if not m:
        return None
    mins = int(m.group(2)) * 60 + int(m.group(3))
    if mins > 14 * 60:
        return None
    return timezone(timedelta(minutes=-mins if m.group(1) == "-" else mins))


def local_offset(ts):
    """This computer's UTC offset at `ts`, as '+05:30'."""
    z = datetime.fromtimestamp(ts).astimezone().strftime("%z") or "+0000"
    return f"{z[:3]}:{z[3:5]}"


def read_exif_date(path):
    """Date already stored inside a JPEG (stdlib-only EXIF reader)."""
    if ext_of(path) not in (".jpg", ".jpeg"):
        return None
    try:
        with open(path, "rb") as f:
            data = f.read(262144)
    except OSError:
        return None
    if data[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            break
        if data[i + 1] == 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xDA:
            break
        seglen = int.from_bytes(data[i + 2:i + 4], "big")
        if marker == 0xE1 and data[i + 4:i + 10] == b"Exif\x00\x00":
            r = _exif_from_tiff(data[i + 10:i + 2 + seglen])
            if not r:
                return None
            ts, old_stamp = r
            meta = _meta(ts, local=True, from_exif=True)
            # Stamped as UTC by an older version of this script on a computer that
            # isn't on UTC: galleries would show the UTC clock time. Worth rewriting.
            if old_stamp and local_offset(ts) != "+00:00":
                meta["utc_stamped"] = True
            return meta
        i += 2 + seglen
    return None


FOLDER_YEAR_RE = re.compile(r"^Photos from (\d{4})$")


def date_from_folder_year(folder):
    m = FOLDER_YEAR_RE.match(os.path.basename(folder.rstrip("\\/")))
    if not m:
        return None
    return _meta(int(datetime(int(m.group(1)), 1, 1, 12).timestamp()), local=True)


# ----------------------------------------------------------------- JSON
def read_meta(path):
    try:
        if os.path.getsize(path) > 2_000_000:      # sidecars are a few KB
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    ts = None
    for field in ("photoTakenTime", "creationTime"):
        try:
            ts = int(data[field]["timestamp"])
            if ts > 0:
                break
        except (KeyError, TypeError, ValueError):
            ts = None
    if not ts or ts <= 0:
        return None
    geo = data.get("geoData")
    if not isinstance(geo, dict):
        geo = {}
    title = data.get("title")
    return {"ts": ts, "lat": geo.get("latitude", 0.0) or 0.0,
            "lon": geo.get("longitude", 0.0) or 0.0,
            "alt": geo.get("altitude", 0.0) or 0.0,
            "title": title if isinstance(title, str) else None}


def split_dup(name):
    """'photo(1).jpg' -> ('photo.jpg', '(1)'); 'photo.jpg' -> ('photo.jpg', '')."""
    stem, ext = os.path.splitext(name)
    m = DUP_RE.search(stem)
    if m:
        return stem[:m.start()] + ext, m.group(0)
    return name, ""


def normalise_key(json_name):
    """Strip '.json' and a trailing '(n)'; return (key, dup)."""
    key = json_name[:-5]
    m = DUP_RE.search(key)
    if m:
        return key[:m.start()], m.group(0)
    return key, ""


def json_target(key):
    """'a.jpg.supplemental-metadat' -> 'a.jpg'  (any non-empty prefix of SUPP)."""
    i = key.rfind(".")
    if i > 0:
        rest = key[i + 1:]
        if rest and SUPP.startswith(rest):
            return key[:i]
    return key


def candidates_for(media_name):
    """Names to try for a media file (original, and without -edited)."""
    names = [media_name]
    stem, ext = os.path.splitext(media_name)
    for tag in EDIT_TAGS:
        if stem.endswith(tag):
            names.append(stem[:-len(tag)] + ext)
    return names


class FolderIndex:
    """O(1) sidecar lookup for one folder (case-insensitive)."""

    def __init__(self, json_names, titles=None):
        """titles: original title -> json filename (from the JSON contents)."""
        self.exact, self.prefix, self.title = {}, [], dict(titles or {})
        for f in json_names:
            key, dup = normalise_key(f)
            k = key.lower()
            self.exact.setdefault((k, dup), f)
            t = json_target(k)
            if t != k:
                self.exact.setdefault((t, dup), f)
            if len(k) >= 30:                    # Google truncates long names
                self.prefix.append((k, dup, f))

    @classmethod
    def for_folder(cls, folder, json_names, meta_cache):
        titles = {}
        for f in json_names:
            m = meta_cache.get(os.path.join(folder, f))
            if m and m["title"] and not normalise_key(f)[1]:
                titles.setdefault(m["title"], f)
        return cls(json_names, titles)

    def _lookup(self, name):
        base, dup = split_dup(name)
        b = base.lower()
        j = self.exact.get((b, dup))
        if j:
            return j
        for k, jd, jn in self.prefix:
            if jd == dup and b.startswith(k):
                return jn
        return None

    def find(self, media_name):
        for cand in candidates_for(media_name):
            j = self._lookup(cand)
            if j:
                return j
            if not split_dup(cand)[1] and cand in self.title:
                return self.title[cand]
        # Live Photo / Pixel motion video: shares the still image's JSON.
        stem, ext = os.path.splitext(media_name)
        if ext.lower() in VIDEO_EXT:
            for img in LIVE_IMAGE_EXT:
                # IMG.mp4 -> IMG.jpg, X.MV -> X.MV.jpg, X.mp4 (renamed clip) -> X.MV.jpg
                for base in (stem + img, media_name + img, stem + ".mv" + img, stem + ".mp" + img):
                    j = self._lookup(base)
                    if j:
                        return j
        return None


def find_json(media_name, json_index, title_index):
    """Compatibility helper. json_index: list of (key, dup, filename)."""
    return FolderIndex([j for _k, _d, j in json_index], title_index).find(media_name)


def scan(root):
    """Walk once. Returns [(folder, media_files, json_files, other_files)]."""
    out = []
    for folder, _dirs, files in os.walk(root):
        media, jsons, other = [], [], []
        for f in files:
            e = ext_of(f)
            if e == ".json":
                jsons.append(f)
            elif e in MEDIA_EXT:
                media.append(f)
            else:
                other.append(f)
        out.append((folder, media, jsons, other))
    return out


def load_all_meta(tree, workers=16):
    """Read every JSON exactly once (threaded). Returns path -> meta."""
    paths = [os.path.join(folder, j) for folder, _m, jsons, _o in tree for j in jsons]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return dict(zip(paths, ex.map(read_meta, paths)))


def photo_folders(tree, meta_cache):
    """The part of `tree` that is a Google Photos export, whatever the folders are
    called: folders holding photo sidecars (recognised by their content), plus
    folders where at least half of the media is named in one of those sidecars."""
    titles = {m["title"].lower() for m in meta_cache.values() if m and m["title"]}
    out = []
    for entry in tree:
        folder, media, jsons, _other = entry
        sidecar = any((meta_cache.get(os.path.join(folder, j)) or EMPTY)["title"] for j in jsons)
        known = sum(f.lower() in titles for f in media)
        if sidecar or (known and known * 2 >= len(media)):
            out.append(entry)
    return out


def build_global_index(meta_cache):
    """title -> {'ts': set of timestamps, 'meta': meta}, across ALL folders."""
    idx = {}
    for m in meta_cache.values():
        if m and m["title"]:
            e = idx.setdefault(m["title"], {"ts": set(), "meta": m})
            e["ts"].add(m["ts"])
    return idx


def name_beats_json(name, meta):
    """Google's JSON date is sometimes too LATE: the upload time (WhatsApp files,
    old backups) or the end of a long video. A date in the filename wins when:
      * the name has date AND time (video_20260322_104430) and the JSON is > 5 min
        later, unless the gap is a whole timezone offset (see below), or
      * the name has only a date (IMG-20220806-WA0000) and the JSON is > 36 h later.
    The JSON wins when it is EARLIER (the name is then the time an edited copy or
    collage was saved) and when both agree to the second apart from a multiple of
    15 minutes: same moment, name written in another timezone (travel, or Pixel
    PXL_ names, which are in UTC).
    Returns the JSON meta with the filename's time (GPS kept), or None."""
    m = NAME_DT.search(name)
    nm = date_from_filename(name) or date_from_filename_extra(name)
    if not nm or not nm.get("local"):
        return None
    full = (m is not None and m.group(4) is not None) or (m is None and YYMMDD_RE.search(name))
    d = meta["ts"] - nm["ts"]
    other_tz = abs(d) <= 26 * 3600 and abs(d - round(d / 900) * 900) <= 2
    if (full and d > 300 and not other_tz) or (not full and d > 36 * 3600):
        return dict(meta, ts=nm["ts"], local=True)
    return None


def global_meta(name, gindex):
    """JSON from ANY folder by original title, only when unambiguous."""
    for cand in candidates_for(name):
        if split_dup(cand)[1]:
            continue
        e = gindex.get(cand)
        if e and len(e["ts"]) == 1:
            return e["meta"]
    return None


# ------------------------------------------------------------- timestamps
if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                 wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                 wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _PFT = ctypes.POINTER(wintypes.FILETIME)
    _k32.SetFileTime.argtypes = [wintypes.HANDLE, _PFT, _PFT, _PFT]
    _k32.SetFileTime.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _INVALID = wintypes.HANDLE(-1).value

    def apply_fs_time(path, ts):
        """Set created + accessed + modified in one call."""
        h = _k32.CreateFileW(path, 0x100, 0x7, None, 3, 0x80, None)  # WRITE_ATTRIBUTES
        if h in (_INVALID, None, 0):
            os.utime(path, (ts, ts))
            return
        try:
            t = int((ts + 11644473600) * 10_000_000)
            ft = wintypes.FILETIME(t & 0xFFFFFFFF, t >> 32)
            ok = _k32.SetFileTime(h, ctypes.byref(ft), ctypes.byref(ft), ctypes.byref(ft))
        finally:
            _k32.CloseHandle(h)
        if not ok:
            os.utime(path, (ts, ts))
else:
    _SETFILE = sys.platform == "darwin" and shutil.which("SetFile")

    def apply_fs_time(path, ts):
        if _SETFILE:
            d = datetime.fromtimestamp(ts).strftime("%m/%d/%Y %H:%M:%S")
            subprocess.run([_SETFILE, "-d", d, path], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.utime(path, (ts, ts))


# ------------------------------------------------------------------ exiftool
EXIFTOOL = "exiftool"


def exif_args(path, meta):
    ts = meta["ts"]
    is_video = ext_of(path) in VIDEO_EXT
    if is_video:          # QuickTime dates are UTC by spec
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y:%m:%d %H:%M:%S")
        args = [f"-QuickTime:CreateDate={dt}", f"-QuickTime:ModifyDate={dt}",
                f"-QuickTime:MediaCreateDate={dt}", f"-QuickTime:MediaModifyDate={dt}",
                f"-QuickTime:TrackCreateDate={dt}", f"-QuickTime:TrackModifyDate={dt}"]
    else:                 # EXIF: local wall-clock time + its UTC offset, so galleries
        dt = datetime.fromtimestamp(ts).strftime("%Y:%m:%d %H:%M:%S")   # show 19:44, not 14:14
        off = local_offset(ts)
        args = [f"-AllDates={dt}", f"-OffsetTimeOriginal={off}",
                f"-OffsetTimeDigitized={off}", f"-OffsetTime={off}"]
    lat, lon = meta.get("lat") or 0.0, meta.get("lon") or 0.0
    if lat or lon:
        if is_video:
            c = f"{lat}, {lon}, {meta.get('alt') or 0}"
            args += [f"-Keys:GPSCoordinates={c}", f"-UserData:GPSCoordinates={c}"]
        else:
            args += [f"-GPSLatitude={abs(lat)}", f"-GPSLatitudeRef={'N' if lat >= 0 else 'S'}",
                     f"-GPSLongitude={abs(lon)}", f"-GPSLongitudeRef={'E' if lon >= 0 else 'W'}"]
    return args


def exiftool_works():
    try:
        r = subprocess.run([EXIFTOOL, "-ver"], capture_output=True, text=True)
    except OSError as e:
        print(f"! Could not start exiftool: {e}")
        return False
    if r.returncode != 0 or not r.stdout.strip():
        print("! exiftool did not run correctly:\n  " + (r.stderr or r.stdout).strip())
        return False
    print(f"exiftool {r.stdout.strip()} OK")
    return True


def find_exiftool():
    """ExifTool on PATH, next to this script, or in the usual install folders."""
    found = shutil.which("exiftool")
    if found:
        return found
    here = os.path.dirname(os.path.abspath(__file__))
    dirs = [here]
    try:
        dirs += [e.path for e in os.scandir(here) if e.is_dir() and "exiftool" in e.name.lower()]
    except OSError:
        pass
    if os.name == "nt":
        for var, sub in (("LOCALAPPDATA", "Programs"), ("ProgramFiles", ""), ("ProgramFiles(x86)", "")):
            if os.environ.get(var):
                dirs.append(os.path.join(os.environ[var], sub, "ExifTool"))
        names = ("exiftool.exe",)
    else:
        dirs += ["/usr/local/bin", "/opt/homebrew/bin", "/opt/local/bin"]
        names = ("exiftool",)
    for d in dirs:
        for n in names:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    return None


def setup_exiftool(path_override, wanted):
    """Returns True if exiftool can be used."""
    global EXIFTOOL
    if path_override:
        EXIFTOOL = os.path.abspath(path_override)
        wanted = True
    if not wanted:
        return False
    if not path_override:
        EXIFTOOL = find_exiftool() or EXIFTOOL
    if not shutil.which(EXIFTOOL):
        print("! exiftool not found - skipping EXIF writing (file dates will still be fixed).")
        return False
    if not exiftool_works():
        print("! Skipping EXIF writing (file dates will still be fixed).")
        return False
    return True


def _exiftool_chunk(chunk):
    with tempfile.NamedTemporaryFile("w", suffix=".args", delete=False, encoding="utf-8") as af:
        for path, meta in chunk:
            for a in exif_args(path, meta):
                af.write(a + "\n")
            af.write(show(path) + "\n-execute\n")
        argfile = af.name
    try:
        r = subprocess.run(
            [EXIFTOOL, "-@", argfile, "-common_args", "-charset", "filename=utf8",
             "-api", "LargeFileSupport=1", "-overwrite_original", "-P", "-m"],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
    finally:
        os.unlink(argfile)
    out = r.stdout + "\n" + r.stderr
    updated = sum(int(n) for n in re.findall(r"(\d+) (?:image |video )?files? updated", r.stdout))
    errors = re.findall(r"^Error.*$", out, re.M)
    return updated, errors


def read_inside_dates(paths, workers=4, chunk_size=100):
    """Dates inside videos, HEIC, PNG, ... read with ExifTool: {path: timestamp}."""
    def read(chunk):
        with tempfile.NamedTemporaryFile("w", suffix=".args", delete=False, encoding="utf-8") as af:
            af.write("\n".join(["-json", "-charset", "filename=utf8", "-api", "QuickTimeUTC=1",
                                "-api", "LargeFileSupport=1", "-d", "%s", "-DateTimeOriginal", "-CreateDate"]
                               + [show(p) for p in chunk]))
        try:
            r = subprocess.run([EXIFTOOL, "-@", af.name], capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            rows = json.loads(r.stdout or "[]")
        except (OSError, ValueError):
            rows = []
        finally:
            os.unlink(af.name)
        by_name = {show(p).replace("\\", "/"): p for p in chunk}
        out = {}
        for row in rows:
            for tag in ("DateTimeOriginal", "CreateDate"):
                try:
                    ts = int(row.get(tag))
                except (TypeError, ValueError):       # missing or 0000:00:00
                    continue
                p = by_name.get(str(row.get("SourceFile")).replace("\\", "/"))
                if p and 631152000 < ts < time.time() + 86400:      # 1990 .. now
                    out[p] = ts
                    break
        return out

    found = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for part in ex.map(read, [paths[i:i + chunk_size] for i in range(0, len(paths), chunk_size)]):
            found.update(part)
    return found


def job_cost(path):
    """Work units for the progress display: bytes + a fixed cost per file."""
    try:
        return os.path.getsize(path) + 3_000_000
    except OSError:
        return 3_000_000


def run_exiftool(jobs, workers=None, chunk_size=50):
    """jobs: list of (path, meta). Several exiftool processes in parallel.
    Returns (number of files updated, set of paths ExifTool reported errors for)."""
    if not jobs:
        return 0, set()
    workers = workers or min(4, os.cpu_count() or 1)
    # big videos last so small files finish fast and progress is meaningful
    jobs = sorted(jobs, key=lambda j: ext_of(j[0]) in VIDEO_EXT)
    chunks = [jobs[i:i + chunk_size] for i in range(0, len(jobs), chunk_size)]
    costs = [sum(job_cost(p) for p, _m in c) for c in chunks]
    progress = Progress("Writing dates into files", sum(costs))
    done = updated = 0
    errors = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_exiftool_chunk, c): cost for c, cost in zip(chunks, costs)}
        for fut in as_completed(futs):
            u, e = fut.result()
            done += futs[fut]
            updated += u
            errors += e
            progress.update(done)
    progress.finish()
    print(f"ExifTool updated {updated} of {len(jobs)} files ({len(errors)} errors).")
    if errors:
        print("Files ExifTool could not write (their file dates were still fixed):")
        for e in errors[:15]:
            print("   " + e)
        if len(errors) > 15:
            print(f"   ... and {len(errors) - 15} more")
    if updated == 0:
        print("! Nothing was written.")
    failed = {show(p) for p, _m in jobs
              if any(e.replace("\\", "/").endswith(show(p).replace("\\", "/")) for e in errors)}
    return updated, failed


# --------------------------------------------------------------------- modes
def long_path_root(root):
    root = long_path(root)
    if not os.path.isdir(root):
        sys.exit(f"Not a folder: {show(root)}")
    return root


def exif_from_mtime(root, dry_run, workers):
    cutoff = None
    m = re.search(r"takeout-(\d{8})T(\d{6})Z", root, re.I)
    if m:   # files newer than the export itself never got a real date
        cutoff = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S") \
            .replace(tzinfo=timezone.utc).timestamp()
    jobs, undated, has_exif = [], 0, 0
    for folder, media, _j, _o in scan(root):
        for f in media:
            path = os.path.join(folder, f)
            try:
                mt = int(os.path.getmtime(path))
            except OSError:
                continue
            if cutoff and mt >= cutoff:
                undated += 1
                continue
            if read_exif_date(path):
                has_exif += 1
                continue
            meta = _meta(mt)
            nm = date_from_filename(f) or date_from_filename_extra(f)
            if nm and nm.get("local") and abs(nm["ts"] - mt) <= 1:
                meta["local"] = True        # date came from the filename (local time)
            jobs.append((path, meta))
    print(f"To write: {len(jobs)} | already have EXIF date: {has_exif} | "
          f"skipped (no real date): {undated}")
    if dry_run:
        print("(dry run - nothing written)")
        return
    run_exiftool(jobs, workers)
    for path, meta in jobs:
        apply_fs_time(path, meta["ts"])


def run(root, dry_run=False, use_exif=False, filename_dates=True, folder_year=False,
        delete_json=False, workers=None, verbose=True, write_unmatched=True,
        exif_wanted=None, skip_unchanged=False, tree=None, inside=None):
    """Restore dates under `root` (already passed through long_path_root).
    exif_wanted: EXIF was requested (even if ExifTool turned out unusable).
    tree: only work on these scan() entries instead of everything under `root`.
    inside: {path: timestamp} already read from inside files (read_inside_dates).
    Returns a summary dict; 'exif_ok' is False if EXIF was wanted but not written."""
    if exif_wanted is None:
        exif_wanted = use_exif
    tree_given = tree
    if tree is None:
        print("Scanning folders...")
        tree = scan(root)
    print("Reading JSON files...")
    meta_cache = load_all_meta(tree)
    gindex = build_global_index(meta_cache)
    media_names = {f.lower() for _d, media, _j, _o in tree for f in media}

    counts, unmatched, exif_jobs, used_json = {}, [], [], {}
    skipped_unchanged = 0
    total = fixed = json_total = exif_files = exif_cost = 0
    orphans, json_dated = set(), set()

    for folder, media, jsons, _other in tree:
        idx = FolderIndex.for_folder(folder, jsons, meta_cache)
        claimed = set()
        for f in media:
            total += 1
            path = os.path.join(folder, f)
            jname = idx.find(f)
            meta = meta_cache.get(os.path.join(folder, jname)) if jname else None
            source = "json"
            if meta:
                claimed.add(jname)
            else:
                meta, source = global_meta(f, gindex), "json-other-folder"
                if not meta:
                    meta, source = read_exif_date(path), "exif-in-file"
                if not meta and inside and path in inside:
                    meta = _meta(inside[path])
                if not meta and filename_dates:
                    meta, source = (date_from_filename(f) or date_from_filename_extra(f)), "filename"
                if not meta and folder_year:
                    meta, source = date_from_folder_year(folder), "folder-year"
            if meta and source.startswith("json") and filename_dates:
                better = name_beats_json(f, meta)
                if better:
                    if source == "json":
                        used_json.setdefault(os.path.join(folder, jname), []).append(show(path))
                    meta, source = better, "filename-over-json"
            if not meta:
                unmatched.append(show(path))
                continue
            fixed += 1
            counts[source] = counts.get(source, 0) + 1
            if "json" in source:
                json_dated.add(path)
            if source == "json":
                used_json.setdefault(os.path.join(folder, jname), []).append(show(path))
            if source != "exif-in-file" or meta.get("utc_stamped"):
                exif_files += 1                         # for the time estimate
                exif_cost += job_cost(path) if dry_run else 0
            if dry_run:
                if verbose:
                    when = datetime.fromtimestamp(meta["ts"]).strftime("%Y-%m-%d %H:%M:%S")
                    print(f"[dry:{source}] {show(path)}  ->  {when}")
                continue
            unchanged = False
            if skip_unchanged:
                try:
                    unchanged = abs(os.path.getmtime(path) - meta["ts"]) <= 2
                except OSError:
                    pass
                if unchanged and source != "exif-in-file":    # date right, but inside
                    em = read_exif_date(path)                 # still stamped as UTC?
                    if em and em.get("utc_stamped"):
                        unchanged = False
            try:
                apply_fs_time(path, meta["ts"])
            except OSError as e:
                print(f"! Could not set date on {show(path)}: {e}")
                continue
            if use_exif and (source != "exif-in-file" or meta.get("utc_stamped")):
                if unchanged and not meta.get("utc_stamped"):
                    skipped_unchanged += 1
                else:
                    exif_jobs.append((path, meta))

        meta_json = [j for j in jsons if j.lower() != "metadata.json"]
        json_total += len(meta_json)
        for j in meta_json:                  # sidecar of a photo that isn't here at all?
            m = meta_cache.get(os.path.join(folder, j))
            if j not in claimed and m and (m["title"] or "").lower() not in media_names:
                orphans.add(os.path.join(folder, j))

    json_orphans = len(orphans)
    exif_ok = not (exif_wanted and not use_exif)   # requested but ExifTool unusable
    failed = set()
    if skipped_unchanged:
        print(f"Skipped EXIF for {skipped_unchanged} files whose date was already right.")
    if exif_jobs:
        print(f"Writing EXIF for {len(exif_jobs)} files...")
        updated, failed = run_exiftool(exif_jobs, workers)
        if updated < 0.9 * len(exif_jobs):
            exif_ok = False
        for path, meta in exif_jobs:          # -P keeps mtime, re-apply to be safe
            try:
                apply_fs_time(path, meta["ts"])
            except OSError:
                pass

    failed_json = {j for j, paths in used_json.items() if failed.intersection(paths)}
    if delete_json and not dry_run:
        if not exif_ok:
            print("\n! JSON files NOT deleted: ExifTool did not write the dates into your "
                  "files, and the sidecars are the only copy of that data. Fix ExifTool and "
                  "run again.")
        else:
            removed = 0
            if failed_json:
                print(f"\nKept {len(failed_json)} JSON sidecars whose files ExifTool could not write.")
            for j in used_json.keys() - failed_json:
                try:
                    os.remove(j)
                    removed += 1
                except OSError:
                    pass
            print(f"\nDeleted {removed} JSON sidecars.")

    if unmatched and write_unmatched:
        with open(os.path.join(show(root), "unmatched.txt"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(unmatched))

    print(f"\nMedia files found      : {total}")
    print(f"Dates restored         : {fixed}{' (dry run)' if dry_run else ''}")
    for k in ("json", "json-other-folder", "filename-over-json", "exif-in-file", "filename",
              "folder-year"):
        if counts.get(k):
            print(f"   from {k:<18}: {counts[k]}")
    print(f"Still no date source   : {len(unmatched)}"
          + ("  (listed in unmatched.txt)" if unmatched and write_unmatched else ""))
    print(f"JSON files             : {json_total}")
    print(f"   photo not found     : {json_orphans}")
    if json_orphans > 0.05 * json_total or (
            unmatched and json_total < total * 0.8 and (json_total or tree_given is None)):
        print("\n! This export looks INCOMPLETE: "
              f"{json_orphans} JSON files describe photos that are not in this folder, and "
              f"there are {json_total} JSON files for {total} media files.\n"
              "  If it was split into several archives (-001, -002, ...), extract ALL of "
              "them into the same Takeout folder and run again before deleting anything.")
    return {"total": total, "fixed": fixed, "unmatched": unmatched, "counts": counts,
            "exif_ok": exif_ok, "json_orphans": json_orphans, "orphans": orphans,
            "failed": failed, "failed_json": failed_json, "exif_files": exif_files,
            "exif_cost": exif_cost, "json_dated": json_dated, "meta": meta_cache}


def add_common_args(ap):
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ap.add_argument("root", help="Takeout folder (e.g. the 'Google Photos' folder)")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    ap.add_argument("--exif", action="store_true", help="also write EXIF/GPS using exiftool (if installed)")
    ap.add_argument("--exiftool", default=None, metavar="PATH",
                    help="full path to exiftool.exe if it is not on PATH (implies --exif)")
    ap.add_argument("--jobs", type=int, default=None,
                    help="parallel exiftool processes (default: up to 4)")
    ap.add_argument("--no-filename-dates", action="store_true",
                    help="don't fall back to dates found in filenames when no JSON matches")
    ap.add_argument("--folder-year", action="store_true",
                    help="LAST RESORT: files in 'Photos from YYYY' with no other date get YYYY-01-01")
    ap.add_argument("--skip-unchanged", action="store_true",
                    help="re-runs: don't rewrite EXIF of files whose modified date already "
                         "equals the restored date (only if an earlier --exif run wrote them)")


def main():
    ap = argparse.ArgumentParser(description="Restore dates on Google Takeout media.")
    add_common_args(ap)
    ap.add_argument("--quiet", action="store_true", help="dry run: don't list every file")
    ap.add_argument("--exif-from-mtime", action="store_true",
                    help="RECOVERY: JSON already deleted. Write EXIF using each file's current "
                         "modified date (set by an earlier run). Needs exiftool.")
    ap.add_argument("--delete-json", action="store_true", help="delete matched JSON sidecars when done")
    args = ap.parse_args()

    root = long_path_root(args.root)
    exif_wanted = args.exif or bool(args.exiftool) or args.exif_from_mtime
    use_exif = setup_exiftool(args.exiftool, exif_wanted)

    if args.exif_from_mtime:
        if not use_exif:
            sys.exit("ExifTool is required for --exif-from-mtime (see messages above).")
        exif_from_mtime(root, args.dry_run, args.jobs)
        return

    run(root, dry_run=args.dry_run, use_exif=use_exif and not args.dry_run,
        filename_dates=not args.no_filename_dates, folder_year=args.folder_year,
        delete_json=args.delete_json, workers=args.jobs, verbose=not args.quiet,
        exif_wanted=exif_wanted, skip_unchanged=args.skip_unchanged)


if __name__ == "__main__":
    main()
