#!/usr/bin/env python3
"""Offline asserts for spa-clients.zip allowlist install into hub/."""

from __future__ import annotations

import io
import sys
import tempfile
import zipfile
from pathlib import Path

_PYTHON_ROOT = Path(__file__).resolve().parent
if str(_PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(_PYTHON_ROOT))

from common.local_hub import bootstrap_hubinterface_paths  # noqa: E402


def _write_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def main() -> int:
    bootstrap_hubinterface_paths()
    from install_spa_zip import install_spa_clients_from_zip

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        hub = tmp_path / "hub"
        hub.mkdir()
        # Pre-existing hub Python must survive install.
        (hub / "hub.py").write_text("# hub\n", encoding="utf-8")
        (hub / "Lib").mkdir()
        (hub / "Lib" / "state.py").write_text("# state\n", encoding="utf-8")

        zip_path = tmp_path / "spa-clients.zip"
        zip_path.write_bytes(
            _write_zip(
                {
                    "worklist-client/index.html": b"<html></html>",
                    "worklist-client/app.js": b"console.log(1)",
                    "worklist-client/tools/build_x.py": b"print(1)\n",
                    "OHIF-client/index.html": b"<html>ohif</html>",
                    "OHIF-client/assets/manifest.webapp": b"{}",
                    "OHIF-client/customizations/x.jsonc": b"{}",
                    "not-a-spa/index.html": b"nope",
                }
            )
        )

        try:
            install_spa_clients_from_zip(zip_path, hub)
            raise AssertionError("expected reject of unexpected top-level SPA folder")
        except RuntimeError as exc:
            assert "not an allowed SPA folder" in str(exc), exc

        zip_path.write_bytes(
            _write_zip(
                {
                    "worklist-client/index.html": b"<html></html>",
                    "worklist-client/app.js": b"console.log(1)",
                    "worklist-client/tools/build_x.py": b"print(1)\n",
                    "OHIF-client/index.html": b"<html>ohif</html>",
                    "OHIF-client/assets/manifest.webapp": b"{}",
                    "OHIF-client/customizations/x.jsonc": b"{}",
                }
            )
        )
        installed = install_spa_clients_from_zip(zip_path, hub)
        assert installed == ["OHIF-client", "worklist-client"], installed
        assert (hub / "worklist-client" / "index.html").is_file()
        assert (hub / "OHIF-client" / "assets" / "manifest.webapp").is_file()
        assert (hub / "OHIF-client" / "customizations" / "x.jsonc").is_file()
        # Denied scripts are skipped, not installed.
        assert not (hub / "worklist-client" / "tools" / "build_x.py").exists()
        # Hub Python untouched.
        assert (hub / "hub.py").read_text(encoding="utf-8") == "# hub\n"
        assert (hub / "Lib" / "state.py").read_text(encoding="utf-8") == "# state\n"

    print("test_install_spa_zip: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
