#!/usr/bin/env python3
"""Point Cloud Converter - Flask web app.

    pip install -r requirements.txt
    python app.py            -> opens http://127.0.0.1:5000

Tools: convert formats, compress, DEM / DSM / DTM rasters, contour lines (metres or feet).

Environment variables (optional):
    PCC_HOST=0.0.0.0         listen on the network (default 127.0.0.1 = this PC only)
    PCC_PORT=5000
    PCC_MAX_UPLOAD_GB=100    largest upload accepted
    PCC_ALLOW_PATHS=1        allow "open file by path" (default: on when HOST is 127.0.0.1)
    PCC_STREAM_POINTS=30000000  LAS/LAZ with more points are streamed in chunks
    PCC_KEEP_HOURS=6         uploaded/converted files in ./work are deleted after this
    PCC_WORK_DIR=...         where uploads and outputs are stored (default ./work)
    PCC_NO_BROWSER=1         don't open the browser automatically
"""
from __future__ import annotations

import importlib.util
import math
import os
import re
import shutil
import struct
import threading
import time
import uuid
import warnings
import webbrowser
from pathlib import Path

import numpy as np
from flask import Flask, Response, abort, jsonify, render_template, request, send_from_directory

import pcio
from pcio import compress as cmp
from pcio import contours as ctr
from pcio import raster
from pcio import stream
from pcio.catalog import FORMATS
from pcio.core import PointCloud
from pcio.las import ALLOWED_PF, RGB_PF
from pcio.sample_data import make_sample_cloud

BASE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("PCC_WORK_DIR", BASE / "work"))
KEEP_HOURS = float(os.environ.get("PCC_KEEP_HOURS", 6))
HOST = os.environ.get("PCC_HOST", "127.0.0.1")
ALLOW_PATHS = os.environ.get("PCC_ALLOW_PATHS", "1" if HOST in ("127.0.0.1", "localhost") else "0") == "1"
STREAM_POINTS = int(os.environ.get("PCC_STREAM_POINTS", 30_000_000))
PREVIEW_SAMPLE = 3_000_000
MAX_IN_MEMORY = 2
BYTES_PER_POINT_RAM = 60

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = int(float(os.environ.get("PCC_MAX_UPLOAD_GB", 100)) * 1024 ** 3)

FORMAT_IDS = {f["id"] for f in FORMATS}
ASCII_INPUT = {".xyz", ".asc", ".txt", ".csv", ".pts", ".xyzrgb", ".xyzn"}
UNITS = ("m", "ft", "usft")


# ----------------------------------------------------------------------------- environment
def lib_status() -> dict:
    has = lambda m: importlib.util.find_spec(m) is not None  # noqa: E731
    return {"laspy": has("laspy"), "lazrs": has("lazrs") or has("laszip"),
            "pye57": has("pye57"), "pandas": has("pandas")}


def format_available(fmt_id: str, libs: dict) -> tuple[bool, str]:
    if fmt_id == "las" and not libs["laspy"]:
        return False, "pip install laspy"
    if fmt_id == "laz" and not (libs["laspy"] and libs["lazrs"]):
        return False, 'pip install "laspy[lazrs]"'
    if fmt_id == "e57" and not libs["pye57"]:
        return False, "pip install pye57"
    return True, ""


def free_ram() -> int | None:
    try:
        if os.name == "nt":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MS()
            m.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return int(m.ullAvailPhys)
        return int(os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"))
    except Exception:
        return None


def gb(n) -> str:
    return f"{n / 1024 ** 3:.1f} GB"


# ----------------------------------------------------------------------------- jobs
class Job:
    def __init__(self, jid: str, folder: Path, src: Path, name: str, external=False):
        self.id, self.dir, self.src, self.name = jid, folder, src, name
        self.external = external
        self.out_dir = (src.parent / "pcc_output") if external else (folder / "out")
        self.size = src.stat().st_size
        self.pc: PointCloud | None = None
        self.sample: PointCloud | None = None
        self.info: dict = {}
        self.big = False
        self.read_opts: dict = {}
        self.created = self.used = time.time()
        self.tasks: dict[str, dict] = {}
        self.lock = threading.Lock()
        if stream.is_streamable(src):
            self.info = stream.las_info(src)
            self.big = self.info["points"] > STREAM_POINTS

    @property
    def points(self) -> int:
        if self.info:
            return self.info["points"]
        return len(ensure_pc(self))


JOBS: dict[str, Job] = {}
JOBS_LOCK = threading.Lock()
TASK_LOCK = threading.Lock()   # one heavy task at a time keeps memory predictable


def get_job(jid: str) -> Job:
    job = JOBS.get(jid)
    if job is None or not job.src.exists():
        abort(404, description="This file is no longer available - please load it again.")
    job.used = time.time()
    return job


def ensure_pc(job: Job) -> PointCloud:
    """The whole cloud in RAM (refused politely if it clearly won't fit)."""
    with job.lock:
        if job.pc is None:
            n = job.info.get("points") if job.info else None
            if n:
                need, free = n * BYTES_PER_POINT_RAM, free_ram()
                if free and need > free * 0.9:
                    raise MemoryError(
                        f"This step needs the whole cloud in memory (~{gb(need)}) but only "
                        f"{gb(free)} RAM is free. Use LAS/LAZ output, Compress, DEM/DSM/DTM or "
                        f"Contours (they stream), or thin the cloud first.")
            job.pc = pcio.read(job.src, **job.read_opts)
            with JOBS_LOCK:
                loaded = sorted((j for j in JOBS.values() if j.pc is not None and j is not job),
                                key=lambda j: j.used)
                for old in loaded[: max(0, len(loaded) - (MAX_IN_MEMORY - 1))]:
                    old.pc = None
        return job.pc


def preview_cloud(job: Job) -> PointCloud:
    if job.big:
        with job.lock:
            if job.sample is None:
                job.sample = stream.sample_las(job.src, PREVIEW_SAMPLE, job.info["points"])
        return job.sample
    return ensure_pc(job)


def job_bounds(job: Job):
    if job.info:
        mn, mx = job.info["mins"], job.info["maxs"]
    else:
        pc = ensure_pc(job)
        mn, mx = pc.xyz.min(0), pc.xyz.max(0)
    return (float(mn[0]), float(mn[1]), float(mx[0]), float(mx[1])), (float(mn[2]), float(mx[2]))


def job_chunks(job: Job):
    if stream.is_streamable(job.src) and (job.big or job.pc is None):
        return stream.iter_las(job.src)
    return stream.iter_cloud(ensure_pc(job))


def cleanup_loop() -> None:
    while True:
        cutoff = time.time() - KEEP_HOURS * 3600
        with JOBS_LOCK:
            for jid in [j for j, job in JOBS.items() if job.used < cutoff]:
                shutil.rmtree(JOBS.pop(jid).dir, ignore_errors=True)
        if WORK.exists():
            for d in WORK.iterdir():
                if d.is_dir() and d.name not in JOBS and d.stat().st_mtime < cutoff:
                    shutil.rmtree(d, ignore_errors=True)
        time.sleep(600)


# ----------------------------------------------------------------------------- summary
def summarize(job: Job) -> dict:
    pc = preview_cloud(job)
    info = job.info
    if info:
        n, mn, mx = info["points"], np.array(info["mins"]), np.array(info["maxs"])
    else:
        n = len(pc)
        mn = pc.xyz.min(0) if n else np.zeros(3)
        mx = pc.xyz.max(0) if n else np.zeros(3)
    ext = pcio._ext(job.src)
    meta = {k: (str(v) if not isinstance(v, (int, float, str)) else v)
            for k, v in pc.meta.items() if k not in ("intensity_range",)}
    if info:
        meta.update(source_format="LAZ" if ext == ".laz" else "LAS",
                    las_version=info["las_version"], point_format=info["point_format"])
        if info.get("crs"):
            meta["crs"] = info["crs"]
    s = {
        "job": job.id, "name": job.name, "size": job.size, "ext": ext,
        "path": str(job.src) if job.external else None,
        "out_dir": str(job.out_dir) if job.external else None,
        "format": meta.get("source_format", ext.lstrip(".").upper()),
        "points": int(n), "big": job.big, "sampled": job.big,
        "min": mn.tolist(), "max": mx.tolist(), "extent": (mx - mn).tolist(),
        "center": ((mn + mx) / 2).tolist(),
        "attrs": {
            "rgb": bool(info["rgb"]) if info else pc.rgb is not None,
            "intensity": pc.intensity is not None,
            "normals": pc.normals is not None,
            "classification": pc.classification is not None,
        },
        "georeferenced": bool(n and np.abs(mn).max() > 1e4),
        "xy_unit": info.get("xy_unit", "m") if info else "m",
        "xy_unit_detected": bool(info.get("xy_unit")) if info else False,
        "epsg": info.get("epsg") if info else None,
        "meta": meta,
        "read_opts": job.read_opts,
    }
    if pc.intensity is not None and len(pc):
        s["intensity_range"] = [float(np.nanmin(pc.intensity)), float(np.nanmax(pc.intensity))]
    if pc.classification is not None and len(pc):
        vals, cnt = np.unique(pc.classification, return_counts=True)
        order = np.argsort(-cnt)[:16]
        scale = n / max(1, len(pc))
        s["classes"] = [[int(vals[i]), int(cnt[i] * scale)] for i in order]
        s["has_ground_class"] = bool((vals == 2).any())
    if ext in ASCII_INPUT or ext == ".bin":
        s["input_kind"] = "bin" if ext == ".bin" else "ascii"
        if ext != ".bin":
            lines = []
            with open(job.src, "r", errors="replace") as f:
                for _ in range(6):
                    line = f.readline()
                    if not line:
                        break
                    lines.append(line.rstrip("\r\n")[:160])
            s["first_lines"] = lines
    return s


def error(msg: str, code: int = 400, **extra):
    return jsonify({"error": msg, **extra}), code


# ----------------------------------------------------------------------------- pages
@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/formats")
def api_formats():
    libs = lib_status()
    out = []
    for f in FORMATS:
        ok, hint = format_available(f["id"], libs)
        out.append({**f, "available": ok, "install": hint})
    readable = sorted(pcio.READERS)
    if not libs["laspy"]:
        readable = [e for e in readable if e not in (".las", ".laz")]
    elif not libs["lazrs"]:
        readable = [e for e in readable if e != ".laz"]
    if not libs["pye57"]:
        readable = [e for e in readable if e != ".e57"]
    return jsonify({
        "formats": out, "libs": libs, "readable": readable,
        "all_readers": sorted(pcio.READERS),
        "proprietary": {k: {"name": v[0], "how": v[1]} for k, v in pcio.PROPRIETARY.items()},
        "las_allowed_pf": {k: sorted(v) for k, v in ALLOWED_PF.items()},
        "las_rgb_pf": sorted(RGB_PF),
        "max_upload": app.config["MAX_CONTENT_LENGTH"],
        "allow_paths": ALLOW_PATHS,
        "stream_points": STREAM_POINTS,
        "max_cells": raster.MAX_CELLS,
        "free_disk": shutil.disk_usage(WORK).free if WORK.exists() else None,
        "free_ram": free_ram(),
    })


# ----------------------------------------------------------------------------- loading
def _check_ext(name: str):
    ext = pcio._ext(name)
    if ext in pcio.PROPRIETARY:
        title, how = pcio.PROPRIETARY[ext]
        return error(f"{title} is a closed vendor format.", 415, how=how)
    if ext not in pcio.READERS:
        return error(f"'{ext or name}' is not a supported point cloud format.", 415)
    return None


def _register(job: Job):
    with JOBS_LOCK:
        JOBS[job.id] = job
    try:
        return jsonify(summarize(job))
    except Exception as e:
        with JOBS_LOCK:
            JOBS.pop(job.id, None)
        shutil.rmtree(job.dir, ignore_errors=True)
        return error(f"Could not read this file: {e}", 422)


@app.post("/api/upload")
def api_upload():
    raw_name = request.args.get("name", "upload")
    name = Path(raw_name.replace("\\", "/")).name or "upload"
    name = "".join(c for c in name if c.isalnum() or c in " ._-()") or "upload"
    bad = _check_ext(name)
    if bad:
        return bad
    WORK.mkdir(parents=True, exist_ok=True)
    need = request.content_length or 0
    free = shutil.disk_usage(WORK).free
    if need and need > free - 512 * 1024 ** 2:
        return error(f"Not enough disk space: the file is {gb(need)} but only {gb(free)} is free in "
                     f"{WORK}. Free some space, set PCC_WORK_DIR to a bigger drive, or use "
                     f"'Open from this PC' (no copy needed).", 507)
    jid = uuid.uuid4().hex[:12]
    folder = WORK / jid
    folder.mkdir(parents=True, exist_ok=True)
    dst = folder / name
    with open(dst, "wb") as f:
        while True:
            chunk = request.stream.read(16 * 1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
    if dst.stat().st_size == 0:
        shutil.rmtree(folder, ignore_errors=True)
        return error("The uploaded file is empty.")
    try:
        job = Job(jid, folder, dst, name)
    except Exception as e:
        shutil.rmtree(folder, ignore_errors=True)
        return error(f"Could not read this file: {e}", 422)
    return _register(job)


@app.post("/api/open")
def api_open():
    """Open a file that is already on this PC - nothing is copied (ideal for 1-100 GB files)."""
    if not ALLOW_PATHS:
        return error("Opening files by path is disabled on this server (PCC_ALLOW_PATHS=0).", 403)
    body = request.get_json(force=True, silent=True) or {}
    p = Path(str(body.get("path", "")).strip().strip('"').strip("'")).expanduser()
    if not p.is_file():
        return error(f"File not found: {p}", 404)
    bad = _check_ext(p.name)
    if bad:
        return bad
    jid = uuid.uuid4().hex[:12]
    folder = WORK / jid
    folder.mkdir(parents=True, exist_ok=True)
    try:
        job = Job(jid, folder, p.resolve(), p.name, external=True)
    except Exception as e:
        shutil.rmtree(folder, ignore_errors=True)
        return error(f"Could not read this file: {e}", 422)
    return _register(job)


@app.post("/api/jobs/<jid>/outdir")
def api_outdir(jid):
    job = get_job(jid)
    if not job.external:
        return error("Only files opened by path can save to a custom folder.")
    body = request.get_json(force=True, silent=True) or {}
    p = Path(str(body.get("path", "")).strip().strip('"')).expanduser()
    try:
        p.mkdir(parents=True, exist_ok=True)
        test = p / ".pcc_write_test"
        test.write_text("ok")
        test.unlink()
    except Exception as e:
        return error(f"Cannot write to {p}: {e}")
    job.out_dir = p
    return jsonify({"out_dir": str(p)})


@app.post("/api/sample")
def api_sample():
    jid = uuid.uuid4().hex[:12]
    folder = WORK / jid
    folder.mkdir(parents=True, exist_ok=True)
    dst = folder / "sample_scan.ply"
    pcio.write(make_sample_cloud(), dst)
    return _register(Job(jid, folder, dst, dst.name))


@app.post("/api/jobs/<jid>/reload")
def api_reload(jid):
    job = get_job(jid)
    body = request.get_json(force=True, silent=True) or {}
    opts = {}
    if body.get("columns"):
        opts["columns"] = str(body["columns"]).replace(" ", "")
    if body.get("delimiter"):
        opts["delimiter"] = {"tab": "\t", "space": None}.get(body["delimiter"], body["delimiter"])
    if body.get("bin_fields"):
        opts["bin_fields"] = int(body["bin_fields"])
    old = job.read_opts
    job.read_opts = {k: v for k, v in opts.items() if v is not None}
    job.pc = None
    try:
        return jsonify(summarize(job))
    except Exception as e:
        job.read_opts, job.pc = old, None
        return error(f"Could not read the file with these settings: {e}", 422)


@app.delete("/api/jobs/<jid>")
def api_delete(jid):
    with JOBS_LOCK:
        job = JOBS.pop(jid, None)
    if job:
        shutil.rmtree(job.dir, ignore_errors=True)   # never touches an opened-by-path source
    return jsonify({"ok": True})


# ----------------------------------------------------------------------------- preview
@app.get("/api/jobs/<jid>/preview")
def api_preview(jid):
    """Binary: 'PCV1', uint32 n, uint32 flags, f32 xyz*n, [u8 rgb*3n], [u8 i*n], [u8 cls*n]."""
    job = get_job(jid)
    try:
        pc = preview_cloud(job)
    except MemoryError as e:
        return error(str(e), 507)
    limit = min(max(int(request.args.get("max", 400_000)), 1_000), 4_000_000)
    n = len(pc)
    idx = np.sort(np.random.default_rng(42).choice(n, limit, replace=False)) if n > limit else np.arange(n)
    (minx, miny, maxx, maxy), (minz, maxz) = job_bounds(job) if job.info else (
        (*pc.xyz.min(0)[:2], *pc.xyz.max(0)[:2]), (pc.xyz[:, 2].min(), pc.xyz[:, 2].max()))
    center = np.array([(minx + maxx) / 2, (miny + maxy) / 2, (minz + maxz) / 2])
    pos = (pc.xyz[idx] - center).astype("<f4")
    flags, parts = 0, [pos.tobytes()]
    if pc.rgb is not None:
        flags |= 1
        parts.append(np.ascontiguousarray(pc.rgb[idx]).astype(np.uint8).tobytes())
    i01 = pc.intensity_01()
    if i01 is not None:
        flags |= 2
        parts.append(np.rint(i01[idx] * 255).astype(np.uint8).tobytes())
    if pc.classification is not None:
        flags |= 4
        parts.append(pc.classification[idx].astype(np.uint8).tobytes())
    body = b"PCV1" + struct.pack("<II", len(idx), flags) + b"".join(parts)
    return Response(body, mimetype="application/octet-stream", headers={"Cache-Control": "no-store"})


# ----------------------------------------------------------------------------- task plumbing
def _unique(out_dir: Path, name: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / name
    stem, suf = p.stem, p.suffix
    k = 2
    while p.exists():
        p = out_dir / f"{stem}_{k}{suf}"
        k += 1
    return p


def _stem(job: Job) -> str:
    e = pcio._ext(job.name)
    return job.name[: -len(e)] if e and job.name.lower().endswith(e) else Path(job.name).stem


def _output(job: Job, path: Path, kind: str, label: str, **extra) -> dict:
    return {"name": path.name, "size": path.stat().st_size, "kind": kind, "label": label,
            "format": path.suffix.lstrip(".").lower(), "url": f"/api/jobs/{job.id}/files/{path.name}",
            "path": str(path) if job.external else None, **extra}


def _num(v, default=None, lo=None, hi=None):
    if v in (None, ""):
        return default
    v = float(v)
    if lo is not None and v < lo or hi is not None and v > hi:
        raise ValueError(f"value {v} out of range")
    return v


def start_task(job: Job, kind: str, fn, params: dict) -> dict:
    tid = uuid.uuid4().hex[:10]
    task = {"id": tid, "kind": kind, "state": "running", "stage": "Queued", "progress": None,
            "started": time.time(), "params": params}
    job.tasks[tid] = task

    def run():
        t0 = time.time()
        try:
            with TASK_LOCK:
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    result = fn(job, task, params)
                task.update(state="done", stage="Done", progress=1.0,
                            warnings=sorted({str(w.message) for w in caught}), **result)
        except MemoryError as e:
            task.update(state="error", stage="Failed", error=str(e) or "Out of memory")
        except Exception as e:
            task.update(state="error", stage="Failed", error=str(e))
        finally:
            task["seconds"] = round(time.time() - t0, 2)

    threading.Thread(target=run, daemon=True).start()
    return task


def _progress(task: dict, total: int):
    done = [0]

    def cb(n):
        done[0] += n
        task["progress"] = min(0.99, done[0] / max(1, total))
    return cb


# ----------------------------------------------------------------------------- convert
def _clean_convert_opts(fmt: str, body: dict, src_unit: str = "m") -> dict:
    o: dict = {}
    if fmt in ("las", "laz"):
        if body.get("las_version"):
            o["las_version"] = str(body["las_version"])
        if body.get("point_format") not in (None, "", "auto"):
            o["point_format"] = int(body["point_format"])
        if body.get("scale"):
            o["scale"] = float(body["scale"])
    if fmt in ("ply", "pcd"):
        o["ascii"] = bool(body.get("ascii"))
    if fmt in ("xyz", "txt", "asc"):
        o["delimiter"] = {"space": " ", "comma": ",", "semicolon": ";", "tab": "\t"}.get(
            body.get("delimiter", "space"), " ")
        o["header"] = bool(body.get("header"))
    if fmt in ("xyz", "txt", "asc", "csv", "pts", "ptx") and body.get("precision") not in (None, ""):
        o["precision"] = max(0, min(10, int(body["precision"])))
    return o


def run_convert(job: Job, task: dict, p: dict) -> dict:
    fmt, opts, every = p["format"], p["opts"], p["every"]
    tag = f"_v{opts['las_version'].replace('.', '')}" if fmt in ("las", "laz") and opts.get("las_version") else ""
    dst = _unique(job.out_dir, f"{_stem(job)}{tag}.{fmt}")
    src_ext = pcio._ext(job.name)
    if src_ext in (".las", ".laz") and fmt in ("las", "laz"):
        task["stage"] = "Streaming LAS/LAZ (every LAS field kept)"
        total = job.info["points"]
        n = stream.stream_las_copy(job.src, dst, opts.get("las_version"), opts.get("point_format"),
                                   opts.get("scale"), every, progress=_progress(task, total))
    else:
        task["stage"] = "Reading point cloud"
        pc = ensure_pc(job)
        if every > 1:
            pc = pc.subsample_every(every)
        task["stage"] = f"Writing {fmt.upper()}"
        pcio.write(pc, dst, **opts)
        n = len(pc)
    out = _output(job, dst, "convert", f"{fmt.upper()} file", points=n)
    return {"outputs": [out], "output": out}


@app.post("/api/jobs/<jid>/convert")
def api_convert(jid):
    job = get_job(jid)
    body = request.get_json(force=True, silent=True) or {}
    fmt = str(body.get("format", "")).lower()
    if fmt not in FORMAT_IDS:
        return error(f"Unknown output format '{fmt}'")
    ok, hint = format_available(fmt, lib_status())
    if not ok:
        return error(f"{fmt.upper()} needs an extra library: {hint}")
    try:
        params = {"format": fmt, "opts": _clean_convert_opts(fmt, body),
                  "every": max(1, int(body.get("every", 1)))}
    except (TypeError, ValueError) as e:
        return error(f"Invalid setting: {e}")
    return jsonify(start_task(job, "convert", run_convert, params))


# ----------------------------------------------------------------------------- compress
def run_compress(job: Job, task: dict, p: dict) -> dict:
    method, out_fmt = p["method"], p["out"]
    src_ext = pcio._ext(job.name)
    las_src = src_ext in (".las", ".laz")
    suffix = {"lossless": "_compressed", "thin": f"_thin{p['every']}",
              "voxel": f"_voxel{p['voxel_label']}"}[method]
    dst = _unique(job.out_dir, f"{_stem(job)}{suffix}.{out_fmt}")
    before = job.points
    scale = p.get("scale")

    if las_src and out_fmt in ("las", "laz") and method in ("lossless", "thin"):
        task["stage"] = "Compressing (streaming, every LAS field kept)"
        after = stream.stream_las_copy(job.src, dst, scale=scale,
                                       every=p["every"] if method == "thin" else 1,
                                       progress=_progress(task, before))
    else:
        task["stage"] = "Reading point cloud"
        pc = ensure_pc(job)
        if method == "thin":
            pc = pc.subsample_every(p["every"])
        elif method == "voxel":
            task["stage"] = "Voxel-grid downsampling"
            pc = cmp.voxel_downsample(pc, p["voxel"], p["keep"])
        task["stage"] = f"Writing {out_fmt.upper()}"
        opts = {"scale": scale} if out_fmt in ("las", "laz") and scale else {}
        pcio.write(pc, dst, **opts)
        after = len(pc)
    out = _output(job, dst, "compress", "Compressed cloud", points=after,
                  before_points=before, before_size=job.size)
    return {"outputs": [out], "output": out}


@app.post("/api/jobs/<jid>/compress")
def api_compress(jid):
    job = get_job(jid)
    b = request.get_json(force=True, silent=True) or {}
    try:
        method = b.get("method", "lossless")
        if method not in ("lossless", "voxel", "thin"):
            raise ValueError("method")
        out = str(b.get("out", "laz")).lower()
        if out not in ("laz", "las", "ply", "pcd", "e57", "npz"):
            raise ValueError("output format")
        ok, hint = format_available(out, lib_status())
        if not ok:
            return error(f"{out.upper()} needs an extra library: {hint}")
        disp = b.get("unit", "m")
        src_unit = b.get("src_unit", "m")
        voxel_disp = _num(b.get("voxel"), 0.05, 1e-6, 1e6)
        params = {
            "method": method, "out": out, "every": max(1, int(b.get("every", 10))),
            "voxel": raster.convert_len(voxel_disp, disp, src_unit),
            "voxel_label": f"{voxel_disp:g}{'m' if disp == 'm' else 'ft'}",
            "keep": "centroid" if b.get("keep") == "centroid" else "first",
            "scale": (raster.convert_len(_num(b["precision"]), disp, src_unit)
                      if b.get("precision") not in (None, "", "keep") else None),
        }
    except (TypeError, ValueError, KeyError) as e:
        return error(f"Invalid setting: {e}")
    return jsonify(start_task(job, "compress", run_compress, params))


# ----------------------------------------------------------------------------- terrain
def _terrain_params(b: dict) -> dict:
    disp = b.get("unit", "m")
    src = b.get("src_unit", "m")
    if disp not in ("m", "ft") or src not in UNITS:
        raise ValueError("units")
    L = lambda v, d=None: None if v in (None, "") and d is None else raster.convert_len(  # noqa: E731
        float(v if v not in (None, "") else d), disp, src)
    return {
        "unit": disp, "src_unit": src,
        "cell": L(_num(b.get("cell"), None, 1e-4, 1e6)),
        "cell_label": f"{float(b.get('cell')):g}{'m' if disp == 'm' else 'ft'}",
        "dem_stat": b.get("dem_stat", "mean") if b.get("dem_stat") in ("mean", "min", "max") else "mean",
        "ground": "class" if b.get("ground") == "class" else "auto",
        "fill_gap": L(b.get("fill_gap")) if b.get("fill_gap") not in (None, "") else None,
        "max_window": L(b.get("max_window")) if b.get("max_window") not in (None, "") else None,
        "slope": _num(b.get("slope"), 0.15, 0.0, 5.0),
        "smooth": int(_num(b.get("smooth"), 0, 0, 6)),
        "epsg": int(b["epsg"]) if str(b.get("epsg", "")).strip().isdigit() else None,
    }


def _grid_and_pass(job: Job, task: dict, p: dict, need_ground_class: bool):
    bounds, _ = job_bounds(job)
    grid = raster.Grid.from_bounds(*bounds, p["cell"])
    task["stage"] = f"Gridding {job.points:,} points into {grid.nx:,} x {grid.ny:,} cells"
    raws = raster.grid_pass(job_chunks(job), grid, ground_class=need_ground_class,
                            progress=_progress(task, job.points))
    return grid, raws


def _product(raws, grid, product, p):
    unit_m = raster.UNIT_TO_M[p["src_unit"]]
    z, info = raster.make_product(raws, grid, product, dem_stat=p["dem_stat"], ground=p["ground"],
                                  max_gap=p["fill_gap"], slope=p["slope"],
                                  max_window=p["max_window"], unit_m=unit_m)
    z = raster.smooth_surface(z, p["smooth"])
    # Z values -> chosen output unit
    z = z * (raster.UNIT_TO_M[p["src_unit"]] / raster.UNIT_TO_M[p["unit"]])
    return z, info


def _stats(z, unit):
    if not np.isfinite(z).any():
        return {}
    zmin, zmax = float(np.nanmin(z)), float(np.nanmax(z))
    f = raster.UNIT_TO_M[unit]
    return {"zmin": zmin, "zmax": zmax, "unit": unit,
            "zmin_m": zmin * f, "zmax_m": zmax * f, "zmin_ft": zmin * f / 0.3048, "zmax_ft": zmax * f / 0.3048}


def run_surface(job: Job, task: dict, p: dict) -> dict:
    grid, raws = _grid_and_pass(job, task, p, need_ground_class="dtm" in p["products"] and p["ground"] == "class")
    outputs, products = [], {}
    wkt = job.info.get("wkt") if job.info else None
    epsg = p["epsg"] or (job.info.get("epsg") if job.info else None)
    geographic = bool(job.info.get("geographic")) if job.info and not p["epsg"] else False
    stem = _stem(job)
    for prod in p["products"]:
        task["stage"] = f"Building {prod.upper()}" + (" (detecting ground)" if prod == "dtm" and p["ground"] == "auto" else "")
        z, info = _product(raws, grid, prod, p)
        base = f"{stem}_{prod.upper()}_{p['cell_label']}_{p['unit']}"
        st = _stats(z, p["unit"])
        meta = {"product": prod, "cell": p["cell_label"], **st, **info}
        if "tif" in p["formats"]:
            f = _unique(job.out_dir, base + ".tif")
            raster.write_geotiff(f, z, grid, epsg=epsg, geographic=geographic, xy_unit=p["src_unit"],
                                 description=f"{prod.upper()} elevations in {raster.UNIT_NAME[p['unit']]}")
            outputs.append(_output(job, f, "raster", f"{prod.upper()} GeoTIFF", **meta))
        if "asc" in p["formats"]:
            f = _unique(job.out_dir, base + ".asc")
            raster.write_ascii_grid(f, z, grid)
            if wkt:
                raster.write_prj_hint(f.with_suffix(".prj"), wkt)
            outputs.append(_output(job, f, "raster", f"{prod.upper()} ASCII grid", **meta))
        png, pinfo = raster.preview_image(z, grid)
        f = _unique(job.out_dir, base + "_preview.png")
        f.write_bytes(png)
        outputs.append(_output(job, f, "preview", f"{prod.upper()} preview image", preview=True,
                               **meta, legend_lo=pinfo["lo"], legend_hi=pinfo["hi"]))
        products[prod] = st
    return {"outputs": outputs, "products": products, "grid": {"nx": grid.nx, "ny": grid.ny}}


@app.post("/api/jobs/<jid>/surface")
def api_surface(jid):
    job = get_job(jid)
    b = request.get_json(force=True, silent=True) or {}
    try:
        p = _terrain_params(b)
        p["products"] = [x for x in ("dsm", "dtm", "dem") if x in (b.get("products") or [])]
        p["formats"] = [x for x in ("tif", "asc") if x in (b.get("formats") or ["tif"])]
        if not p["products"]:
            raise ValueError("choose at least one of DSM / DTM / DEM")
        if p["cell"] is None:
            raise ValueError("cell size is required")
    except (TypeError, ValueError, KeyError) as e:
        return error(f"Invalid setting: {e}")
    return jsonify(start_task(job, "surface", run_surface, p))


def run_contours(job: Job, task: dict, p: dict) -> dict:
    prod = p["surface"]
    grid, raws = _grid_and_pass(job, task, p, need_ground_class=prod == "dtm" and p["ground"] == "class")
    task["stage"] = f"Building {prod.upper()}"
    z, info = _product(raws, grid, prod, p)
    if p["contour_smooth"]:
        z = raster.smooth_surface(z, p["contour_smooth"])
    task["stage"] = "Tracing contour lines"
    levels = ctr.contour_levels(float(np.nanmin(z)), float(np.nanmax(z)), p["interval"])
    lines = ctr.make_contours(z, levels, p["major_every"], p["interval"])
    if not lines:
        raise ValueError("No contours in this elevation range - try a smaller interval.")
    unit_lbl = "m" if p["unit"] == "m" else "ft"
    base = f"{_stem(job)}_contours_{p['interval']:g}{unit_lbl}_{prod.upper()}"
    st = _stats(z, p["unit"])
    meta = {"product": prod, "interval": p["interval"], "levels": int(len(levels)),
            "lines": len(lines), **st}
    wkt = job.info.get("wkt") if job.info else None
    epsg = p["epsg"] or (job.info.get("epsg") if job.info else None)
    outputs = []
    task["stage"] = "Writing files"
    if "dxf" in p["formats"]:
        f = _unique(job.out_dir, base + ".dxf")
        ctr.write_dxf(f, lines, grid, p["unit"], labels=p["labels"])
        outputs.append(_output(job, f, "contours", "Contours - DXF (AutoCAD / Civil 3D)", **meta))
    if "shp" in p["formats"]:
        f = _unique(job.out_dir, base + "_shp.zip")
        ctr.write_shapefile_zip(f, lines, grid, p["unit"], wkt=wkt, name=base)
        outputs.append(_output(job, f, "contours", "Contours - Shapefile (zipped)", **meta))
    if "geojson" in p["formats"]:
        f = _unique(job.out_dir, base + ".geojson")
        ctr.write_geojson(f, lines, grid, p["unit"], epsg=epsg)
        outputs.append(_output(job, f, "contours", "Contours - GeoJSON", **meta))
    if "tif" in p["formats"]:
        f = _unique(job.out_dir, f"{_stem(job)}_{prod.upper()}_{p['cell_label']}_{p['unit']}.tif")
        raster.write_geotiff(f, z, grid, epsg=epsg, xy_unit=p["src_unit"])
        outputs.append(_output(job, f, "raster", f"{prod.upper()} GeoTIFF (used for contours)", **meta))
    png, pinfo = raster.preview_image(z, grid, contours=lines)
    f = _unique(job.out_dir, base + "_preview.png")
    f.write_bytes(png)
    outputs.append(_output(job, f, "preview", "Contour preview image", preview=True, **meta,
                           legend_lo=pinfo["lo"], legend_hi=pinfo["hi"]))
    return {"outputs": outputs}


@app.post("/api/jobs/<jid>/contours")
def api_contours(jid):
    job = get_job(jid)
    b = request.get_json(force=True, silent=True) or {}
    try:
        p = _terrain_params(b)
        if p["cell"] is None:
            raise ValueError("cell size is required")
        p["surface"] = b.get("surface", "dtm") if b.get("surface") in ("dtm", "dsm", "dem") else "dtm"
        p["interval"] = _num(b.get("interval"), 1.0, 1e-4, 1e6)
        p["major_every"] = int(_num(b.get("major_every"), 5, 0, 100))
        p["contour_smooth"] = int(_num(b.get("contour_smooth"), 1, 0, 6))
        p["labels"] = bool(b.get("labels", True))
        p["formats"] = [x for x in ("dxf", "shp", "geojson", "tif") if x in (b.get("formats") or ["dxf"])]
        if not p["formats"]:
            raise ValueError("choose at least one output format")
    except (TypeError, ValueError, KeyError) as e:
        return error(f"Invalid setting: {e}")
    return jsonify(start_task(job, "contours", run_contours, p))


# ----------------------------------------------------------------------------- task status / files
@app.get("/api/jobs/<jid>/tasks/<tid>")
def api_task(jid, tid):
    job = get_job(jid)
    task = job.tasks.get(tid)
    if not task:
        abort(404)
    out = {k: v for k, v in task.items() if k != "params"}
    if out["state"] == "running":
        out["seconds"] = round(time.time() - task["started"], 1)
    return jsonify(out)


@app.get("/api/jobs/<jid>/files/<path:name>")
def api_download(jid, name):
    job = get_job(jid)
    inline = request.args.get("inline") == "1"
    return send_from_directory(job.out_dir, name, as_attachment=not inline)


@app.errorhandler(404)
def not_found(e):
    if request.path.startswith("/api/"):
        return error(getattr(e, "description", "Not found"), 404)
    return e


@app.errorhandler(413)
def too_large(e):
    return error(f"File is larger than the {gb(app.config['MAX_CONTENT_LENGTH'])} upload limit "
                 f"(set PCC_MAX_UPLOAD_GB), or use 'Open from this PC'.", 413)


# ----------------------------------------------------------------------------- main
def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=cleanup_loop, daemon=True).start()
    port = int(os.environ.get("PCC_PORT", 5000))
    url = f"http://{'127.0.0.1' if HOST in ('0.0.0.0', '') else HOST}:{port}"
    libs = lib_status()
    ram = free_ram()
    print("=" * 66)
    print("  Point Cloud Converter  ->  " + url)
    print("  libraries : " + ", ".join(f"{k} {'OK' if v else 'missing'}" for k, v in libs.items()))
    print(f"  upload limit {gb(app.config['MAX_CONTENT_LENGTH'])} | free disk {gb(shutil.disk_usage(WORK).free)}"
          + (f" | free RAM {gb(ram)}" if ram else ""))
    print(f"  open-by-path: {'on' if ALLOW_PATHS else 'off'} | LAS/LAZ over {STREAM_POINTS:,} points are streamed")
    print("  press Ctrl+C to stop")
    print("=" * 66)
    if not os.environ.get("PCC_NO_BROWSER"):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    app.run(host=HOST, port=port, threaded=True, debug=False)


if __name__ == "__main__":
    main()
