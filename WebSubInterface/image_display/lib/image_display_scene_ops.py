"""Apply IRA/OHIF ``scene`` / ``sceneUpdate`` ops from Hub scene-update into MRML.

Shared dialect with OHIF ``apply-scene-camera.ts`` / HandsHover stack ops and
IRA ``ira-live-scene-bridge.ts``. LiveSync ``livesync`` wires are handled
separately in ``image_display_livesync_bridge``.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple, TypedDict

LOGGER = logging.getLogger("WebSubInterface.ImageDisplay")

HUB_CAM_NODE_ID = "cam1"
HUB_VOL_NODE_ID = "vol1"
HUB_SEG_NODE_ID = "seg1"
IRA_SLICE_PREFIX = "iraslice-"

STACK_OPS = frozenset({"scroll", "zoom", "pan", "activateviewport"})


class CameraPose(TypedDict):
    position: Tuple[float, float, float]
    focalPoint: Tuple[float, float, float]
    viewUp: Tuple[float, float, float]
    viewAngle: float


class SliceIntent(TypedDict, total=False):
    layoutName: str
    sliceToRAS: List[float]
    fieldOfView: Tuple[float, float, float]


class StackGesture(TypedDict, total=False):
    scroll_delta: int
    zoom_factor: float
    pan_dx: float
    pan_dy: float
    activate_delta: int
    viewport_id: str


def _as_vec3(value: Any) -> Optional[Tuple[float, float, float]]:
    if not isinstance(value, (list, tuple)) or len(value) < 3:
        return None
    try:
        a, b, c = float(value[0]), float(value[1]), float(value[2])
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(x) for x in (a, b, c)):
        return None
    return (a, b, c)


def _norm_path(path: Any) -> str:
    text = str(path or "").strip()
    if text.startswith("#/"):
        return text[2:]
    if text.startswith("/"):
        return text[1:]
    return text


def ops_from_scene_update_context(context: Any) -> List[Dict[str, Any]]:
    """Collect mrson / HandsHover ops from ``scene`` / ``sceneUpdate`` rows."""
    if not isinstance(context, list):
        return []
    ops: List[Dict[str, Any]] = []
    for item in context:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip().lower()
        if key not in ("scene", "sceneupdate"):
            continue
        resource = item.get("resource")
        if not isinstance(resource, dict):
            continue
        raw_ops = resource.get("ops")
        if isinstance(raw_ops, list):
            for op in raw_ops:
                if isinstance(op, dict) and str(op.get("op") or "").strip():
                    ops.append(op)
        # Nested SegmentationDisplayModified → synthetic patches (IRA).
        ev_name = str(resource.get("event") or "").strip()
        display = resource.get("display")
        if ev_name == "SegmentationDisplayModified" and isinstance(display, dict):
            source_id = (
                str(resource.get("sourceId") or HUB_SEG_NODE_ID).strip()
                or HUB_SEG_NODE_ID
            )
            ops.extend(_segmentation_display_ops(source_id, display))
    return ops


def _segmentation_display_ops(
    node_id: str, display: Dict[str, Any]
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if "labelsVisible" in display:
        out.append(
            {
                "op": "patch",
                "id": node_id,
                "path": "#/labelsVisible",
                "value": bool(display.get("labelsVisible")),
            }
        )
    if isinstance(display.get("segments"), list):
        out.append(
            {
                "op": "patch",
                "id": node_id,
                "path": "#/segments",
                "value": display.get("segments"),
            }
        )
    if "visible" in display:
        out.append(
            {
                "op": "patch",
                "id": node_id,
                "path": "#/visible",
                "value": bool(display.get("visible")),
            }
        )
    if "opacity" in display:
        out.append(
            {
                "op": "patch",
                "id": node_id,
                "path": "#/opacity",
                "value": display.get("opacity"),
            }
        )
    return out


def _is_cam1_op(op: Dict[str, Any]) -> bool:
    op_id = str(op.get("id") or "").strip()
    if op_id == HUB_CAM_NODE_ID:
        return True
    node = op.get("node")
    if isinstance(node, dict) and str(node.get("type") or "").strip() == "camera":
        return True
    return False


def _pose_from_node(node: Any) -> Optional[CameraPose]:
    if not isinstance(node, dict):
        return None
    ntype = str(node.get("type") or "").strip()
    if ntype and ntype != "camera":
        return None
    position = _as_vec3(node.get("position"))
    focal = _as_vec3(node.get("focalPoint"))
    view_up = _as_vec3(node.get("viewUp"))
    if not position or not focal or not view_up:
        return None
    try:
        angle = float(node.get("viewAngle") if node.get("viewAngle") is not None else 30)
    except (TypeError, ValueError):
        angle = 30.0
    if not math.isfinite(angle) or angle <= 0:
        angle = 30.0
    return {
        "position": position,
        "focalPoint": focal,
        "viewUp": view_up,
        "viewAngle": angle,
    }


def camera_pose_from_ops(ops: Sequence[Dict[str, Any]]) -> Optional[CameraPose]:
    """Fold put/patch ops for cam1 into one RAS pose (OHIF cameraPoseFromOps)."""
    pose: Optional[CameraPose] = None
    for op in ops:
        if not _is_cam1_op(op):
            continue
        kind = str(op.get("op") or "").strip().lower()
        if kind == "put":
            next_pose = _pose_from_node(op.get("node"))
            if next_pose:
                pose = next_pose
            continue
        if kind != "patch" or pose is None:
            continue
        path = _norm_path(op.get("path"))
        if path == "position":
            v = _as_vec3(op.get("value"))
            if v:
                pose = {**pose, "position": v}
        elif path == "focalPoint":
            v = _as_vec3(op.get("value"))
            if v:
                pose = {**pose, "focalPoint": v}
        elif path == "viewUp":
            v = _as_vec3(op.get("value"))
            if v:
                pose = {**pose, "viewUp": v}
        elif path == "viewAngle":
            try:
                angle = float(op.get("value"))
            except (TypeError, ValueError):
                continue
            if math.isfinite(angle) and angle > 0:
                pose = {**pose, "viewAngle": angle}
    return pose


def _ira_slice_layout(op_id: str) -> str:
    text = str(op_id or "").strip()
    if text.lower().startswith(IRA_SLICE_PREFIX) and "-" in text:
        return text.split("-", 1)[1]
    return ""


def _is_ira_slice_op(op: Dict[str, Any]) -> bool:
    op_id = str(op.get("id") or "").strip()
    if _ira_slice_layout(op_id):
        return True
    node = op.get("node")
    if isinstance(node, dict):
        if str(node.get("type") or "") == "view" and str(node.get("kind") or "") == "slice":
            return True
    return False


def slice_intents_from_ops(ops: Sequence[Dict[str, Any]]) -> Dict[str, SliceIntent]:
    """Fold put/patch for iraSlice-* into per-layout intents."""
    intents: Dict[str, SliceIntent] = {}
    for op in ops:
        if not _is_ira_slice_op(op):
            continue
        op_id = str(op.get("id") or "").strip()
        layout = _ira_slice_layout(op_id)
        kind = str(op.get("op") or "").strip().lower()
        node = op.get("node") if isinstance(op.get("node"), dict) else {}
        if not layout and isinstance(node, dict):
            layout = str(node.get("layoutName") or node.get("name") or "").strip()
        if not layout:
            continue
        current = dict(intents.get(layout) or {"layoutName": layout})
        if kind == "put" and isinstance(node, dict):
            m = node.get("sliceToRAS")
            if isinstance(m, list) and len(m) >= 16:
                current["sliceToRAS"] = [float(x) for x in m[:16]]
            fov = node.get("fieldOfView")
            vec = _as_vec3(fov)
            if vec and vec[0] > 0 and vec[1] > 0:
                current["fieldOfView"] = vec
            current["layoutName"] = layout
            intents[layout] = current  # type: ignore[assignment]
            continue
        if kind != "patch":
            continue
        path = _norm_path(op.get("path"))
        if path == "sliceToRAS":
            m = op.get("value")
            if isinstance(m, list) and len(m) >= 16:
                current["sliceToRAS"] = [float(x) for x in m[:16]]
        elif path == "fieldOfView":
            vec = _as_vec3(op.get("value"))
            if vec and vec[0] > 0 and vec[1] > 0:
                current["fieldOfView"] = vec
        current["layoutName"] = layout
        intents[layout] = current  # type: ignore[assignment]
    return intents


def is_stack_op(op: Dict[str, Any]) -> bool:
    return str(op.get("op") or "").strip().lower() in STACK_OPS


def stack_gesture_from_ops(ops: Sequence[Dict[str, Any]]) -> StackGesture:
    """Aggregate HandsHover scroll/zoom/pan/activateViewport ops."""
    gesture: StackGesture = {
        "scroll_delta": 0,
        "zoom_factor": 1.0,
        "pan_dx": 0.0,
        "pan_dy": 0.0,
        "activate_delta": 0,
        "viewport_id": "",
    }
    for op in ops:
        kind = str(op.get("op") or "").strip().lower()
        if kind not in STACK_OPS:
            continue
        vid = str(op.get("id") or "").strip()
        if vid and vid.lower() != "stack" and not gesture.get("viewport_id"):
            gesture["viewport_id"] = vid
        if kind == "scroll":
            try:
                d = int(float(op.get("delta")))
            except (TypeError, ValueError):
                continue
            if d:
                gesture["scroll_delta"] = int(gesture.get("scroll_delta") or 0) + d
        elif kind == "zoom":
            try:
                f = float(op.get("factor"))
            except (TypeError, ValueError):
                continue
            if math.isfinite(f) and f > 0:
                gesture["zoom_factor"] = float(gesture.get("zoom_factor") or 1.0) * f
        elif kind == "pan":
            try:
                dx = float(op.get("dx") or 0)
                dy = float(op.get("dy") or 0)
            except (TypeError, ValueError):
                continue
            if math.isfinite(dx) or math.isfinite(dy):
                gesture["pan_dx"] = float(gesture.get("pan_dx") or 0) + (
                    dx if math.isfinite(dx) else 0
                )
                gesture["pan_dy"] = float(gesture.get("pan_dy") or 0) + (
                    dy if math.isfinite(dy) else 0
                )
        elif kind == "activateviewport":
            try:
                d = int(float(op.get("delta")))
            except (TypeError, ValueError):
                continue
            if d:
                gesture["activate_delta"] = d
    return gesture


def vol1_patches_from_ops(ops: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Collect vol1 opacity / window / level style patches."""
    out: Dict[str, Any] = {}
    for op in ops:
        if str(op.get("id") or "").strip() != HUB_VOL_NODE_ID:
            node = op.get("node")
            if not (
                isinstance(node, dict) and str(node.get("type") or "") == "volume"
            ):
                continue
        kind = str(op.get("op") or "").strip().lower()
        if kind == "put":
            node = op.get("node") if isinstance(op.get("node"), dict) else {}
            for key in ("opacity", "window", "level", "shift", "preset"):
                if key in node:
                    out[key] = node.get(key)
            continue
        if kind != "patch":
            continue
        path = _norm_path(op.get("path"))
        if path in (
            "opacity",
            "window",
            "level",
            "shift",
            "preset",
            "cropEnabled",
            "roiVisible",
        ):
            out[path] = op.get("value")
    return out


def seg1_patches_from_ops(ops: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Collect seg1 labelsVisible / opacity / segments patches."""
    out: Dict[str, Any] = {}
    for op in ops:
        op_id = str(op.get("id") or "").strip()
        node = op.get("node") if isinstance(op.get("node"), dict) else None
        is_seg = op_id == HUB_SEG_NODE_ID or (
            isinstance(node, dict) and str(node.get("type") or "") == "segmentation"
        )
        if not is_seg:
            continue
        kind = str(op.get("op") or "").strip().lower()
        if kind == "put" and isinstance(node, dict):
            for key in ("labelsVisible", "opacity", "visible", "segments"):
                if key in node:
                    out[key] = node.get(key)
            continue
        if kind != "patch":
            continue
        path = _norm_path(op.get("path"))
        if path in ("labelsVisible", "opacity", "visible", "segments"):
            out[path] = op.get("value")
    return out


# ── MRML apply (requires Slicer; call on main thread) ─────────────────────────


def _active_camera_node():
    import slicer

    lm = slicer.app.layoutManager()
    if lm is None:
        return None
    view = lm.threeDWidget(0).threeDView() if lm.threeDWidget(0) else None
    if view is None:
        return None
    return view.cameraNode()


def _apply_camera_pose(pose: CameraPose) -> bool:
    cam = _active_camera_node()
    if cam is None:
        LOGGER.debug("scene-ops cam1: no 3D camera node")
        return False
    cam.SetPosition(*pose["position"])
    cam.SetFocalPoint(*pose["focalPoint"])
    cam.SetViewUp(*pose["viewUp"])
    try:
        cam.SetViewAngle(float(pose["viewAngle"]))
    except Exception:
        pass
    cam.ResetClippingRange()
    return True


def _slice_node(layout_name: str):
    import slicer

    name = str(layout_name or "").strip()
    if not name:
        return None
    # Standard layout names: Red, Yellow, Green
    node = slicer.mrmlScene.GetNodeByID(f"vtkMRMLSliceNode{name}")
    if node is not None:
        return node
    nodes = slicer.util.getNodesByClass("vtkMRMLSliceNode")
    for n in nodes:
        if str(n.GetLayoutName() or "") == name or str(n.GetName() or "") == name:
            return n
    return None


def _apply_slice_intent(intent: SliceIntent) -> bool:
    import vtk

    layout = str(intent.get("layoutName") or "").strip()
    node = _slice_node(layout)
    if node is None:
        LOGGER.debug("scene-ops slice: no slice node for %s", layout)
        return False
    matrix_vals = intent.get("sliceToRAS")
    if isinstance(matrix_vals, list) and len(matrix_vals) >= 16:
        m = vtk.vtkMatrix4x4()
        for r in range(4):
            for c in range(4):
                m.SetElement(r, c, float(matrix_vals[r * 4 + c]))
        node.GetSliceToRAS().DeepCopy(m)
        node.UpdateMatrices()
    fov = intent.get("fieldOfView")
    if fov and fov[0] > 0 and fov[1] > 0:
        try:
            node.SetFieldOfView(float(fov[0]), float(fov[1]), float(fov[2] or 1.0))
        except Exception as exc:
            LOGGER.debug("scene-ops FOV failed: %s", exc)
    node.Modified()
    return True


def _primary_volume_node(connection: Any):
    import slicer

    ids = []
    if connection is not None and hasattr(connection, "get_loaded_node_ids"):
        ids = list(connection.get_loaded_node_ids() or [])
    for node_id in ids:
        node = slicer.mrmlScene.GetNodeByID(node_id)
        if node is not None and node.IsA("vtkMRMLScalarVolumeNode"):
            return node
    volumes = slicer.util.getNodesByClass("vtkMRMLScalarVolumeNode")
    return volumes[0] if volumes else None


def _apply_vol1_patches(connection: Any, patches: Dict[str, Any]) -> bool:
    if not patches:
        return False
    volume = _primary_volume_node(connection)
    if volume is None:
        return False
    display = volume.GetDisplayNode()
    applied = False
    if display is not None:
        if "window" in patches and "level" in patches:
            try:
                display.SetAutoWindowLevel(0)
                display.SetWindow(float(patches["window"]))
                display.SetLevel(float(patches["level"]))
                applied = True
            except Exception as exc:
                LOGGER.debug("scene-ops vol1 W/L failed: %s", exc)
        if "opacity" in patches:
            try:
                display.SetOpacity(float(patches["opacity"]))
                applied = True
            except Exception as exc:
                LOGGER.debug("scene-ops vol1 opacity failed: %s", exc)
    # Volume rendering opacity when a VR display exists
    if "opacity" in patches:
        try:
            import slicer

            vr_logic = slicer.modules.volumerendering.logic()
            if vr_logic is not None:
                vr_display = vr_logic.GetFirstVolumeRenderingDisplayNode(volume)
                if vr_display is not None:
                    vr_display.SetVisibility(True)
                    applied = True
        except Exception:
            pass
    return applied


def _first_segmentation_node(connection: Any):
    import slicer

    ids = []
    if connection is not None and hasattr(connection, "get_loaded_node_ids"):
        ids = list(connection.get_loaded_node_ids() or [])
    for node_id in ids:
        node = slicer.mrmlScene.GetNodeByID(node_id)
        if node is not None and node.IsA("vtkMRMLSegmentationNode"):
            return node
    segs = slicer.util.getNodesByClass("vtkMRMLSegmentationNode")
    return segs[0] if segs else None


def _apply_seg1_patches(connection: Any, patches: Dict[str, Any]) -> bool:
    if not patches:
        return False
    seg = _first_segmentation_node(connection)
    if seg is None:
        return False
    display = seg.GetDisplayNode()
    applied = False
    if display is None:
        return False
    if "labelsVisible" in patches:
        try:
            display.SetVisibility2DFill(bool(patches["labelsVisible"]))
            display.SetVisibility2DOutline(bool(patches["labelsVisible"]))
            applied = True
        except Exception as exc:
            LOGGER.debug("scene-ops seg1 labelsVisible failed: %s", exc)
    if "opacity" in patches:
        try:
            op = float(patches["opacity"])
            display.SetOpacity(op)
            display.SetOpacity2DFill(op)
            applied = True
        except Exception as exc:
            LOGGER.debug("scene-ops seg1 opacity failed: %s", exc)
    if "visible" in patches:
        try:
            display.SetVisibility(bool(patches["visible"]))
            applied = True
        except Exception as exc:
            LOGGER.debug("scene-ops seg1 visible failed: %s", exc)
    segments = patches.get("segments")
    if isinstance(segments, list):
        try:
            for entry in segments:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name") or entry.get("id") or "").strip()
                if not name:
                    continue
                visible = entry.get("visible")
                if visible is None:
                    continue
                # Match by segment name in segmentation
                segmentation = seg.GetSegmentation()
                if segmentation is None:
                    continue
                for i in range(segmentation.GetNumberOfSegments()):
                    sid = segmentation.GetNthSegmentID(i)
                    segment = segmentation.GetSegment(sid)
                    if segment is None:
                        continue
                    if str(segment.GetName() or "") != name and sid != name:
                        continue
                    display.SetSegmentVisibility(sid, bool(visible))
                    if "opacity" in entry:
                        try:
                            display.SetSegmentOpacity3D(
                                sid, float(entry["opacity"])
                            )
                        except Exception:
                            pass
                    applied = True
                    break
        except Exception as exc:
            LOGGER.debug("scene-ops seg1 segments failed: %s", exc)
    return applied


def _layout_names() -> List[str]:
    return ["Red", "Yellow", "Green"]


def _resolve_stack_slice(viewport_id: str):
    vid = str(viewport_id or "").strip()
    if vid:
        # HandsHover may send OHIF viewport ids; map common names.
        lower = vid.lower()
        for name in _layout_names():
            if name.lower() in lower or lower == name.lower():
                node = _slice_node(name)
                if node is not None:
                    return node, name
    node = _slice_node("Red")
    return node, "Red"


def _apply_stack_gesture(gesture: StackGesture) -> bool:
    import slicer

    applied = False
    scroll = int(gesture.get("scroll_delta") or 0)
    zoom = float(gesture.get("zoom_factor") or 1.0)
    pan_dx = float(gesture.get("pan_dx") or 0.0)
    pan_dy = float(gesture.get("pan_dy") or 0.0)
    activate = int(gesture.get("activate_delta") or 0)
    node, layout = _resolve_stack_slice(str(gesture.get("viewport_id") or ""))

    if activate:
        names = _layout_names()
        try:
            idx = names.index(layout)
        except ValueError:
            idx = 0
        next_name = names[(idx + activate) % len(names)]
        # Focus the corresponding slice view if layout manager exists.
        try:
            lm = slicer.app.layoutManager()
            if lm is not None:
                sw = lm.sliceWidget(next_name)
                if sw is not None:
                    sw.setActive(True)
                    applied = True
                    node = _slice_node(next_name)
                    layout = next_name
        except Exception as exc:
            LOGGER.debug("scene-ops activateViewport failed: %s", exc)

    if node is None:
        return applied

    if scroll:
        try:
            logic = slicer.app.applicationLogic().GetSliceLogic(node)
            if logic is not None:
                logic.StartSliceOffsetInteraction()
                logic.SetSliceOffset(logic.GetSliceOffset() + float(scroll))
                logic.EndSliceOffsetInteraction()
                applied = True
            else:
                # Fallback: jump by offsetting through SliceNode
                node.JumpSliceByOffsetting(float(scroll))
                applied = True
        except Exception as exc:
            LOGGER.debug("scene-ops scroll failed: %s", exc)

    if math.isfinite(zoom) and zoom > 0 and abs(zoom - 1.0) > 1e-6:
        try:
            fov = [0.0, 0.0, 0.0]
            node.GetFieldOfView(fov)
            # factor > 1 → zoom in → smaller FOV
            node.SetFieldOfView(fov[0] / zoom, fov[1] / zoom, fov[2])
            applied = True
        except Exception as exc:
            LOGGER.debug("scene-ops zoom failed: %s", exc)

    if pan_dx or pan_dy:
        try:
            # Approximate pan in slice XY mm using a fraction of FOV.
            fov = [0.0, 0.0, 0.0]
            node.GetFieldOfView(fov)
            # RAS xyz from XYToRAS of shifted center
            xy_to_ras = node.GetXYToRAS()
            dims = node.GetDimensions()
            cx = float(dims[0]) * 0.5
            cy = float(dims[1]) * 0.5
            # Gesture dx/dy are normalized; scale like OHIF (~hand travel).
            scale = 0.25
            new_xy = [
                cx - pan_dx * dims[0] * scale,
                cy + pan_dy * dims[1] * scale,
                0.0,
            ]
            ras = xy_to_ras.MultiplyPoint([new_xy[0], new_xy[1], new_xy[2], 1.0])
            node.JumpSliceByCentering(ras[0], ras[1], ras[2])
            applied = True
        except Exception as exc:
            LOGGER.debug("scene-ops pan failed: %s", exc)

    return applied


def apply_scene_update_ops(connection: Any, ops: Sequence[Dict[str, Any]]) -> int:
    """Apply parsed scene ops to MRML. Returns count of successful apply groups.

    Must run on the Slicer main thread.
    """
    if not ops:
        return 0
    applied = 0

    pose = camera_pose_from_ops(ops)
    if pose and _apply_camera_pose(pose):
        applied += 1
        LOGGER.info(
            "scene-ops cam1 applied viewAngle=%.1f", pose.get("viewAngle") or 0
        )

    for layout, intent in slice_intents_from_ops(ops).items():
        if _apply_slice_intent(intent):
            applied += 1
            LOGGER.info("scene-ops slice applied layout=%s", layout)

    vol_patches = vol1_patches_from_ops(ops)
    if vol_patches and _apply_vol1_patches(connection, vol_patches):
        applied += 1
        LOGGER.info("scene-ops vol1 applied keys=%s", sorted(vol_patches.keys()))

    seg_patches = seg1_patches_from_ops(ops)
    if seg_patches and _apply_seg1_patches(connection, seg_patches):
        applied += 1
        LOGGER.info("scene-ops seg1 applied keys=%s", sorted(seg_patches.keys()))

    stack_ops = [op for op in ops if is_stack_op(op)]
    if stack_ops:
        gesture = stack_gesture_from_ops(stack_ops)
        if _apply_stack_gesture(gesture):
            applied += 1
            LOGGER.info(
                "scene-ops stack applied scroll=%s zoom=%s pan=(%s,%s) activate=%s",
                gesture.get("scroll_delta"),
                gesture.get("zoom_factor"),
                gesture.get("pan_dx"),
                gesture.get("pan_dy"),
                gesture.get("activate_delta"),
            )

    ignored = 0
    for op in ops:
        kind = str(op.get("op") or "").strip().lower()
        op_id = str(op.get("id") or "").strip()
        if kind == "cmd":
            ignored += 1
            continue
        if (
            _is_cam1_op(op)
            or _is_ira_slice_op(op)
            or op_id in (HUB_VOL_NODE_ID, HUB_SEG_NODE_ID)
            or is_stack_op(op)
        ):
            continue
        ignored += 1
    if ignored:
        LOGGER.debug("scene-ops ignored %d unsupported op(s)", ignored)

    return applied
