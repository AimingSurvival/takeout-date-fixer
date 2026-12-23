#!/usr/bin/env python3
"""
takeout.py - fix a Google Photos Takeout with one command.

    python takeout.py "wherever your Takeout is"

Give it any folder (or a single .zip / .tgz / .tar), named anything. It
  1. unpacks the Takeout archives if you haven't (all parts together),
  2. finds the Google Photos folders by what is in them, not by their names,
  3. shows what it will do and roughly how long it takes, and asks first,
  4. restores the dates (and GPS inside the files, if ExifTool is installed),
  5. saves the used JSON files to a zip and removes them from the folders.

With --keep-original it leaves your folder exactly as it is and puts a corrected
duplicate next to it (needs the space for a second copy).

Prefer a window with buttons? Run takeout_gui.py instead.

It never deletes a photo or video unless you add --dedupe, never touches other
files (documents, a Drive export, ...) and never changes your archives.

Pure Python 3.9+ standard library. Needs fix_takeout_dates.py and
prepare_for_upload.py next to it.
"""
import argparse
import json
import os
import re
import shutil
import sys
import tarfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fix_takeout_dates as ftd  # noqa: E402
import prepare_for_upload as prep  # noqa: E402

ARCHIVE_EXT = (".zip", ".tgz", ".tar.gz", ".tar")
OUT_NAME, TMP_NAME = "Takeout-extracted", "Takeout-extracting (incomplete)"
ALBUM_KEYS = {"title", "description", "access", "date", "location", "geoData", "enrichments",
              "sharedAlbumComments"}


# ------------------------------------------------------------------ input
def clean_path(words):
    """Forgive missing quotes, extra quotes and Windows' trailing \\" problem."""
    return os.path.expanduser(" ".join(words).strip().strip("\"'").strip())


def ask(question):
    try:
        return input(question).strip()
    except EOFError:
        return ""


# --------------------------------------------------------------- archives
def is_our_backup(path):
    name = os.path.basename(path).lower()
    return name.startswith("takeout_json_backup") and name.endswith(".zip")


def is_takeout_archive(path):
    """Judged by content: Google puts everything under 'Takeout/'."""
    if not path.lower().endswith(ARCHIVE_EXT) or is_our_backup(path):
        return False
    try:
        if path.lower().endswith(".zip"):
            with zipfile.ZipFile(path) as z:
                return any(n.startswith("Takeout/") for n in z.namelist()[:50])
        with tarfile.open(path, "r|*") as t:
            m = t.next()
            return bool(m) and m.name.startswith("Takeout")
    except (OSError, EOFError, zipfile.BadZipFile, tarfile.TarError):
        print(f"! Skipping an archive that can't be read: {ftd.show(path)}")
        return False


def find_archives(folder):
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    return [p for p in (os.path.join(folder, n) for n in names)
            if os.path.isfile(p) and is_takeout_archive(p)]


SIDECAR = re.compile(r"\.(jpe?g|png|gif|webp|heic|heif|mp4|mov|m4v|3gp|avi|mkv|dng|mv|mp)"
                     r"(\.s[a-z-]*)?(\(\d+\))?\.json$", re.I)


def drop_drive_only(archives):
    """[] if none of the archives has a Google Photos JSON (e.g. a Google Drive export)."""
    print("Looking inside the archives...")
    for a in sorted(archives, key=os.path.getsize):
        try:
            if a.lower().endswith(".zip"):
                with zipfile.ZipFile(a) as z:
                    if any(SIDECAR.search(n) for n in z.namelist()):
                        return archives
            else:
                with tarfile.open(a, "r|*") as t:
                    if any(SIDECAR.search(m.name) for m in t):
                        return archives
        except (OSError, EOFError, zipfile.BadZipFile, tarfile.TarError):
            return archives                 # damaged: unpacking explains it
    print("These archives hold no Google Photos (maybe a Google Drive export), so they are left alone:")
    for a in archives:
        print(f"   {os.path.basename(a)}")
    return []


def sibling_parts(path):
    """All parts of the same export: takeout-...-001.zip -> -001, -002, ..."""
    folder, name = os.path.split(path)
    m = re.match(r"(.*?)\d{3}(\.zip|\.tgz|\.tar\.gz|\.tar)$", name, re.I)
    if not m:
        return [path]
    pat = re.compile(re.escape(m.group(1)) + r"\d{3}" + re.escape(m.group(2)) + "$", re.I)
    return [os.path.join(folder, n) for n in sorted(os.listdir(folder))
            if n == name or (pat.match(n) and is_takeout_archive(os.path.join(folder, n)))]


def safe_dest(base, name):
    """Where an archive entry goes; always inside `base`."""
    parts = []
    for part in name.replace("\\", "/").split("/"):
        if os.name == "nt":
            part = "".join("_" if c in '<>:"|?*' or ord(c) < 32 else c for c in part).rstrip(" .")
        if part not in ("", ".", ".."):
            parts.append(part)
    return os.path.join(base, *parts) if parts else None


def unpacked_size(path):
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            return sum(i.file_size for i in z.infolist())
    size = os.path.getsize(path)
    return size if path.lower().endswith(".tar") else int(size * 1.2)


def entries(path):
    """Yield (name, open file, function giving the archive bytes read so far)."""
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            read = 0
            for i in z.infolist():
                if not i.is_dir():
                    with z.open(i) as src:
                        yield i.filename, src, lambda r=read, s=src, i=i: (
                            r + s.tell() * i.compress_size / max(1, i.file_size))
                    read += i.compress_size
    else:
        with open(path, "rb") as raw, tarfile.open(fileobj=raw, mode="r|*") as t:
            for m in t:
                if m.isfile():
                    yield m.name, t.extractfile(m), raw.tell


def extract_all(archives, tmp):
    progress = ftd.Progress("Unpacking", sum(os.path.getsize(a) for a in archives))
    before, written = 0, {}
    for a in archives:
        for name, src, position in entries(a):
            dest = safe_dest(tmp, name)
            if not dest:
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            part = dest + ".part"
            with open(part, "wb") as out:
                while True:
                    block = src.read(1 << 20)
                    if not block:
                        break
                    out.write(block)
                    progress.update(before + position())
            size = os.path.getsize(part)
            stem, ext = os.path.splitext(dest)
            n = 1
            while written.get(dest.lower(), size) != size:      # same name, other file
                dest, n = f"{stem}({n}){ext}", n + 1
            os.replace(part, dest)
            written[dest.lower()] = size
        before += os.path.getsize(a)
    progress.finish()
    return len(written)


def unpack(archives, where, args):
    """Extract every part into one folder. Returns that folder (or None)."""
    out, tmp = os.path.join(where, OUT_NAME), os.path.join(where, TMP_NAME)
    if os.path.exists(out):
        sys.exit(f"! {ftd.show(out)} already exists but holds no Google Photos JSON files.\n"
                 "  It may already be fixed. Rename or delete it to unpack the archives again.")
    size = sum(unpacked_size(a) for a in archives)
    free = shutil.disk_usage(where).free
    print(f"\nFound {len(archives)} Takeout archive(s):")
    for a in archives:
        print(f"   {os.path.basename(a)}  ({prep.human(os.path.getsize(a))})")
    print(f"Unpacking needs about {prep.human(size)}; {prep.human(free)} is free.")
    print(f"Time to unpack: {time_range(0, size)}.")
    if size * 1.02 > free:
        sys.exit("! Not enough free space. Free some up, or give a folder on another drive "
                 "with --extract-to.")
    if args.dry_run:
        print("(dry run - nothing unpacked. Run without --dry-run to continue.)")
        return None
    if not args.yes and ask(f"Unpack into {ftd.show(out)}? [y/N] ").lower() not in ("y", "yes"):
        sys.exit("Stopped. Nothing was changed.")
    try:
        n = extract_all(archives, tmp)
    except (OSError, EOFError, RuntimeError, zipfile.BadZipFile, tarfile.TarError) as e:
        sys.exit(f"\n! Unpacking failed: {e}\n  Is an archive damaged or still downloading? "
                 "Your archives are unchanged; run the same command to try again.")
    os.rename(tmp, out)
    print(f"Unpacked {n} files. Your archives are unchanged.\n")
    return out


# -------------------------------------------------------------- duplicate
def free_name(path):
    out, n = path, 2
    while os.path.exists(out):
        out, n = f"{path} ({n})", n + 1
    return out


def duplicate_plan(root):
    """(temporary name while working, final name) for the corrected duplicate."""
    plain = root.rstrip("\\/")
    if os.path.dirname(plain) in ("", plain) or os.path.basename(plain) in ("", "?") or plain.endswith(":"):
        sys.exit("! Choose the Takeout folder itself, not a whole drive, to make a duplicate.")
    base = plain.rstrip(" .") + " - fixed dates"
    return base + " (incomplete)", free_name(base)


def copy_photos(photos, root, dest):
    """Copy the photo folders (photos, videos, JSON) from root to dest."""
    if os.path.isdir(dest):                 # left by a run that was stopped
        shutil.rmtree(dest)
    files = [os.path.join(d, f) for d, media, jsons, _o in photos for f in media + jsons]
    progress = ftd.Progress("Copying", sum(map(prep.size_of, files)))
    copied = 0
    for p in files:
        to = os.path.join(dest, *rel(p, root).split("/"))
        os.makedirs(os.path.dirname(to), exist_ok=True)
        with open(p, "rb") as src, open(to, "wb") as out:
            while True:
                block = src.read(1 << 22)
                if not block:
                    break
                out.write(block)
                copied += len(block)
                progress.update(copied)
        shutil.copystat(p, to)
        os.chmod(to, 0o666)                 # a read-only photo could not be corrected
    progress.finish()


def recover_interrupted(photos):
    """ExifTool writes name_exiftool_tmp, then swaps it in. If it was stopped half
    way the leftover would block the next run."""
    for folder, media, _jsons, other in photos:
        for f in other:
            if f.endswith("_exiftool_tmp"):
                name = f[:-len("_exiftool_tmp")]
                tmp, real = os.path.join(folder, f), os.path.join(folder, name)
                if os.path.exists(real):
                    os.remove(tmp)
                elif ftd.ext_of(name) in ftd.MEDIA_EXT:
                    os.rename(tmp, real)    # stopped in the middle of the swap
                    media.append(name)


# ----------------------------------------------------------------- photos
def time_range(files, size):
    """Rough range: fast SSD .. slow external disk."""
    low, high = files / 100 + size / 400e6, files / 12 + size / 50e6
    if high < 60:
        return "less than a minute"
    return f"roughly {ftd.human_time(low)} (fast SSD) to {ftd.human_time(high)} (slow disk)"


def find_photos(root):
    """scan() entries of the Google Photos folders below root."""
    tree = [e for e in ftd.scan(root) if TMP_NAME not in e[0]]
    meta = ftd.load_all_meta(tree)
    return ftd.photo_folders(tree, meta), tree


def is_album_json(path):
    """Album info ('metadata.json', 'Metadaten.json', ...), judged by content."""
    try:
        if os.path.getsize(path) > 2_000_000:
            return False
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    return (isinstance(data, dict) and "title" in data and set(data) <= ALBUM_KEYS
            and bool(set(data) & {"access", "date", "enrichments"}))


FIXED_LIST = "already_fixed.txt"


def skip_finished(photos):
    """On a second run, leave out files whose JSON was already used and removed:
    the filename alone would give them a less exact date. The list is in the JSON
    backup, in whichever folder the earlier run was started on."""
    done, seen = set(), set()
    for folder, _media, _jsons, _other in photos:
        while folder not in seen:
            seen.add(folder)
            try:
                names = os.listdir(folder)
            except OSError:
                names = []
            for n in names:
                if is_our_backup(n):
                    try:
                        with zipfile.ZipFile(os.path.join(folder, n)) as z:
                            listed = z.read(FIXED_LIST).decode("utf-8").split("\n")
                    except (OSError, KeyError, zipfile.BadZipFile):
                        continue
                    done.update(os.path.join(folder, *p.split("/")) for p in listed)
            folder = os.path.dirname(folder)
    if not done:
        return photos, 0
    out = [(d, [f for f in media if os.path.join(d, f) not in done], j, o)
           for d, media, j, o in photos]
    return out, sum(len(e[1]) for e in photos) - sum(len(e[1]) for e in out)


def rel(path, root):
    return path[len(root):].lstrip("\\/").replace("\\", "/")


def finished_json(photos, res):
    """JSON files that have done their job. Kept: sidecars whose photo isn't here
    (it may be in a part you add later) or whose photo could not be written."""
    failed = {os.path.basename(p.replace("\\", "/")).lower() for p in res["failed"]}
    done = []
    for folder, _media, jsons, _other in photos:
        for j in jsons:
            p = os.path.join(folder, j)
            m = res["meta"].get(p)
            if m and m["title"]:
                if (p not in res["orphans"] and p not in res["failed_json"]
                        and m["title"].lower() not in failed):
                    done.append(p)
            elif is_album_json(p):
                done.append(p)
    return done


def main():
    for stream in (sys.stdout, sys.stderr):        # odd file names must not crash us
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(
        description="Fix a Google Photos Takeout with one command.",
        epilog='Example: python takeout.py "D:\\my downloads\\google stuff"')
    ap.add_argument("path", nargs="*", help="folder or archive with your Takeout (any name)")
    ap.add_argument("--dry-run", action="store_true", help="only show what would happen and how long")
    ap.add_argument("--yes", "-y", action="store_true", help="don't ask, just do it")
    ap.add_argument("--keep-original", action="store_true",
                    help="change nothing in your folder; make a corrected duplicate next to it")
    ap.add_argument("--any-photos", action="store_true",
                    help="also accept photos without Google's JSON files (e.g. from Google Drive): use the "
                         "date inside each file, else the one in its name")
    ap.add_argument("--keep-json", action="store_true", help="leave the JSON files where they are")
    ap.add_argument("--dedupe", action="store_true", help="also delete byte-identical copies (keeps one)")
    ap.add_argument("--extract-to", metavar="FOLDER", help="unpack archives here instead of next to them")
    ap.add_argument("--exiftool", metavar="PATH", help="ExifTool, if it isn't found automatically")
    ap.add_argument("--version", action="version", version=f"%(prog)s {ftd.__version__}")
    args = ap.parse_args()

    path = clean_path(args.path) or clean_path([ask("Where is your Takeout? Paste the folder path: ")])
    if not path:
        ap.error("no folder given")
    path = ftd.long_path(path)
    if not os.path.exists(path):
        sys.exit(f"! There is nothing at: {ftd.show(path)}\n  Check the path, and put it in quotes.")

    unpacked_now = False

    # 1. where are the photos? ---------------------------------------------
    if os.path.isfile(path):
        if not is_takeout_archive(path):
            sys.exit("! That file isn't a Takeout archive (.zip, .tgz or .tar).")
        archives, where, photos, tree = sibling_parts(path), os.path.dirname(path), [], []
        root = os.path.join(ftd.long_path(args.extract_to) if args.extract_to else where, OUT_NAME)
        if os.path.isdir(root):
            photos, tree = find_photos(root)
    else:
        print(f"Looking for Google Photos in {ftd.show(path)} ...")
        where = root = path
        photos, tree = find_photos(path)
        archives = find_archives(path)
    any_photos = False
    if not photos and args.any_photos:
        photos = [(d, media, [], other) for d, media, _j, other in tree if media]
        any_photos = bool(photos)
    if not photos and archives:
        archives = drop_drive_only(archives)
    if not photos and archives:
        if args.extract_to:
            where = ftd.long_path(args.extract_to)
            if not args.dry_run:
                os.makedirs(where, exist_ok=True)
            elif not os.path.isdir(where):
                sys.exit("! The --extract-to folder doesn't exist yet.")
        root = unpack(archives, where, args)
        if root is None:
            return
        unpacked_now = True
        photos, tree = find_photos(root)
    elif photos and archives:
        print("Using the photos that are already unpacked. These archives are NOT read:")
        for a in archives:
            print(f"   {os.path.basename(a)}")
        print("  If one of them isn't unpacked yet, unpack it here too and run this again.")
    if not photos:
        media = sum(len(e[1]) for e in tree)
        if media and any(is_our_backup(f) for e in tree for f in e[3]):
            sys.exit("\nNothing left to fix. An earlier run already corrected these photos.")
        sys.exit(f"\n! No Google Photos JSON files found ({media} photos/videos seen).\n"
                 "  Either this isn't a Google Photos Takeout, or its JSON files were already removed."
                 + ("\n  To use the dates inside the photos and in their names instead, add --any-photos."
                    if media else ""))

    if any_photos:
        print("\nNo Google Photos JSON here: using the date inside each file, else the one in its name.")
    print(f"\n{'Photo' if any_photos else 'Google Photos'} folders: {len(photos)}")
    for e in photos[:8]:
        print(f"   {ftd.show(e[0])}")
    if len(photos) > 8:
        print(f"   ... and {len(photos) - 8} more")
    everything = photos
    chosen = {e[0] for e in photos}
    skipped = sum(len(e[1]) for e in tree if e[0] not in chosen)
    if skipped:
        print(f"Left alone: {skipped} photos/videos in folders that aren't part of Google Photos.")

    photos, already = skip_finished(photos)
    if already:
        print(f"Already fixed by an earlier run, skipped: {already} photos/videos.")

    # 2. preview -------------------------------------------------------------
    print("\n=== Preview (nothing is changed yet) ===")
    use_exif = ftd.setup_exiftool(args.exiftool, True)
    inside = {}
    if any_photos and use_exif:
        print("Reading the dates inside videos and other files...")
        inside = ftd.read_inside_dates([os.path.join(d, f) for d, media, _j, _o in photos for f in media
                                        if ftd.ext_of(f) not in (".jpg", ".jpeg")])
    plan = ftd.run(root, dry_run=True, verbose=False, write_unmatched=False, tree=photos, inside=inside)
    if not plan["total"]:
        sys.exit("\nNothing left to fix." if already else
                 "\n! Only JSON files here, no photos. The photos are in another part of the export.")
    # Freshly unpacked: the archives are the untouched originals already.
    duplicate = duplicate_plan(root) if args.keep_original and not unpacked_now else None
    dups = prep.find_exact_duplicates(photos, set()) if args.dedupe else []
    # With parts missing, a later part may still need these JSON files: keep them all.
    incomplete = plan["json_orphans"] > 0.05 * len(plan["meta"])
    remove_json = use_exif and not args.keep_json and not incomplete
    json_now = finished_json(photos, plan) if remove_json else []

    print("\n=== What will happen ===")
    copy_size = 0
    if duplicate:
        copy_size = sum(prep.size_of(os.path.join(d, f)) for d, m, j, _o in everything for f in m + j)
        free = shutil.disk_usage(os.path.dirname(duplicate[1])).free
        print(f"  Copy your photos first; the originals are not touched\n"
              f"  Duplicate: {ftd.show(duplicate[1])}\n"
              f"  Space: needs {prep.human(copy_size)}, {prep.human(free)} is free")
        if copy_size * 1.02 > free:
            sys.exit("! Not enough free space for a duplicate. Free some up, or run it without "
                     "keeping the originals.")
    elif unpacked_now:
        print("  Your archives stay as they are; the unpacked photos are corrected")
    else:
        print("  Correct the photos where they are (no duplicate is made)")
    print(f"  Restore the date of {plan['fixed']} of {plan['total']} photos/videos")
    if use_exif:
        print(f"  Write date/GPS inside {plan['exif_files']} files "
              f"(the other dated files already have it)")
    else:
        hint = {"nt": "winget install OliverBetz.ExifTool"}.get(
            os.name, "brew install exiftool" if sys.platform == "darwin"
            else "sudo apt install libimage-exiftool-perl")
        print("  ! Only the file dates are fixed: ExifTool is missing, and Google Photos and phones\n"
              "    read the date INSIDE the file. Recommended: stop here, install it, run this again:\n"
              f"        {hint}")
    if json_now:
        print(f"  Save {len(json_now)} used JSON files to a zip, then remove them")
    elif incomplete and not args.keep_json:
        print("  Keep all JSON files, because part of the export seems to be missing (see above)")
    if dups:
        print(f"  Delete {len(dups)} exact duplicates "
              f"({prep.human(sum(map(prep.size_of, dups)))}), keeping one of each")
    cost = plan["exif_cost"] - 3_000_000 * plan["exif_files"] if use_exif else 0
    print(f"  Time: {time_range(plan['exif_files'] if use_exif else 0, max(0, cost) + copy_size)}")
    if args.dry_run:
        print("\n(dry run - nothing was changed)")
        return
    if not args.yes and ask("\nStart? [y/N] ").lower() not in ("y", "yes"):
        sys.exit("Stopped. No photo was changed.")

    # 3. do it ----------------------------------------------------------------
    print("\n=== Working ===")
    if duplicate:
        work, final = duplicate
        try:
            copy_photos(everything, root, work)
        except OSError as e:
            sys.exit(f"\n! Copying failed: {e}\n  Your originals are unchanged.")

        def moved(folder):
            r = rel(folder, root)
            return os.path.join(work, *r.split("/")) if r else work
        photos = [(moved(d), m, j, []) for d, m, j, _o in photos]
        inside = {moved(p): ts for p, ts in inside.items()}
        chosen, root = {e[0] for e in photos}, work
    else:
        recover_interrupted(photos)
    res = ftd.run(root, use_exif=use_exif, verbose=False, write_unmatched=False, tree=photos, inside=inside)
    if not res["exif_ok"]:
        sys.exit("\n! ExifTool could not write most of the files, so the JSON files were kept and\n"
                 "  nothing was deleted. See the errors above.")
    if dups:
        dups = prep.find_exact_duplicates(photos, set())        # again: files were rewritten
        gone = []
        for p in dups:
            prep.remove(p, False, gone)
        print(f"Deleted {len(gone)} exact duplicates.")
    prep.rename_motion([e for e in ftd.scan(root) if e[0] in chosen], False, [])
    if remove_json:
        done = finished_json(photos, res)
        if done:
            try:
                fixed = "\n".join(sorted(
                    rel(re.sub(r"\.(mv|mp)$", ".mp4", p, flags=re.I), root) for p in res["json_dated"]))
                zip_path = prep.backup_json(root, done, where=root, extra={FIXED_LIST: fixed})
                print(f"JSON backup: {ftd.show(zip_path)}")
            except (OSError, zipfile.BadZipFile) as e:
                sys.exit(f"! Could not back up the JSON files ({e}) - they were not removed.")
            for p in done:
                prep.remove(p, False, [])

    if duplicate:
        try:
            os.rename(work, final)
            root = final
        except OSError:                     # e.g. open in Explorer: the work is done anyway
            pass
        res["unmatched"] = [p.replace(ftd.show(work), ftd.show(root)) for p in res["unmatched"]]
        print("Your original photos are unchanged.")
    print(f"\n=== Done: {res['fixed']} of {res['total']} photos/videos have their date back ===")
    if res["unmatched"]:
        print(f"{len(res['unmatched'])} have no date anywhere:")
        for p in res["unmatched"][:20]:
            print(f"   {p}")
    if res["json_orphans"]:
        print(f"{res['json_orphans']} JSON files were kept: their photos are not here. If your Takeout "
              "had more parts,\n  unpack them into the same place and run this again.")
    print(f"Your photos: {ftd.show(root)}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nStopped by you. Run the same command again to continue.")
