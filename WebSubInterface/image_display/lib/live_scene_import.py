"""Import LiveScene ImagingStudy-open (worklist SlicerScenes) into MRML.

Fetches zarr volume chunks from ``blobBase`` (HTTP) or hub multipart file
payloads, then creates scalar volumes (+ basic W/L and fiducials).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import urllib.error
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import numpy as np
import slicer
import vtk

from imaging_study_context import HubFileEntry, ImagingStudyOpenPlan

LOGGER = logging.getLogger("WebSubInterface.ImageDisplay")

_ZDT = {
    "|i1": np.int8,
    "|u1": np.uint8,
    "<i2": np.int16,
    ">i2": np.dtype(">i2"),
    "<u2": np.uint16,
    "<i4": np.int32,
    "<u4": np.uint32,
    "<f4": np.float32,
    "<f8": np.float64,
}

_CHUNK_FETCH_CONCURRENCY = 12


def _ensure_trailing_slash(url: str) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    return text if text.endswith("/") else f"{text}/"


def _is_volume_node(node: Dict[str, Any]) -> bool:
    cls = str(node.get("class") or node.get("mrmlClass") or "").strip()
    source = node.get("source")
    if isinstance(source, dict):
        cls = cls or str(source.get("mrmlClass") or "").strip()
    ntype = str(node.get("type") or "").strip().lower()
    if ntype in ("image", "volume", "scalarvolume"):
        return True
    return "ScalarVolumeNode" in cls and "Display" not in cls


def _is_volume_display_node(node: Dict[str, Any]) -> bool:
    cls = str(node.get("class") or "").strip()
    source = node.get("source")
    if isinstance(source, dict):
        cls = cls or str(source.get("mrmlClass") or "").strip()
    ntype = str(node.get("type") or "").strip().lower()
    if "volumerendering" in cls.lower() or "VolumeRendering" in cls:
        return False
    if ntype in ("volumedisplay", "scalardisplay", "imagedisplay"):
        return True
    return "ScalarVolumeDisplayNode" in cls


def _is_markup_fiducial_node(node: Dict[str, Any]) -> bool:
    cls = str(node.get("class") or "").strip()
    source = node.get("source")
    if isinstance(source, dict):
        cls = cls or str(source.get("mrmlClass") or "").strip()
    ntype = str(node.get("type") or "").strip().lower()
    if ntype in ("markup", "fiducial", "markupsfiducial"):
        attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else node
        return bool(attrs.get("controlPoints"))
    return "MarkupsFiducial" in cls


def _node_attrs(node: Dict[str, Any]) -> Dict[str, Any]:
    attrs = node.get("attrs")
    return attrs if isinstance(attrs, dict) else {}


def _zarr_desc_from_node(node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    attrs = _node_attrs(node)
    zarr = attrs.get("zarr")
    if isinstance(zarr, dict) and zarr.get("shape") and zarr.get("chunks"):
        return zarr
    # mrson image nodes may put zarr at top level
    zarr = node.get("zarr")
    if isinstance(zarr, dict) and zarr.get("shape") and zarr.get("chunks"):
        return zarr
    return None


def _ijk_to_ras_from_node(node: Dict[str, Any]) -> Optional[List[float]]:
    attrs = _node_attrs(node)
    mat = attrs.get("ijkToRAS")
    if isinstance(mat, list) and len(mat) == 16:
        return [float(x) for x in mat]
    mat = node.get("ijkToRAS")
    if isinstance(mat, list) and len(mat) == 16:
        return [float(x) for x in mat]
    return None


def _build_local_blob_index(paths: List[str]) -> Dict[str, str]:
    """Map basename and sha256-* stem → local file path."""
    index: Dict[str, str] = {}
    for path in paths:
        if not os.path.isfile(path):
            continue
        base = os.path.basename(path)
        index[base] = path
        stem, ext = os.path.splitext(base)
        if stem.startswith("sha256-"):
            index[stem] = path
            if ext:
                index[f"{stem}{ext}"] = path
        if base.startswith("sha256-") and "." not in base[7:]:
            index[f"{base}.bin"] = path
    return index


def _read_bytes(url_or_path: str, local_blobs: Dict[str, str]) -> bytes:
    # Local hub payload / downloaded chunk
    if url_or_path in local_blobs:
        with open(local_blobs[url_or_path], "rb") as fh:
            return fh.read()
    base = os.path.basename(urlparse(url_or_path).path or url_or_path)
    if base in local_blobs:
        with open(local_blobs[base], "rb") as fh:
            return fh.read()
    stem, _ext = os.path.splitext(base)
    if stem in local_blobs:
        with open(local_blobs[stem], "rb") as fh:
            return fh.read()
    if os.path.isfile(url_or_path):
        with open(url_or_path, "rb") as fh:
            return fh.read()

    parsed = urlparse(url_or_path)
    if parsed.scheme not in ("http", "https"):
        raise RuntimeError(f"Cannot resolve LiveScene blob: {url_or_path}")
    try:
        with urllib.request.urlopen(url_or_path, timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"LiveScene blob fetch failed (HTTP {exc.code}): {url_or_path}"
        ) from exc


def _chunk_url(
    blob_base: str,
    zarr: Dict[str, Any],
    kk: int,
    jj: int,
    ii: int,
) -> str:
    hashes = zarr.get("chunkHashes")
    key = f"{kk}.{jj}.{ii}"
    if isinstance(hashes, dict) and hashes.get(key):
        return urljoin(_ensure_trailing_slash(blob_base), str(hashes[key]))
    zdir = str(zarr.get("dir") or "").strip().strip("/")
    dataset = str(zarr.get("dataset") if zarr.get("dataset") is not None else "0")
    if zdir:
        rel = f"{zdir}/{dataset}/{key}"
    else:
        rel = f"{dataset}/{key}"
    return urljoin(_ensure_trailing_slash(blob_base), rel)


def assemble_zarr_volume(
    blob_base: str,
    zarr: Dict[str, Any],
    local_blobs: Optional[Dict[str, str]] = None,
) -> np.ndarray:
    """Fetch zlib-deflated zarr chunks and assemble C-order (nz,ny,nx) array."""
    local = local_blobs or {}
    shape = [int(x) for x in zarr["shape"]]
    chunks = [int(x) for x in zarr["chunks"]]
    grid = zarr.get("chunkGrid")
    if isinstance(grid, list) and len(grid) == 3:
        ncz, ncy, ncx = [int(x) for x in grid]
    else:
        ncz = int(np.ceil(shape[0] / chunks[0]))
        ncy = int(np.ceil(shape[1] / chunks[1]))
        ncx = int(np.ceil(shape[2] / chunks[2]))
    nz, ny, nx = shape
    cz, cy, cx = chunks
    dtype = _ZDT.get(str(zarr.get("dtype") or "<i2"), np.int16)
    out = np.zeros((nz, ny, nx), dtype=dtype)

    jobs: List[Tuple[int, int, int, str]] = []
    for kk in range(ncz):
        for jj in range(ncy):
            for ii in range(ncx):
                jobs.append((kk, jj, ii, _chunk_url(blob_base, zarr, kk, jj, ii)))

    def _fetch_one(
        job: Tuple[int, int, int, str],
    ) -> Tuple[int, int, int, np.ndarray]:
        kk, jj, ii, url = job
        raw = _read_bytes(url, local)
        try:
            inflated = zlib.decompress(raw)
        except zlib.error as exc:
            raise RuntimeError(f"LiveScene chunk inflate failed: {url}") from exc
        chunk = np.frombuffer(inflated, dtype=dtype)
        expected = cz * cy * cx
        if chunk.size < expected:
            padded = np.zeros(expected, dtype=dtype)
            padded[: chunk.size] = chunk
            chunk = padded
        return kk, jj, ii, chunk.reshape((cz, cy, cx), order="C")

    concurrency = min(_CHUNK_FETCH_CONCURRENCY, max(1, len(jobs)))
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = [executor.submit(_fetch_one, job) for job in jobs]
        for future in as_completed(futures):
            kk, jj, ii, chunk = future.result()
            z0, y0, x0 = kk * cz, jj * cy, ii * cx
            zw = min(cz, nz - z0)
            yw = min(cy, ny - y0)
            xw = min(cx, nx - x0)
            out[z0 : z0 + zw, y0 : y0 + yw, x0 : x0 + xw] = chunk[:zw, :yw, :xw]

    return out


def _create_volume_from_array(
    name: str,
    arr: np.ndarray,
    ijk_to_ras: Optional[List[float]],
) -> Any:
    volume_node = slicer.mrmlScene.AddNewNodeByClass(
        "vtkMRMLScalarVolumeNode", name or "LiveSceneVolume"
    )
    slicer.util.updateVolumeFromArray(volume_node, arr)
    if ijk_to_ras:
        matrix = vtk.vtkMatrix4x4()
        for row in range(4):
            for col in range(4):
                matrix.SetElement(row, col, float(ijk_to_ras[row * 4 + col]))
        volume_node.SetIJKToRASMatrix(matrix)
    volume_node.CreateDefaultDisplayNodes()
    return volume_node


def _apply_volume_display(volume_node: Any, display_node_doc: Dict[str, Any]) -> None:
    attrs = _node_attrs(display_node_doc)
    display = volume_node.GetDisplayNode()
    if display is None:
        return
    if "window" in attrs and "level" in attrs:
        try:
            display.SetAutoWindowLevel(0)
            display.SetWindow(float(attrs["window"]))
            display.SetLevel(float(attrs["level"]))
        except Exception as exc:
            LOGGER.debug("LiveScene W/L apply failed: %s", exc)


def _create_fiducials(node: Dict[str, Any]) -> Optional[Any]:
    attrs = _node_attrs(node)
    points = attrs.get("controlPoints")
    if not isinstance(points, list) or not points:
        return None
    name = str(node.get("name") or node.get("id") or "F").strip() or "F"
    markups = slicer.mrmlScene.AddNewNodeByClass(
        "vtkMRMLMarkupsFiducialNode", name
    )
    color = attrs.get("color")
    display = markups.GetDisplayNode()
    if display is not None and isinstance(color, list) and len(color) >= 3:
        try:
            display.SetSelectedColor(float(color[0]), float(color[1]), float(color[2]))
        except Exception:
            pass
    for point in points:
        if not isinstance(point, dict):
            continue
        pos = point.get("position")
        if not isinstance(pos, list) or len(pos) < 3:
            continue
        label = str(point.get("label") or "").strip()
        idx = markups.AddControlPoint(
            float(pos[0]), float(pos[1]), float(pos[2]), label
        )
        if label:
            markups.SetNthControlPointLabel(idx, label)
    return markups


def _scene_doc_looks_valid(scene: Any) -> bool:
    if not isinstance(scene, dict):
        return False
    nodes = scene.get("nodes")
    blob_base = str(scene.get("blobBase") or "").strip()
    return isinstance(nodes, dict) and bool(blob_base)


def _files_may_contain_blobs(files: List[HubFileEntry]) -> bool:
    """True when files[] may hold hub blob payloads (not just a scene JSON URL)."""
    for entry in files:
        if entry.get("data") is not None:
            return True
        role = str(entry.get("role") or "").strip().lower()
        if role in ("blob", "chunk"):
            return True
        name = str(entry.get("fileName") or "").strip()
        if name.startswith("sha256-"):
            return True
    return False


def _load_scene_json_from_files(
    files: List[HubFileEntry],
) -> Tuple[Optional[Dict[str, Any]], str, Dict[str, str]]:
    """Download Hub files; return (scene_doc_or_None, temp_dir, local_blob_index)."""
    from image_display_client_load import download_hub_file_entries

    if not files:
        return None, "", {}

    temp_dir, local_paths = download_hub_file_entries(files)
    local_blobs = _build_local_blob_index(local_paths)
    scene_doc: Optional[Dict[str, Any]] = None

    for path in local_paths:
        lower = path.lower()
        base = os.path.basename(path).lower()
        if not (lower.endswith(".json") or "scene" in base):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            continue
        if _scene_doc_looks_valid(data):
            scene_doc = data
            break

    if scene_doc is None:
        for path in local_paths:
            if not path.lower().endswith(".json"):
                continue
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:
                continue
            if _scene_doc_looks_valid(data):
                scene_doc = data
                break

    return scene_doc, temp_dir, local_blobs


def load_livescene_study(plan: ImagingStudyOpenPlan) -> Dict[str, Any]:
    """Load LiveScene volumes (and fiducials) from ImagingStudy-open plan."""
    scene = plan.get("scene")
    files = list(plan.get("files") or [])
    temp_dir = ""
    local_blobs: Dict[str, str] = {}

    try:
        if not _scene_doc_looks_valid(scene):
            scene_from_files, temp_dir, local_blobs = _load_scene_json_from_files(
                files
            )
            scene = scene_from_files
        elif files and _files_may_contain_blobs(files):
            # Hub multipart: content-addressed chunks travel in files[].
            from image_display_client_load import download_hub_file_entries

            temp_dir, local_paths = download_hub_file_entries(files)
            local_blobs = _build_local_blob_index(local_paths)

        if not _scene_doc_looks_valid(scene):
            raise RuntimeError(
                "LiveScene open requires a scene document with nodes and blobBase"
            )

        assert isinstance(scene, dict)
        blob_base = _ensure_trailing_slash(str(scene.get("blobBase") or ""))
        nodes = scene.get("nodes")
        assert isinstance(nodes, dict)

        loaded_node_ids: List[str] = []
        volume_by_id: Dict[str, Any] = {}

        for node_id, node in nodes.items():
            if not isinstance(node, dict) or not _is_volume_node(node):
                continue
            zarr = _zarr_desc_from_node(node)
            if not zarr:
                LOGGER.info(
                    "LiveScene skip volume %s: no zarr descriptor", node_id
                )
                continue
            name = str(node.get("name") or node_id).strip() or str(node_id)
            LOGGER.info(
                "LiveScene loading volume %s shape=%s from %s",
                name,
                zarr.get("shape"),
                blob_base,
            )
            arr = assemble_zarr_volume(blob_base, zarr, local_blobs)
            volume_node = _create_volume_from_array(
                name, arr, _ijk_to_ras_from_node(node)
            )
            volume_by_id[str(node_id)] = volume_node
            volume_by_id[str(node.get("id") or node_id)] = volume_node
            nid = volume_node.GetID()
            if nid:
                loaded_node_ids.append(nid)

            # Apply first referenced ScalarVolumeDisplayNode W/L
            refs = node.get("refs") if isinstance(node.get("refs"), dict) else {}
            display_ids = refs.get("display") if isinstance(refs, dict) else None
            if isinstance(display_ids, list):
                for did in display_ids:
                    dnode = nodes.get(str(did))
                    if isinstance(dnode, dict) and _is_volume_display_node(dnode):
                        _apply_volume_display(volume_node, dnode)
                        break

        for node_id, node in nodes.items():
            if not isinstance(node, dict) or not _is_markup_fiducial_node(node):
                continue
            markups = _create_fiducials(node)
            if markups is not None:
                nid = markups.GetID()
                if nid:
                    loaded_node_ids.append(nid)

        if not loaded_node_ids:
            raise RuntimeError(
                "LiveScene open found no loadable scalar volumes "
                "(zarr volumes required)"
            )

        return {
            "loaded_node_ids": loaded_node_ids,
            "temp_dir": temp_dir,
            "load_status": "loaded",
            "error": "",
        }
    except Exception:
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise
