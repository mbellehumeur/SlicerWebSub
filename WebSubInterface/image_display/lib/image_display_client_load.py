"""Load Hub ImagingStudy-open context into the Slicer scene (main thread only)."""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, urlparse

import slicer

from imaging_study_context import (
    HUB_OPEN_MODE_DICOM_URL,
    HUB_OPEN_MODE_DICOMWEB,
    HUB_OPEN_MODE_FILES,
    HUB_OPEN_MODE_IDC,
    HUB_OPEN_MODE_LIVESCENE,
    HUB_OPEN_MODE_LOCAL_DICOM,
    HubFileEntry,
    ImagingStudyOpenPlan,
    resolve_imaging_study_open_plan,
)
from safe_zip import safe_extract_zip

LOGGER = logging.getLogger("WebSubInterface.ImageDisplay")

_DICOM_EXTENSIONS = (".dcm", ".dicom", ".ima")
_IDC_DOWNLOAD_CONCURRENCY = 20
# Soft cap for CRDC-prefix expansion (desktop can take more than browser NL).
_IDC_MAX_PREFIX_OBJECTS = 5000
_S3_VIRTUAL_HOST_RE = re.compile(
    r"^([^.]+)\.s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com$",
    re.IGNORECASE,
)


def _require_dicom_database() -> None:
    dicom_database = getattr(slicer, "dicomDatabase", None)
    if dicom_database is None or not dicom_database.isOpen:
        raise RuntimeError(
            "DICOM database is not open. Open the DICOM module in Slicer first."
        )


def _is_zip_name(name: str) -> bool:
    return name.lower().endswith(".zip")


def _default_download_name(url: str, index: int) -> str:
    path = urlparse(url).path
    base = os.path.basename(path)
    return base if base else f"hub-file-{index}"


def _safe_local_name(name: str, index: int) -> str:
    cleaned = os.path.basename(str(name or "").strip())
    if cleaned and cleaned not in (".", ".."):
        return cleaned
    return f"hub-file-{index}"


def _infer_filetype(file_path: str) -> str:
    lower = file_path.lower()
    if lower.endswith(".nii") or lower.endswith(".nii.gz"):
        return "Nifti"
    if lower.endswith(".nrrd"):
        return "NRRD"
    if lower.endswith(_DICOM_EXTENSIONS):
        return "DICOM"
    return "VolumeFile"


def _collect_dicom_paths(directory: str) -> List[str]:
    paths: List[str] = []
    for root, _, filenames in os.walk(directory):
        for filename in filenames:
            full_path = os.path.join(root, filename)
            lower = filename.lower()
            if lower.endswith(_DICOM_EXTENSIONS) or "." not in filename:
                paths.append(full_path)
    return paths


def _normalize_loaded_nodes(loaded_nodes: Any) -> List[Any]:
    if loaded_nodes is None:
        return []
    if isinstance(loaded_nodes, list):
        return loaded_nodes
    return [loaded_nodes]


def _node_ids_from_nodes(nodes: Sequence[Any]) -> List[str]:
    ids: List[str] = []
    for node in nodes:
        if node is None:
            continue
        node_id = node.GetID() if hasattr(node, "GetID") else ""
        if node_id:
            ids.append(node_id)
    return ids


def _hub_file_https_url(url: str) -> str:
    """Resolve Hub file URLs to HTTPS (IDC public buckets use s3:// or gs://)."""
    text = str(url or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    scheme = (parsed.scheme or "").lower()
    if scheme in ("http", "https"):
        return text
    if scheme == "s3":
        bucket = parsed.netloc.strip()
        key = parsed.path.lstrip("/")
        if not bucket or not key:
            raise RuntimeError(f"Invalid S3 file URL: {text}")
        encoded_key = "/".join(quote(part, safe="") for part in key.split("/"))
        return f"https://{bucket}.s3.amazonaws.com/{encoded_key}"
    if scheme == "gs":
        bucket = parsed.netloc.strip()
        key = parsed.path.lstrip("/")
        if not bucket or not key:
            raise RuntimeError(f"Invalid GCS file URL: {text}")
        encoded_key = "/".join(quote(part, safe="") for part in key.split("/"))
        return f"https://storage.googleapis.com/{bucket}/{encoded_key}"
    raise RuntimeError(f"Unsupported download URL scheme: {scheme!r}")


def _xml_local_name(tag: str) -> str:
    return tag.split("}", 1)[-1] if tag else ""


def _parse_s3_https_location(url: str) -> Optional[Tuple[str, str]]:
    """Parse virtual-hosted or path-style S3 HTTPS URL → (bucket, key)."""
    parsed = urlparse(str(url or "").strip())
    if (parsed.scheme or "").lower() not in ("http", "https"):
        return None
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lstrip("/")
    match = _S3_VIRTUAL_HOST_RE.match(host)
    if match:
        return match.group(1), path
    if host == "s3.amazonaws.com" or (
        host.startswith("s3.") and host.endswith(".amazonaws.com")
    ):
        if not path:
            return None
        parts = path.split("/", 1)
        bucket = parts[0]
        key = parts[1] if len(parts) > 1 else ""
        return bucket, key
    return None


def _s3_object_https_url(bucket: str, key: str) -> str:
    encoded_key = "/".join(quote(part, safe="") for part in key.split("/"))
    return f"https://{bucket}.s3.amazonaws.com/{encoded_key}"


def _is_s3_prefix_entry(entry: HubFileEntry) -> bool:
    """True when Hub files[] points at an S3 series/CRDC prefix, not an object."""
    file_name = str(entry.get("fileName") or "").strip()
    if file_name.endswith("/"):
        return True
    raw_url = str(entry.get("url") or "").strip()
    if not raw_url:
        return False
    try:
        https_url = _hub_file_https_url(raw_url)
    except Exception:
        https_url = raw_url
    parsed = urlparse(https_url)
    path = parsed.path or ""
    if not path.endswith("/"):
        return False
    return _parse_s3_https_location(https_url) is not None


def _list_s3_prefix_objects(bucket: str, prefix: str) -> List[Tuple[str, int]]:
    """List object keys under a public S3 prefix (ListObjectsV2).

    Returns ``[(key, size), ...]`` excluding directory placeholders.
    """
    cleaned_prefix = str(prefix or "").lstrip("/")
    if cleaned_prefix and not cleaned_prefix.endswith("/"):
        cleaned_prefix = f"{cleaned_prefix}/"

    objects: List[Tuple[str, int]] = []
    continuation: Optional[str] = None
    while True:
        query: Dict[str, str] = {
            "list-type": "2",
            "prefix": cleaned_prefix,
        }
        if continuation:
            query["continuation-token"] = continuation
        list_url = (
            f"https://{bucket}.s3.amazonaws.com/?"
            f"{urllib.parse.urlencode(query)}"
        )
        try:
            with urllib.request.urlopen(list_url, timeout=60) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(
                f"S3 list failed (HTTP {exc.code}) for s3://{bucket}/{cleaned_prefix}"
            ) from exc

        root = ET.fromstring(body)
        for contents in root.iter():
            if _xml_local_name(contents.tag) != "Contents":
                continue
            key = ""
            size = 0
            for child in list(contents):
                local = _xml_local_name(child.tag)
                if local == "Key":
                    key = (child.text or "").strip()
                elif local == "Size":
                    try:
                        size = int((child.text or "0").strip() or 0)
                    except ValueError:
                        size = 0
            if key and not key.endswith("/"):
                objects.append((key, size))
                if len(objects) > _IDC_MAX_PREFIX_OBJECTS:
                    raise RuntimeError(
                        f"IDC prefix has more than {_IDC_MAX_PREFIX_OBJECTS} objects "
                        f"(s3://{bucket}/{cleaned_prefix})"
                    )

        truncated = False
        next_token = ""
        for child in root.iter():
            local = _xml_local_name(child.tag)
            if local == "IsTruncated":
                truncated = (child.text or "").strip().lower() == "true"
            elif local == "NextContinuationToken":
                next_token = (child.text or "").strip()
        if truncated and next_token:
            continuation = next_token
            continue
        break

    return objects


def _list_s3_prefix_as_file_entries(entry: HubFileEntry) -> List[HubFileEntry]:
    raw_url = str(entry.get("url") or "").strip()
    https_url = _hub_file_https_url(raw_url)
    location = _parse_s3_https_location(https_url)
    if location is None:
        raise RuntimeError(f"Not an S3 prefix URL: {raw_url}")
    bucket, prefix = location
    if not bucket or not prefix:
        raise RuntimeError(f"Incomplete S3 prefix URL: {raw_url}")

    LOGGER.info(
        "Image Display listing IDC S3 prefix s3://%s/%s",
        bucket,
        prefix.rstrip("/") + "/",
    )
    objects = _list_s3_prefix_objects(bucket, prefix)
    files: List[HubFileEntry] = []
    for key, _size in objects:
        file_name = key.rsplit("/", 1)[-1] or key
        files.append(
            {
                "url": _s3_object_https_url(bucket, key),
                "fileName": file_name,
                "mimeType": str(entry.get("mimeType") or ""),
                "role": str(entry.get("role") or ""),
                "label": str(entry.get("label") or ""),
            }
        )
    return files


def expand_idc_hub_file_entries(
    files: Sequence[HubFileEntry],
) -> List[HubFileEntry]:
    """Expand CRDC/S3 prefix entries to per-object download URLs."""
    expanded: List[HubFileEntry] = []
    for entry in files:
        if not _is_s3_prefix_entry(entry):
            expanded.append(dict(entry))
            continue
        listed = _list_s3_prefix_as_file_entries(entry)
        if not listed:
            raise RuntimeError(
                "No DICOM objects found under IDC prefix: "
                f"{entry.get('url') or entry.get('fileName') or '(unknown)'}"
            )
        LOGGER.info(
            "Image Display expanded IDC prefix to %d object(s): %s",
            len(listed),
            entry.get("url") or "",
        )
        expanded.extend(listed)
    return expanded


def _download_hub_file_entry(
    temp_dir: str, index: int, entry: HubFileEntry
) -> List[str]:
    local_paths: List[str] = []
    url = _hub_file_https_url(str(entry.get("url") or "").strip())
    file_name = _safe_local_name(str(entry.get("fileName") or ""), index)
    data = entry.get("data")

    if isinstance(data, (bytes, bytearray, memoryview)):
        local_path = os.path.join(temp_dir, file_name)
        with open(local_path, "wb") as handle:
            handle.write(bytes(data))
        if _is_zip_name(local_path):
            extract_dir = os.path.join(temp_dir, f"zip-{index}")
            os.makedirs(extract_dir, exist_ok=True)
            with zipfile.ZipFile(local_path, "r") as archive:
                safe_extract_zip(archive, extract_dir)
            local_paths.extend(_collect_dicom_paths(extract_dir))
            for root, _, names in os.walk(extract_dir):
                for name in names:
                    if not name.lower().endswith(".zip"):
                        local_paths.append(os.path.join(root, name))
        else:
            local_paths.append(local_path)
        return local_paths

    if not url:
        return local_paths

    parsed_download = urlparse(url)
    if (parsed_download.scheme or "").lower() not in ("http", "https"):
        raise RuntimeError(
            f"Unsupported download URL scheme: {parsed_download.scheme!r}"
        )

    download_name = file_name or _default_download_name(url, index)
    local_path = os.path.join(temp_dir, download_name)
    urllib.request.urlretrieve(url, local_path)

    if _is_zip_name(local_path):
        extract_dir = os.path.join(temp_dir, f"zip-{index}")
        os.makedirs(extract_dir, exist_ok=True)
        with zipfile.ZipFile(local_path, "r") as archive:
            safe_extract_zip(archive, extract_dir)
        for root, _, names in os.walk(extract_dir):
            for name in names:
                full = os.path.join(root, name)
                if not name.lower().endswith(".zip"):
                    local_paths.append(full)
    else:
        local_paths.append(local_path)
    return local_paths


def _load_dicom_paths(file_paths: List[str]) -> List[str]:
    if not file_paths:
        raise RuntimeError("No DICOM files found to load")
    _require_dicom_database()
    from DICOMLib import DICOMUtils

    loadables_by_plugin, load_enabled = DICOMUtils.getLoadablesFromFileLists(
        [file_paths]
    )
    if not load_enabled:
        raise RuntimeError("No DICOM loadables found for downloaded files")
    DICOMUtils.selectHighestConfidenceLoadables(loadables_by_plugin)
    return DICOMUtils.loadLoadables(loadables_by_plugin)


def download_hub_file_entries(
    files: Sequence[HubFileEntry],
) -> Tuple[str, List[str]]:
    """Download Hub file entries to a temp directory; returns (temp_dir, local_paths)."""
    temp_dir = tempfile.mkdtemp(prefix="hub-id-")
    local_paths: List[str] = []

    try:
        for index, entry in enumerate(files):
            local_paths.extend(_download_hub_file_entry(temp_dir, index, entry))

        deduped: List[str] = []
        seen = set()
        for path in local_paths:
            normalized = os.path.normpath(path)
            if normalized in seen or not os.path.isfile(normalized):
                continue
            seen.add(normalized)
            deduped.append(normalized)

        if not deduped:
            raise RuntimeError("No files downloaded from Hub open context")

        return temp_dir, deduped
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def download_idc_hub_file_entries(
    files: Sequence[HubFileEntry],
) -> Tuple[str, List[str]]:
    """Parallel download for IDC direct-bucket opens (many DICOM instances)."""
    temp_dir = tempfile.mkdtemp(prefix="hub-idc-")
    local_paths: List[str] = []
    concurrency = min(_IDC_DOWNLOAD_CONCURRENCY, max(1, len(files)))

    try:
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = {
                executor.submit(
                    _download_hub_file_entry, temp_dir, index, entry
                ): index
                for index, entry in enumerate(files)
            }
            for future in as_completed(futures):
                local_paths.extend(future.result())

        deduped: List[str] = []
        seen = set()
        for path in local_paths:
            normalized = os.path.normpath(path)
            if normalized in seen or not os.path.isfile(normalized):
                continue
            seen.add(normalized)
            deduped.append(normalized)

        if not deduped:
            raise RuntimeError("No IDC files downloaded from Hub open context")

        return temp_dir, deduped
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def _load_downloaded_dicom_study(
    temp_dir: str, local_paths: List[str]
) -> Dict[str, Any]:
    dicom_paths = _collect_dicom_paths(temp_dir)
    if not dicom_paths:
        dicom_paths = [
            path
            for path in local_paths
            if _infer_filetype(path) == "DICOM"
            or path.lower().endswith(_DICOM_EXTENSIONS)
        ]
    if not dicom_paths:
        dicom_paths = list(local_paths)

    from DICOMLib import DICOMUtils

    _require_dicom_database()
    parent_dir = os.path.commonpath(dicom_paths) if dicom_paths else temp_dir
    if not os.path.isdir(parent_dir):
        parent_dir = temp_dir
    # Copy into the DICOM DB so clear_loaded_study can delete temp_dir safely.
    DICOMUtils.importDicom(parent_dir, copyFiles=True)

    loaded_node_ids = _load_dicom_paths(dicom_paths)
    if not loaded_node_ids:
        raise RuntimeError("DICOM import did not load any nodes into the scene")
    return {
        "loaded_node_ids": loaded_node_ids,
        "temp_dir": temp_dir,
        "load_status": "loaded",
        "error": "",
    }


def load_idc_study(plan: ImagingStudyOpenPlan) -> Dict[str, Any]:
    files = plan.get("files") or []
    if not files:
        raise RuntimeError("idc open requires at least one file URL")

    files = expand_idc_hub_file_entries(files)
    if not files:
        raise RuntimeError("idc open resolved to zero downloadable files")

    study_uid = str(plan.get("study_uid") or "").strip()
    series_uid = str(plan.get("series_uid") or "").strip()
    LOGGER.info(
        "Image Display IDC parallel download (%d file(s), concurrency %d) "
        "study=%s series=%s",
        len(files),
        min(_IDC_DOWNLOAD_CONCURRENCY, len(files)),
        study_uid or "(unknown)",
        series_uid or "(unknown)",
    )

    temp_dir, local_paths = download_idc_hub_file_entries(files)
    try:
        return _load_downloaded_dicom_study(temp_dir, local_paths)
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def load_dicom_url_study(plan: ImagingStudyOpenPlan) -> Dict[str, Any]:
    files = plan.get("files") or []
    if not files:
        raise RuntimeError("dicom-url open requires at least one file URL")

    temp_dir, local_paths = download_hub_file_entries(files)
    try:
        return _load_downloaded_dicom_study(temp_dir, local_paths)
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def load_files_study(plan: ImagingStudyOpenPlan) -> Dict[str, Any]:
    files = plan.get("files") or []
    if not files:
        raise RuntimeError("files open requires at least one file entry")

    temp_dir, local_paths = download_hub_file_entries(files)
    loaded_node_ids: List[str] = []
    try:
        for local_path in local_paths:
            file_type = _infer_filetype(local_path)
            if file_type == "DICOM":
                loaded_node_ids.extend(_load_dicom_paths([local_path]))
                continue
            loaded = slicer.util.loadNodeFromFile(local_path, file_type, {})
            loaded_node_ids.extend(_node_ids_from_nodes(_normalize_loaded_nodes(loaded)))

        if not loaded_node_ids:
            raise RuntimeError("No volume nodes loaded from files open context")

        return {
            "loaded_node_ids": loaded_node_ids,
            "temp_dir": temp_dir,
            "load_status": "loaded",
            "error": "",
        }
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def load_dicomweb_study(plan: ImagingStudyOpenPlan) -> Dict[str, Any]:
    study_uid = str(plan.get("study_uid") or "").strip()
    dicomweb_root = str(plan.get("dicomweb_root") or "").strip()
    series_uid = str(plan.get("series_uid") or "").strip() or None

    if not study_uid:
        raise RuntimeError("dicomweb open requires a DICOM study UID")
    if not dicomweb_root:
        raise RuntimeError("dicomweb open requires a DICOMweb root URL")

    _require_dicom_database()
    from DICOMLib import DICOMUtils

    loaded_uids = DICOMUtils.importFromDICOMWeb(
        dicomWebEndpoint=dicomweb_root,
        studyInstanceUID=study_uid,
        seriesInstanceUID=series_uid,
    )
    if not loaded_uids:
        raise RuntimeError("DICOMweb import did not return any study UIDs")

    file_paths: List[str] = []
    for study_id in loaded_uids:
        for series_id in slicer.dicomDatabase.seriesForStudy(study_id):
            for instance in slicer.dicomDatabase.instancesForSeries(series_id):
                file_paths.append(slicer.dicomDatabase.fileForInstance(instance))

    loaded_node_ids = _load_dicom_paths(file_paths)
    if not loaded_node_ids:
        raise RuntimeError("DICOMweb import did not load any nodes into the scene")

    return {
        "loaded_node_ids": loaded_node_ids,
        "temp_dir": "",
        "load_status": "loaded",
        "error": "",
    }


def _idc_plan_from_fallback(
    plan: ImagingStudyOpenPlan,
) -> ImagingStudyOpenPlan:
    fallback = plan.get("idc_fallback") or {}
    files = fallback.get("files") or []
    return {
        "mode": HUB_OPEN_MODE_IDC,
        "study_id": str(plan.get("study_id") or "").strip(),
        "study_uid": str(fallback.get("study_uid") or plan.get("study_uid") or "").strip(),
        "series_uid": str(
            fallback.get("series_uid") or plan.get("series_uid") or ""
        ).strip(),
        "files": files,
    }


def load_dicomweb_study_with_fallback(plan: ImagingStudyOpenPlan) -> Dict[str, Any]:
    fallback = plan.get("idc_fallback") or {}
    fallback_files = fallback.get("files") or []
    dicomweb_root = str(plan.get("dicomweb_root") or "").strip()

    if fallback_files and not dicomweb_root:
        return load_idc_study(_idc_plan_from_fallback(plan))

    if not dicomweb_root:
        raise RuntimeError("dicomweb open requires urn:cast:dicomweb-root")

    try:
        return load_dicomweb_study(plan)
    except Exception as exc:
        if fallback_files:
            LOGGER.warning(
                "Image Display DICOMweb failed; using IDC bucket fallback: %s",
                exc,
            )
            return load_idc_study(_idc_plan_from_fallback(plan))
        raise


def clear_loaded_study(
    node_ids: Sequence[str],
    temp_dir: str,
    *,
    reset_viewports: bool = True,
) -> None:
    if reset_viewports:
        reset_image_display_viewports()

    for node_id in node_ids:
        if not node_id:
            continue
        node = slicer.mrmlScene.GetNodeByID(node_id)
        if node is not None:
            slicer.mrmlScene.RemoveNode(node)

    if temp_dir and os.path.isdir(temp_dir):
        shutil.rmtree(temp_dir, ignore_errors=True)

    if reset_viewports:
        force_image_display_render()


def reset_image_display_viewports() -> None:
    """Unlink volumes from slice views so the UI does not show stale pixels."""
    try:
        slicer.util.setSliceViewerLayers(
            background=None,
            foreground=None,
            label=None,
        )
    except Exception as exc:
        LOGGER.warning("Image Display viewport reset failed: %s", exc)


def force_image_display_render() -> None:
    try:
        slicer.util.forceRenderAllViews()
        slicer.app.processEvents()
    except Exception as exc:
        LOGGER.warning("Image Display force render failed: %s", exc)


def _first_scalar_volume_node(node_ids: Sequence[str]) -> Any:
    for node_id in node_ids:
        if not node_id:
            continue
        node = slicer.mrmlScene.GetNodeByID(node_id)
        if node is None:
            continue
        if node.IsA("vtkMRMLScalarVolumeNode"):
            return node
    return None


def show_loaded_volumes_in_viewports(node_ids: Sequence[str]) -> None:
    """Show the first loaded scalar volume in three slices + 3D (volume rendering)."""
    volume_node = _first_scalar_volume_node(node_ids)
    if volume_node is None:
        LOGGER.info("Image Display: no scalar volume to show in viewports")
        return

    try:
        layout_manager = slicer.app.layoutManager()
        if layout_manager is not None:
            layout_manager.setLayout(
                slicer.vtkMRMLLayoutNode.SlicerLayoutFourUpView
            )
    except Exception as exc:
        LOGGER.warning("Image Display FourUp layout failed: %s", exc)

    try:
        slicer.util.setSliceViewerLayers(
            background=volume_node,
            foreground=None,
            label=None,
            fit=True,
        )
    except Exception as exc:
        LOGGER.warning("Image Display slice layers failed: %s", exc)

    try:
        vr_logic = slicer.modules.volumerendering.logic()
        display_node = vr_logic.CreateDefaultVolumeRenderingNodes(volume_node)
        if display_node is not None:
            display_node.SetVisibility(True)
    except Exception as exc:
        LOGGER.warning("Image Display volume rendering failed: %s", exc)

    try:
        layout_manager = slicer.app.layoutManager()
        if layout_manager is not None:
            three_d_widget = layout_manager.threeDWidget(0)
            if three_d_widget is not None:
                three_d_view = three_d_widget.threeDView()
                three_d_view.resetFocalPoint()
                three_d_view.resetCamera()
    except Exception as exc:
        LOGGER.warning("Image Display 3D camera reset failed: %s", exc)

    force_image_display_render()
    LOGGER.info(
        "Image Display showed volume in FourUp + VR: %s",
        volume_node.GetName() if hasattr(volume_node, "GetName") else "(volume)",
    )


def load_local_dicom_study(plan: ImagingStudyOpenPlan) -> Dict[str, Any]:
    """Load a study already present in ``slicer.dicomDatabase`` by StudyInstanceUID."""
    study_uid = str(plan.get("study_uid") or "").strip()
    if not study_uid:
        raise RuntimeError("local-dicom open requires a DICOM study UID")

    _require_dicom_database()

    file_paths: List[str] = []
    try:
        series_list = slicer.dicomDatabase.seriesForStudy(study_uid) or []
    except Exception as exc:
        raise RuntimeError(
            f"local-dicom: study not found in DICOM database ({study_uid})"
        ) from exc

    if not series_list:
        raise RuntimeError(
            f"local-dicom: no series for study {study_uid} in DICOM database"
        )

    for series_id in series_list:
        for instance in slicer.dicomDatabase.instancesForSeries(series_id) or []:
            path = slicer.dicomDatabase.fileForInstance(instance)
            if path:
                file_paths.append(path)

    loaded_node_ids = _load_dicom_paths(file_paths)
    if not loaded_node_ids:
        raise RuntimeError("local-dicom import did not load any nodes into the scene")

    return {
        "loaded_node_ids": loaded_node_ids,
        "temp_dir": "",
        "load_status": "loaded",
        "error": "",
    }


def load_imaging_study_open(context: Any) -> Dict[str, Any]:
    plan = resolve_imaging_study_open_plan(context)
    if plan is None:
        return {
            "loaded_node_ids": [],
            "temp_dir": "",
            "load_status": "error",
            "error": "Could not resolve imaging study open plan",
        }

    mode = str(plan.get("mode") or "").strip()
    study_id = str(plan.get("study_id") or "").strip()
    LOGGER.info(
        "Image Display loading study=%s mode=%s",
        study_id or "(unknown)",
        mode,
    )

    try:
        if mode == HUB_OPEN_MODE_DICOM_URL:
            result = load_dicom_url_study(plan)
        elif mode == HUB_OPEN_MODE_LIVESCENE:
            from live_scene_import import load_livescene_study

            result = load_livescene_study(plan)
        elif mode == HUB_OPEN_MODE_FILES:
            result = load_files_study(plan)
        elif mode == HUB_OPEN_MODE_DICOMWEB:
            result = load_dicomweb_study_with_fallback(plan)
        elif mode == HUB_OPEN_MODE_IDC:
            result = load_idc_study(plan)
        elif mode == HUB_OPEN_MODE_LOCAL_DICOM:
            result = load_local_dicom_study(plan)
        else:
            raise RuntimeError(f"Unsupported open mode: {mode or '(empty)'}")

        LOGGER.info(
            "Image Display loaded study=%s nodes=%s",
            study_id or "(unknown)",
            len(result.get("loaded_node_ids") or []),
        )
        if str(result.get("load_status") or "").strip() in ("", "loaded"):
            show_loaded_volumes_in_viewports(result.get("loaded_node_ids") or [])
        return result
    except Exception as exc:
        message = str(exc).strip() or exc.__class__.__name__
        LOGGER.warning(
            "Image Display failed to load study=%s mode=%s: %s",
            study_id or "(unknown)",
            mode,
            message,
        )
        try:
            slicer.util.errorDisplay(
                f"Hub Image Display failed to load study: {message}"
            )
        except Exception:
            pass
        return {
            "loaded_node_ids": [],
            "temp_dir": "",
            "load_status": "error",
            "error": message,
        }
