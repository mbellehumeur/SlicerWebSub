"""Install spa-clients.zip into hub/ SPA folders only (never hub Python)."""

from __future__ import annotations

import os
import shutil
import tempfile
import zipfile
from pathlib import Path

# Keep in sync with hub/scripts/pack_spa_release_assets.py and hub/Lib/static_spa.py.
SPA_CLIENT_FOLDERS = frozenset(
    {
        "worklist-client",
        "reporting-client",
        "ihe-aira-client",
        "classroom-client",
        "hands-hover-client",
        "webxr-client",
        "slicerlive",
        "slicer-mirror",
        "slim",
        "OHIF-client",
        "website",
    }
)

ALLOWED_SUFFIXES = frozenset(
    {
        ".html",
        ".htm",
        ".js",
        ".mjs",
        ".cjs",
        ".css",
        ".json",
        ".svg",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        ".txt",
        ".md",
        ".wasm",
        ".bin",
        ".gz",
        ".br",
        ".xml",
        ".webmanifest",
    }
)

DENIED_SUFFIXES = frozenset(
    {
        ".py",
        ".pyc",
        ".pyo",
        ".pyw",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bat",
        ".cmd",
        ".sh",
        ".ps1",
        ".msi",
        ".com",
    }
)


def _is_allowed_static_file(path: Path) -> bool:
    name = path.name
    if name.startswith("."):
        return False
    suffix = path.suffix.lower()
    if suffix in DENIED_SUFFIXES:
        return False
    if suffix in ALLOWED_SUFFIXES:
        return True
    # Extensionless SPA router / asset files (e.g. some service-worker names).
    if suffix == "" and name not in {"Makefile", "Dockerfile", "CMakeLists.txt"}:
        return True
    return False


def _validate_and_collect_spa_trees(staging: Path) -> dict[str, list[Path]]:
    """Map allowlisted SPA folder name → relative file paths under that folder."""
    trees: dict[str, list[Path]] = {name: [] for name in SPA_CLIENT_FOLDERS}
    staging = staging.resolve()

    for root, dirnames, filenames in os.walk(staging):
        # Skip hidden dirs
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        root_path = Path(root)
        try:
            rel_root = root_path.relative_to(staging)
        except ValueError as exc:
            raise RuntimeError(f"SPA zip path escaped staging: {root_path}") from exc

        parts = rel_root.parts
        if not parts:
            # Files at zip root — reject any non-directory payload.
            for name in filenames:
                if name.startswith("."):
                    continue
                raise RuntimeError(
                    f"SPA zip has unexpected top-level file (not a SPA folder): {name}"
                )
            continue

        top = parts[0]
        if top not in SPA_CLIENT_FOLDERS:
            raise RuntimeError(
                f"SPA zip has unexpected top-level path (not an allowed SPA folder): {top}"
            )

        for name in filenames:
            if name.startswith("."):
                continue
            file_path = root_path / name
            rel_file = file_path.relative_to(staging)
            if not _is_allowed_static_file(file_path):
                raise RuntimeError(
                    f"SPA zip rejects non-static or executable file: {rel_file.as_posix()}"
                )
            trees[top].append(rel_file)

    return {k: v for k, v in trees.items() if v}


def _replace_spa_folder(hub: Path, folder: str, staging: Path, files: list[Path]) -> None:
    dest = hub / folder
    if dest.exists():
        shutil.rmtree(dest)
    for rel in files:
        src = staging / rel
        out = hub / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, out)


def install_spa_clients_from_zip(zip_path: str | Path, hub_dir: str | Path) -> list[str]:
    """Extract ZIP to a staging dir, allowlist SPA folders/static assets, install into hub/.

    Returns the list of SPA folder names that were installed.
    """
    from safe_zip import safe_extract_zip

    zip_path = Path(zip_path)
    hub = Path(hub_dir).resolve()
    if not zip_path.is_file():
        raise RuntimeError(f"SPA zip not found: {zip_path}")
    if not hub.is_dir():
        raise RuntimeError(f"Hub directory not found: {hub}")

    with tempfile.TemporaryDirectory(prefix="spa-clients-") as staging_str:
        staging = Path(staging_str)
        with zipfile.ZipFile(zip_path, "r") as zf:
            safe_extract_zip(zf, staging)
        trees = _validate_and_collect_spa_trees(staging)
        if not trees:
            raise RuntimeError("SPA zip contained no allowed SPA client folders")
        installed: list[str] = []
        for folder, files in sorted(trees.items()):
            _replace_spa_folder(hub, folder, staging, files)
            installed.append(folder)
        return installed
