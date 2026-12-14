#!/usr/bin/env python3
"""Offline asserts for image_display imaging_study_context (no Slicer / hub)."""

from __future__ import annotations

import sys
from pathlib import Path

_PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(_PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(_PYTHON_ROOT))

from common.local_hub import bootstrap_hubinterface_paths  # noqa: E402


def main() -> int:
    bootstrap_hubinterface_paths()
    from imaging_study_context import (
        HUB_OPEN_MODE_DICOMWEB,
        HUB_OPEN_MODE_FILES,
        HUB_OPEN_MODE_LIVESCENE,
        HUB_OPEN_MODE_LOCAL_DICOM,
        extract_open_mode,
        resolve_imaging_study_open_plan,
    )

    files_context = [
        {
            "key": "study",
            "resource": {
                "id": "demo-1",
                "identifier": [
                    {"system": "urn:cast:open-mode", "value": "files"},
                ],
            },
        },
        {
            "key": "files",
            "resource": {
                "files": [
                    {
                        "url": "https://example.com/vol.nrrd",
                        "fileName": "vol.nrrd",
                    }
                ]
            },
        },
    ]
    assert extract_open_mode(files_context) == HUB_OPEN_MODE_FILES
    plan = resolve_imaging_study_open_plan(files_context)
    assert plan is not None
    assert plan["mode"] == HUB_OPEN_MODE_FILES
    assert plan["study_id"] == "demo-1"
    assert len(plan.get("files") or []) == 1

    dicomweb_context = [
        {
            "key": "study",
            "resource": {
                "id": "study-uid-demo",
                "uid": "1.2.3",
                "identifier": [
                    {"system": "urn:cast:open-mode", "value": "dicomweb"},
                    {
                        "system": "urn:cast:dicomweb-root",
                        "value": "https://example.com/dicomweb",
                    },
                ],
            },
        }
    ]
    plan2 = resolve_imaging_study_open_plan(dicomweb_context)
    assert plan2 is not None
    assert plan2["mode"] == HUB_OPEN_MODE_DICOMWEB
    assert plan2["study_uid"] == "1.2.3"
    assert plan2["dicomweb_root"] == "https://example.com/dicomweb"

    local_context = [
        {
            "key": "study",
            "resource": {
                "id": "slicer-dicom:1.2.3",
                "uid": "1.2.3",
                "identifier": [
                    {"system": "urn:cast:open-mode", "value": "local-dicom"},
                ],
            },
        }
    ]
    assert extract_open_mode(local_context) == HUB_OPEN_MODE_LOCAL_DICOM

    # Worklist SlicerScenes: open-mode=files plus embedded LiveScene resource.
    livescene_context = [
        {
            "key": "study",
            "resource": {
                "id": "scene-ctacardio",
                "identifier": [
                    {"system": "urn:cast:open-mode", "value": "files"},
                    {
                        "system": "urn:cast:worklist-sample-id",
                        "value": "scene-ctacardio",
                    },
                ],
            },
        },
        {
            "key": "files",
            "resource": {
                "files": [
                    {
                        "url": "https://example.com/CTACardio.json",
                        "fileName": "CTACardio.json",
                        "role": "scene",
                        "mimeType": "application/vnd.slicerlive.scene+json",
                    }
                ]
            },
        },
        {
            "key": "scene",
            "resource": {
                "blobBase": "https://example.com/blobs/",
                "nodes": {
                    "vol": {
                        "class": "vtkMRMLScalarVolumeNode",
                        "name": "CTA",
                        "attrs": {
                            "zarr": {
                                "shape": [2, 2, 2],
                                "chunks": [2, 2, 2],
                                "chunkGrid": [1, 1, 1],
                                "dtype": "<i2",
                            },
                            "ijkToRAS": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
                        },
                    }
                },
            },
        },
    ]
    assert extract_open_mode(livescene_context) == HUB_OPEN_MODE_LIVESCENE
    plan3 = resolve_imaging_study_open_plan(livescene_context)
    assert plan3 is not None
    assert plan3["mode"] == HUB_OPEN_MODE_LIVESCENE
    assert plan3["study_id"] == "scene-ctacardio"
    assert isinstance(plan3.get("scene"), dict)
    assert (plan3.get("scene") or {}).get("blobBase")

    print("PASS test_imaging_study_context")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
