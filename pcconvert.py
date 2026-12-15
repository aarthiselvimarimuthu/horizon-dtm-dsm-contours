#!/usr/bin/env python3
"""Point cloud format converter.

Examples
  python pcconvert.py scan.e57 scan.laz
  python pcconvert.py scan.las scan_v12.las --las-version 1.2
  python pcconvert.py scan.laz scan.las --las-version 1.4 --point-format 7
  python pcconvert.py scan.ptx scan.ply --ascii
  python pcconvert.py data.txt out.pcd --columns x,y,z,_,r,g,b
  python pcconvert.py --batch in_folder out_folder --to laz --recursive
  python pcconvert.py --info scan.e57
  python pcconvert.py --formats
"""
from __future__ import annotations

import argparse
import sys
import time
import traceback
import warnings
from pathlib import Path

import pcio

FORMAT_TABLE = [
    # ext, name, read, write, library
    (".las", "LAS 1.0-1.4 (ASPRS)", "yes", "yes", "laspy"),
    (".laz", "LAZ 1.0-1.4 (compressed LAS, incl. COPC)", "yes", "yes", "laspy + lazrs"),
    (".e57", "ASTM E57", "yes", "yes", "pye57"),
    (".ply", "PLY ascii / binary", "yes", "yes", "built-in (numpy)"),
    (".pcd", "PCD ascii / binary / binary_compressed", "yes", "yes", "built-in (numpy)"),
    (".pts", "Leica PTS", "yes", "yes", "built-in"),
    (".ptx", "Leica PTX (multi-scan, transforms applied)", "yes", "yes", "built-in"),
    (".xyz/.asc/.txt", "ASCII columns", "yes", "yes", "built-in (pandas optional)"),
    (".csv", "CSV with header", "yes", "yes", "built-in (pandas optional)"),
    (".bin", "KITTI/Velodyne float32 x,y,z,i", "yes", "yes", "built-in"),
    (".npy/.npz", "NumPy arrays", "yes", "yes", "built-in"),
]


def print_formats() -> None:
    print(f"{'EXT':<16}{'FORMAT':<46}{'READ':<6}{'WRITE':<7}LIBRARY")
    for row in FORMAT_TABLE:
        print(f"{row[0]:<16}{row[1]:<46}{row[2]:<6}{row[3]:<7}{row[4]}")
    print("\nClosed vendor formats (need the vendor's software to export to E57/LAS/PTX first):")
    for ext, (name, how) in pcio.PROPRIETARY.items():
        print(f"  {ext:<8} {name}")
    print("\nRun with a proprietary input to see the exact export route.")


def build_opts(a) -> dict:
    opts = {}
    if a.las_version: opts["las_version"] = a.las_version
    if a.point_format is not None: opts["point_format"] = a.point_format
    if a.scale: opts["scale"] = a.scale
    if a.columns: opts["columns"] = a.columns
    if a.delimiter: opts["delimiter"] = {"tab": "\t", "space": " "}.get(a.delimiter, a.delimiter)
    if a.ascii: opts["ascii"] = True
    if a.header: opts["header"] = True
    if a.bin_fields: opts["bin_fields"] = a.bin_fields
    if a.precision is not None: opts["precision"] = a.precision
    return opts


def convert_one(src: Path, dst: Path, opts: dict, every: int) -> None:
    t0 = time.time()
    pc = pcio.convert(src, dst, every=every, **opts)
    n = f"{len(pc):,} points" if pc is not None else "all LAS dimensions kept"
    print(f"OK  {src}  ->  {dst}   ({n}, {time.time() - t0:.1f}s)")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Convert point cloud files between formats.",
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog=__doc__)
    p.add_argument("input", nargs="?", help="input file (or folder with --batch)")
    p.add_argument("output", nargs="?", help="output file (or folder with --batch)")
    p.add_argument("--formats", action="store_true", help="list supported formats")
    p.add_argument("--info", action="store_true", help="print a summary of the input file")
    p.add_argument("--batch", action="store_true", help="convert every supported file in a folder")
    p.add_argument("--to", help="output extension for --batch, e.g. laz, e57, ply")
    p.add_argument("--recursive", action="store_true", help="--batch: include sub-folders")
    p.add_argument("--las-version", help="LAS/LAZ output version: 1.0 1.1 1.2 1.3 1.4 (default 1.4)")
    p.add_argument("--point-format", type=int, help="LAS point format id 0-10")
    p.add_argument("--scale", type=float, help="LAS coordinate scale (default 0.001 = 1 mm)")
    p.add_argument("--columns", help="ASCII column layout, e.g. x,y,z,i,r,g,b  (_ = skip)")
    p.add_argument("--delimiter", help="ASCII delimiter: , ; tab space")
    p.add_argument("--header", action="store_true", help="write a header row in XYZ/TXT/ASC")
    p.add_argument("--precision", type=int, help="decimals for ASCII coordinates (default 6)")
    p.add_argument("--ascii", action="store_true", help="write PLY/PCD as ASCII instead of binary")
    p.add_argument("--bin-fields", type=int, help="float32 values per point in .bin (default 4)")
    p.add_argument("--every", type=int, default=1, help="keep every Nth point (quick subsample)")
    p.add_argument("--debug", action="store_true", help="show full tracebacks")
    if argv is None:
        argv = sys.argv[1:]
    if not argv:  # no arguments -> ask the user step by step
        from pcio.interactive import run
        try:
            return run()
        except (KeyboardInterrupt, EOFError):
            print("\nBye."); return 0
    a = p.parse_args(argv)

    if a.formats:
        print_formats(); return 0
    if not a.input:
        p.print_help(); return 1

    warnings.simplefilter("always")
    warnings.showwarning = lambda msg, *x, **k: print(f"WARNING: {msg}", file=sys.stderr)
    opts = build_opts(a)

    try:
        if a.info:
            pc = pcio.read(a.input, **opts)
            print(a.input); print(pc.summary()); return 0

        if a.batch:
            if not (a.output and a.to):
                p.error("--batch needs INPUT_FOLDER OUTPUT_FOLDER --to EXT")
            src_dir, out_dir = Path(a.input), Path(a.output)
            ext = "." + a.to.lower().lstrip(".")
            files = sorted(src_dir.rglob("*") if a.recursive else src_dir.glob("*"))
            todo = [f for f in files if f.is_file() and
                    (pcio._ext(f) in pcio.READERS or pcio._ext(f) in pcio.PROPRIETARY)]
            if not todo:
                print("No point cloud files found."); return 1
            failed, used = 0, set()
            for f in todo:
                rel = f.relative_to(src_dir)
                stem = rel.name[: -len(pcio._ext(f))]
                dst = out_dir / rel.parent / (stem + ext)
                if dst in used:  # a.ply and a.pcd -> a_ply.xyz, a_pcd.xyz
                    dst = out_dir / rel.parent / f"{stem}_{pcio._ext(f).lstrip('.')}{ext}"
                used.add(dst)
                try:
                    convert_one(f, dst, opts, a.every)
                except Exception as e:
                    failed += 1
                    print(f"ERR {f}: {e}", file=sys.stderr)
                    if a.debug: traceback.print_exc()
            print(f"\nDone: {len(todo) - failed} converted, {failed} failed.")
            return 1 if failed else 0

        if not a.output:
            p.error("give INPUT and OUTPUT files")
        convert_one(Path(a.input), Path(a.output), opts, a.every)
        return 0
    except pcio.ProprietaryFormatError as e:
        print(f"ERROR: {e}", file=sys.stderr); return 2
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        if a.debug: traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
