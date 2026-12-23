#!/usr/bin/env python3
"""
prepare_for_upload.py - turn a Google Takeout "Google Photos" folder into a
clean folder of media files ready to re-upload to Google Photos.

Pure Python 3.9+ standard library. Needs fix_takeout_dates.py next to it.

Steps
  1. Restore dates (same as fix_takeout_dates.py; --exif also writes EXIF/GPS).
  2. OPTIONAL --drop-edited : delete "-edited" copies when the original exists.
  3. OPTIONAL --dedupe      : delete byte-identical copies (Takeout puts the same
                              photo in "Photos from YYYY" AND in album folders).
  4. Delete every JSON sidecar, metadata.json, leftover *_exiftool_tmp files,
     unmatched.txt, .html/.txt, Thumbs.db, desktop.ini, .DS_Store ... i.e.
     everything that is not a photo or video. The JSON files are first saved
     to a zip next to the folder (--no-json-backup to skip).
  5. Rename Pixel motion clips (.MV / .MP, really MP4) to .mp4 so Google Photos
     accepts them (--keep-ext to skip).
  6. Remove empty folders.

A report (upload_prep_report.txt) is written next to the folder, not inside it.

Usage
  python prepare_for_upload.py "D:\\Takeout\\Google Photos" --dry-run
  python prepare_for_upload.py "D:\\Takeout\\Google Photos" --exif --dedupe
  python prepare_for_upload.py "D:\\Takeout\\Google Photos" --skip-dates --yes

Only point it at the "Google Photos" folder: anything else in the tree (documents,
game saves, ...) is a non-media file and would be deleted.

Deletions are permanent. Run --dry-run first, and keep the original zips
until the upload is done.
"""
import argparse
import hashlib
import os
import sys
import zipfile
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fix_takeout_dates as ftd  # noqa: E402

PROTECTED = {"fix_takeout_dates.py", "prepare_for_upload.py"}
MOTION_EXT = {".mv", ".mp"}


def human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024


def size_of(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def is_mp4(path):
    try:
        with open(path, "rb") as f:
            return f.read(12)[4:8] == b"ftyp"
    except OSError:
        return False


def sha1(path, block=1 << 20):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(block), b""):
            h.update(chunk)
    return h.hexdigest()


def remove(path, dry_run, log):
    log.append(ftd.show(path))
    if dry_run:
        return True
    try:
        os.remove(path)
        return True
    except OSError as e:
        print(f"! Could not delete {ftd.show(path)}: {e}")
        log.pop()
        return False


def backup_json(root, paths, where=None, extra=None):
    """Zip the JSON files next to `root`, or in `where` (never overwrites).
    extra: {name: text} added to the zip. Returns the zip path."""
    extra = extra or {}
    where = where or os.path.dirname(ftd.show(root).rstrip("\\/")) or root
    base = os.path.join(where, "takeout_json_backup")
    out, n = base + ".zip", 1
    while os.path.exists(out):
        out, n = f"{base}({n}).zip", n + 1
    with zipfile.ZipFile(out, "x", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
        for p in paths:
            z.write(p, p[len(root):].lstrip("\\/").replace("\\", "/"))
        for name, text in extra.items():
            z.writestr(name, text)
    with zipfile.ZipFile(out) as z:
        if z.testzip() or len(z.namelist()) != len(paths) + len(extra):
            raise OSError("backup zip failed its check")
    return out


# ------------------------------------------------------------------ steps
def find_edited_duplicates(tree):
    """'-edited' copies whose original is in the same folder."""
    out = []
    for folder, media, _j, _o in tree:
        names = {m.lower() for m in media}
        for m in media:
            cands = ftd.candidates_for(m)
            if len(cands) > 1 and any(c.lower() in names for c in cands[1:]):
                out.append(os.path.join(folder, m))
    return out


def find_exact_duplicates(tree, skip):
    """Byte-identical media files; keeps the first by path, returns the rest."""
    by_size = defaultdict(list)
    for folder, media, _j, _o in tree:
        for m in media:
            p = os.path.join(folder, m)
            if p not in skip:
                by_size[size_of(p)].append(p)
    dups = []
    groups = [g for s, g in by_size.items() if s > 0 and len(g) > 1]
    for n, group in enumerate(groups, 1):
        print(f"  hashing {n}/{len(groups)} same-size groups", end="\r", flush=True)
        by_hash = defaultdict(list)
        for p in group:
            try:
                by_hash[sha1(p)].append(p)
            except OSError:
                pass
        for same in by_hash.values():
            same.sort(key=lambda p: (len(p), p.lower()))
            dups += same[1:]
    if groups:
        print()
    return dups


def rename_motion(tree, dry_run, log):
    count = 0
    for folder, media, _j, _o in tree:
        for m in media:
            stem, ext = os.path.splitext(m)
            if ext.lower() not in MOTION_EXT:
                continue
            src = os.path.join(folder, m)
            if not is_mp4(src):
                continue
            dst = os.path.join(folder, stem + ".mp4")
            n = 1
            while os.path.exists(dst):
                dst = os.path.join(folder, f"{stem}({n}).mp4")
                n += 1
            log.append(f"{ftd.show(src)}  ->  {os.path.basename(dst)}")
            if not dry_run:
                try:
                    os.rename(src, dst)          # keeps the restored dates
                except OSError as e:
                    print(f"! Could not rename {ftd.show(src)}: {e}")
                    log.pop()
                    continue
            count += 1
    return count


def remove_empty_dirs(root, dry_run, gone=()):
    """Bottom-up. In a dry run, treat files in `gone` as already deleted."""
    gone = set(gone)
    removed = []
    empty = set()
    for folder, dirs, files in os.walk(root, topdown=False):
        if folder == root:
            continue
        left = [f for f in files if os.path.join(folder, f) not in gone]
        if left or any(os.path.join(folder, d) not in empty for d in dirs):
            continue
        empty.add(folder)
        removed.append(ftd.show(folder))
        if not dry_run:
            try:
                os.rmdir(folder)
            except OSError:
                removed.pop()
    return removed


# ------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(
        description="Fix dates, then strip a Takeout folder down to uploadable media only.")
    ftd.add_common_args(ap)
    ap.add_argument("--skip-dates", action="store_true",
                    help="don't restore dates (already ran fix_takeout_dates.py)")
    ap.add_argument("--drop-edited", action="store_true",
                    help="delete '-edited' copies when the original is in the same folder")
    ap.add_argument("--dedupe", action="store_true",
                    help="delete byte-identical duplicate files (keeps one)")
    ap.add_argument("--keep-ext", action="store_true",
                    help="don't rename .MV/.MP motion clips to .mp4")
    ap.add_argument("--no-json-backup", action="store_true",
                    help="don't save the JSON files to a zip before deleting them")
    ap.add_argument("--yes", "-y", action="store_true", help="don't ask for confirmation")
    args = ap.parse_args()

    root = ftd.long_path_root(args.root)
    dry = args.dry_run

    # 1. dates -----------------------------------------------------------
    unmatched = []
    if not args.skip_dates:
        print("=== Step 1: restoring dates ===")
        exif_wanted = args.exif or bool(args.exiftool)
        use_exif = ftd.setup_exiftool(args.exiftool, exif_wanted) and not dry
        res = ftd.run(root, dry_run=dry, use_exif=use_exif,
                      filename_dates=not args.no_filename_dates,
                      folder_year=args.folder_year, workers=args.jobs,
                      verbose=False, write_unmatched=False,
                      exif_wanted=exif_wanted and not dry,
                      skip_unchanged=args.skip_unchanged)
        unmatched = res["unmatched"]
        if not dry and res["fixed"] == 0 and res["total"] > 0:
            sys.exit("No dates could be restored - stopping before anything is deleted.")
        if not dry and not res["exif_ok"]:
            sys.exit("\n! Stopping before anything is deleted: you asked for --exif but "
                     "ExifTool did not write the dates, and the JSON files are the only copy "
                     "of that data. Fix ExifTool, or run again without --exif.")

    # 2-4. work out what to delete ----------------------------------------
    print("\n=== Step 2: finding files to remove ===")
    tree = ftd.scan(root)
    edited = find_edited_duplicates(tree) if args.drop_edited else []
    dups = find_exact_duplicates(tree, set(edited)) if args.dedupe else []
    junk = [os.path.join(folder, f)
            for folder, _m, jsons, other in tree
            for f in jsons + other if f not in PROTECTED]

    media_total = sum(len(m) for _f, m, _j, _o in tree)
    plan = [("'-edited' copies", edited), ("exact duplicates", dups),
            ("JSON / non-media files", junk)]
    for label, files in plan:
        print(f"  {label:<24}: {len(files):>6}  ({human(sum(map(size_of, files)))})")
    keep = media_total - len(edited) - len(dups)
    print(f"  media files kept        : {keep:>6}")

    if not dry and not args.yes and any(files for _l, files in plan):
        ans = input("\nPermanently delete the files above? Type 'yes' to continue: ")
        if ans.strip().lower() != "yes":
            sys.exit("Cancelled - nothing deleted.")

    jsons = [p for p in junk if p.lower().endswith(".json")]
    if jsons and not dry and not args.no_json_backup:
        try:
            print(f"JSON backup: {backup_json(root, jsons)} ({len(jsons)} files)")
        except (OSError, zipfile.BadZipFile) as e:
            sys.exit(f"! Could not back up the JSON files ({e}) - nothing deleted.")

    deleted = []
    for _label, files in plan:
        for p in files:
            remove(p, dry, deleted)

    # 5. rename motion clips ---------------------------------------------
    renamed = []
    if not args.keep_ext:
        rename_motion(ftd.scan(root) if not dry else tree, dry, renamed)

    # 6. empty folders ---------------------------------------------------
    gone = set(edited) | set(dups) | set(junk) if dry else ()
    empty = remove_empty_dirs(root, dry, gone)

    # report ---------------------------------------------------------------
    report = os.path.join(os.path.dirname(ftd.show(root).rstrip("\\/")), "upload_prep_report.txt")
    try:
        with open(report, "w", encoding="utf-8") as fh:
            fh.write(f"{'DRY RUN - ' if dry else ''}Report for {ftd.show(root)}\n\n")
            for title, lines in (("Media with NO date found (kept, will show upload date)", unmatched),
                                 ("Deleted", deleted), ("Renamed", renamed),
                                 ("Removed empty folders", empty)):
                fh.write(f"== {title}: {len(lines)}\n" + "\n".join(lines) + "\n\n")
    except OSError as e:
        report = f"(could not write report: {e})"

    verb = "Would delete" if dry else "Deleted"
    print(f"\n{verb} {len(deleted)} files, "
          f"{'would rename' if dry else 'renamed'} {len(renamed)} motion clips, "
          f"{'would remove' if dry else 'removed'} {len(empty)} empty folders.")
    if unmatched:
        print(f"{len(unmatched)} media files still have no date (listed in the report).")
    print(f"Report: {report}")
    if dry:
        print("(dry run - nothing was changed)")
    else:
        print(f"\nDone. Upload the contents of:\n  {ftd.show(root)}")


if __name__ == "__main__":
    main()
