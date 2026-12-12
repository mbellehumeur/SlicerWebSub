"""Image Display Client inbound event handlers (imagingstudy-open / close)."""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from hub_client import IMAGINGSTUDY_CLOSE, IMAGINGSTUDY_OPEN
from imaging_study_context import (
    extract_open_mode,
    extract_study_display_id,
    normalize_imaging_study_context,
    same_open_imaging_study_context,
)

if TYPE_CHECKING:
    from image_display_client_hub import ImageDisplayClientConnection

LOGGER = logging.getLogger("WebSubInterface.ImageDisplay")

_LOAD_PROGRESS_MINIMUM_SECONDS = 1.0


def _clear_hub_loaded_study(
    connection: "ImageDisplayClientConnection",
    *,
    node_ids: Optional[List[str]] = None,
    temp_dir: Optional[str] = None,
    clear_connection_state: bool = True,
    reset_viewports: bool = True,
) -> None:
    from image_display_client_load import clear_loaded_study

    ids = (
        list(node_ids)
        if node_ids is not None
        else connection.get_loaded_node_ids()
    )
    temp = (
        str(temp_dir).strip()
        if temp_dir is not None
        else connection.get_temp_dir()
    )
    clear_loaded_study(ids, temp, reset_viewports=reset_viewports)
    if clear_connection_state:
        connection.clear_load_state()


def _discard_unused_load_result(result: Dict[str, Any]) -> None:
    """Remove nodes/temp from a load we are not applying; leave other scene content."""
    from image_display_client_load import clear_loaded_study

    clear_loaded_study(
        result.get("loaded_node_ids") or [],
        str(result.get("temp_dir") or "").strip(),
        reset_viewports=False,
    )


def _reshow_previous_study(prev_ids: List[str]) -> None:
    if not prev_ids:
        return
    from image_display_client_load import show_loaded_volumes_in_viewports

    show_loaded_volumes_in_viewports(prev_ids)


def _confirm_discard_modified_study() -> bool:
    import slicer

    return bool(
        slicer.util.confirmYesNoDisplay(
            "This study has unsaved changes in the scene.\n\n"
            "Discard those changes?",
            windowTitle="Image Display",
        )
    )


def _confirm_clear_if_modified(
    connection: "ImageDisplayClientConnection",
) -> bool:
    """Return True if clearing may proceed (not modified, or user accepts)."""
    if not connection.get_loaded_node_ids():
        return True
    if not connection.hub_loaded_nodes_modified():
        return True
    LOGGER.info(
        "Image Display prompting before discarding modified hub-loaded study"
    )
    return _confirm_discard_modified_study()


def _is_stale_open_load(
    connection: "ImageDisplayClientConnection", load_generation: int
) -> bool:
    return load_generation != connection.get_open_load_generation()


def _show_load_progress(study_id: str) -> Any:
    """Indeterminate busy dialog for imagingstudy-open (no cancel)."""
    import slicer

    label = f"Loading study {study_id}…" if study_id else "Loading study…"
    progress = slicer.util.createProgressDialog(
        parent=None,
        windowTitle="Image Display",
        labelText=label,
        maximum=0,
    )
    try:
        progress.setCancelButton(None)
    except Exception:
        try:
            progress.setCancelButtonText("")
            progress.setCancelEnabled(False)
        except Exception:
            pass
    try:
        progress.show()
        slicer.app.processEvents()
    except Exception:
        pass
    return progress


def _hold_progress_minimum(
    started_at: float,
    minimum_seconds: float = _LOAD_PROGRESS_MINIMUM_SECONDS,
) -> None:
    """Keep the UI responsive until the minimum dialog duration elapses."""
    import slicer

    while time.monotonic() - started_at < minimum_seconds:
        try:
            slicer.app.processEvents()
        except Exception:
            break
        remaining = minimum_seconds - (time.monotonic() - started_at)
        if remaining <= 0:
            break
        time.sleep(min(0.05, remaining))


def _close_load_progress(progress: Any) -> None:
    if progress is None:
        return
    try:
        progress.close()
    except Exception:
        pass


def _load_succeeded(result: Dict[str, Any]) -> bool:
    status = str(result.get("load_status") or "").strip()
    if status == "error":
        return False
    return bool(result.get("loaded_node_ids") or [])


def _schedule_clear(
    connection: "ImageDisplayClientConnection",
    prior_state: Dict[str, Any],
) -> None:
    """Clear viewport for imagingstudy-close; confirm if nodes look modified."""

    def run_clear() -> None:
        if not _confirm_clear_if_modified(connection):
            LOGGER.info(
                "Image Display imagingstudy-close aborted: user kept modified study"
            )
            connection.restore_open_handler_state(prior_state)
            connection.notify_load_finished()
            return

        LOGGER.info("Image Display clearing viewport for imagingstudy-close")
        _clear_hub_loaded_study(connection)
        connection.notify_load_finished()

    connection.schedule_main_thread(run_clear, urgent=True)


def _schedule_load(
    connection: "ImageDisplayClientConnection",
    context: list,
    load_generation: int,
    prev_ids: List[str],
    prev_temp: str,
    prior_state: Dict[str, Any],
) -> None:
    def run_load() -> None:
        from image_display_client_load import load_imaging_study_open

        if _is_stale_open_load(connection, load_generation):
            LOGGER.info(
                "Image Display skipping stale imagingstudy-open load (generation %s)",
                load_generation,
            )
            return

        study_id = extract_study_display_id(context)
        progress: Optional[Any] = None
        started_at: Optional[float] = None
        try:
            try:
                progress = _show_load_progress(study_id)
                started_at = time.monotonic()
            except Exception as exc:
                LOGGER.warning(
                    "Image Display load progress dialog unavailable: %s", exc
                )
                progress = None
                started_at = None

            LOGGER.info(
                "Image Display imagingstudy-open load starting "
                "(generation %s; previous nodes kept until success)",
                load_generation,
            )

            result = load_imaging_study_open(context)
            # Close progress before confirm / apply so dialogs are usable.
            if started_at is not None:
                _hold_progress_minimum(started_at)
                started_at = None
            _close_load_progress(progress)
            progress = None

            if _is_stale_open_load(connection, load_generation):
                _discard_unused_load_result(result)
                LOGGER.info(
                    "Image Display discarded stale imagingstudy-open result "
                    "(generation %s)",
                    load_generation,
                )
                return

            if not _load_succeeded(result):
                LOGGER.warning(
                    "Image Display imagingstudy-open load failed; keeping previous study "
                    "(generation %s): %s",
                    load_generation,
                    str(result.get("error") or result.get("load_status") or ""),
                )
                _discard_unused_load_result(result)
                _reshow_previous_study(prev_ids)
                connection._record_loaded_node_mtimes()
                connection.restore_open_handler_state(prior_state)
                connection.notify_load_finished()
                return

            if prev_ids:
                if not _confirm_clear_if_modified(connection):
                    LOGGER.info(
                        "Image Display imagingstudy-open aborted: user kept previous study "
                        "(generation %s)",
                        load_generation,
                    )
                    _discard_unused_load_result(result)
                    _reshow_previous_study(prev_ids)
                    connection._record_loaded_node_mtimes()
                    connection.restore_open_handler_state(prior_state)
                    connection.notify_load_finished()
                    return

                LOGGER.info(
                    "Image Display clearing previous study after successful open "
                    "(generation %s, nodes=%s)",
                    load_generation,
                    len(prev_ids),
                )
                _clear_hub_loaded_study(
                    connection,
                    node_ids=prev_ids,
                    temp_dir=prev_temp,
                    clear_connection_state=True,
                    reset_viewports=False,
                )

            connection.apply_load_result(result)
            connection.notify_load_finished()
        finally:
            if started_at is not None:
                _hold_progress_minimum(started_at)
            _close_load_progress(progress)

    connection.schedule_main_thread(run_load)


def handle_imaging_study_open(
    connection: "ImageDisplayClientConnection",
    message: Dict[str, Any],
) -> Dict[str, Any]:
    context = normalize_imaging_study_context(message)
    event = message.get("event") or {}
    study_id = extract_study_display_id(context)
    open_mode = extract_open_mode(context)
    LOGGER.info(
        "Image Display imagingstudy-open id=%s topic=%s study=%s open_mode=%s",
        message.get("id"),
        event.get("hub.topic", ""),
        study_id or "(unknown)",
        open_mode or "(unspecified)",
    )
    previous = connection.get_last_open_context()
    if same_open_imaging_study_context(context, previous):
        LOGGER.info(
            "Image Display imagingstudy-open skipped: same study already open "
            "study=%s",
            study_id or "(unknown)",
        )
        return {
            "last_open_context": list(context),
            "last_event": IMAGINGSTUDY_OPEN,
            "open_study_id": study_id,
            "open_mode": open_mode,
        }
    # Context may be empty on the wire while this ID already loaded the study.
    prev_id = str(connection.get_open_study_id() or "").strip()
    if (
        not previous
        and study_id
        and prev_id
        and study_id == prev_id
    ):
        LOGGER.info(
            "Image Display imagingstudy-open skipped: same open_study_id "
            "already open study=%s",
            study_id,
        )
        return {
            "last_open_context": list(context),
            "last_event": IMAGINGSTUDY_OPEN,
            "open_study_id": study_id,
            "open_mode": open_mode,
        }
    prior_state = connection.snapshot_open_handler_state()
    prev_ids = connection.get_loaded_node_ids()
    prev_temp = connection.get_temp_dir()
    load_generation = connection.next_open_load_generation()
    _schedule_load(
        connection,
        list(context),
        load_generation,
        prev_ids,
        prev_temp,
        prior_state,
    )
    return {
        "last_open_context": list(context),
        "last_event": IMAGINGSTUDY_OPEN,
        "open_study_id": study_id,
        "open_mode": open_mode,
    }


def handle_imaging_study_close(
    connection: "ImageDisplayClientConnection",
    message: Dict[str, Any],
) -> Dict[str, Any]:
    event = message.get("event") or {}
    LOGGER.info(
        "Image Display imagingstudy-close id=%s topic=%s",
        message.get("id"),
        event.get("hub.topic", ""),
    )
    prior_state = connection.snapshot_open_handler_state()
    connection.next_open_load_generation()
    _schedule_clear(connection, prior_state)
    return {
        "last_open_context": [],
        "last_event": IMAGINGSTUDY_CLOSE,
        "open_study_id": "",
        "open_mode": "",
        "load_status": "",
        "load_error": "",
    }
