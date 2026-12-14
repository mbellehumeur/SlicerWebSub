#!/usr/bin/env python3
"""Offline asserts for image_display_scene_ops parsers (no Slicer / hub)."""

from __future__ import annotations

import sys
from pathlib import Path

_PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(_PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(_PYTHON_ROOT))

from common.local_hub import bootstrap_hubinterface_paths  # noqa: E402


def main() -> int:
    bootstrap_hubinterface_paths()
    from image_display_scene_ops import (
        camera_pose_from_ops,
        is_stack_op,
        ops_from_scene_update_context,
        seg1_patches_from_ops,
        slice_intents_from_ops,
        stack_gesture_from_ops,
        vol1_patches_from_ops,
    )

    context = [
        {
            "key": "scene",
            "resource": {
                "ops": [
                    {
                        "op": "put",
                        "id": "cam1",
                        "node": {
                            "type": "camera",
                            "position": [1, 2, 3],
                            "focalPoint": [0, 0, 0],
                            "viewUp": [0, 0, 1],
                            "viewAngle": 30,
                        },
                    },
                    {
                        "op": "patch",
                        "id": "cam1",
                        "path": "#/viewAngle",
                        "value": 45,
                    },
                    {
                        "op": "put",
                        "id": "iraSlice-Red",
                        "node": {
                            "type": "view",
                            "kind": "slice",
                            "layoutName": "Red",
                            "sliceToRAS": [
                                1,
                                0,
                                0,
                                10,
                                0,
                                1,
                                0,
                                20,
                                0,
                                0,
                                1,
                                30,
                                0,
                                0,
                                0,
                                1,
                            ],
                            "fieldOfView": [100, 100, 1],
                        },
                    },
                    {"op": "patch", "id": "vol1", "path": "#/opacity", "value": 0.5},
                    {
                        "op": "patch",
                        "id": "seg1",
                        "path": "#/labelsVisible",
                        "value": False,
                    },
                    {"op": "scroll", "id": "stack", "delta": 2},
                    {"op": "zoom", "id": "stack", "factor": 1.2},
                    {"op": "cmd", "id": "_vanishing", "cmd": "vanishingStroke"},
                ]
            },
        },
        {"key": "livesync", "resource": {"op": "ping"}},
    ]

    ops = ops_from_scene_update_context(context)
    assert len(ops) == 8, ops
    # livesync row must not contribute scene ops
    assert all(str(o.get("op")) != "ping" for o in ops)

    pose = camera_pose_from_ops(ops)
    assert pose is not None
    assert pose["position"] == (1.0, 2.0, 3.0)
    assert pose["focalPoint"] == (0.0, 0.0, 0.0)
    assert pose["viewUp"] == (0.0, 0.0, 1.0)
    assert pose["viewAngle"] == 45.0

    slices = slice_intents_from_ops(ops)
    assert "Red" in slices
    assert slices["Red"]["fieldOfView"] == (100.0, 100.0, 1.0)
    assert len(slices["Red"]["sliceToRAS"]) == 16
    assert slices["Red"]["sliceToRAS"][3] == 10.0

    vol = vol1_patches_from_ops(ops)
    assert vol.get("opacity") == 0.5

    seg = seg1_patches_from_ops(ops)
    assert seg.get("labelsVisible") is False

    stack_ops = [o for o in ops if is_stack_op(o)]
    assert len(stack_ops) == 2
    gesture = stack_gesture_from_ops(stack_ops)
    assert gesture["scroll_delta"] == 2
    assert abs(float(gesture["zoom_factor"]) - 1.2) < 1e-9

    # Nested SegmentationDisplayModified
    nested = [
        {
            "key": "sceneUpdate",
            "resource": {
                "event": "SegmentationDisplayModified",
                "sourceId": "seg1",
                "display": {"labelsVisible": True, "opacity": 0.8},
            },
        }
    ]
    nested_ops = ops_from_scene_update_context(nested)
    assert len(nested_ops) == 2
    seg2 = seg1_patches_from_ops(nested_ops)
    assert seg2.get("labelsVisible") is True
    assert seg2.get("opacity") == 0.8

    print("PASS test_scene_ops")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
