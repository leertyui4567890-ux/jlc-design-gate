"""Cross-platform pipe-safe CLI bridge for EasyEDA / 嘉立创EDA专业版 (`lceda-pro` / `easyeda-pro`).

Handles:
- Automatic executable discovery across Windows (PATH, common install folders, Uninstall Registry),
  macOS (`/Applications/EasyEDA Pro.app`, `/Applications/JLCEDA Pro.app`), and Linux (`PATH`).
- Explicit UTF-8 pipe capture on Windows where GUI-subsystem `lceda-pro.exe` drops unredirected
  PowerShell stdout.
- Temporary `--code-file` JS execution so scripts never hit Windows ~32 KB command-line limits.
- Nested `format validate` envelope checking (`top.ok && top.value.ok`).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

WIN_CANDIDATE_PATHS = (
    r"D:\立创\lceda-pro\lceda-pro.exe",
    r"D:\lceda-pro\lceda-pro.exe",
    r"C:\Program Files\lceda-pro\lceda-pro.exe",
    r"C:\Program Files\easyeda-pro\easyeda-pro.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\lceda-pro\lceda-pro.exe"),
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\easyeda-pro\easyeda-pro.exe"),
)

MAC_CANDIDATE_PATHS = (
    "/Applications/JLCEDA Pro.app/Contents/MacOS/lceda-pro",
    "/Applications/EasyEDA Pro.app/Contents/MacOS/easyeda-pro",
)


class LcedaCliError(RuntimeError):
    """Raised when `lceda-pro` / `easyeda-pro` returns `ok: false` or invalid output."""


def resolve_executable(explicit: str | None = None) -> str:
    """Locate `lceda-pro` or `easyeda-pro` desktop client binary (v4.1.70+)."""
    for candidate in (explicit, os.environ.get("LCEDA_PRO_EXE"), os.environ.get("EASYEDA_PRO_EXE")):
        if candidate and Path(candidate).is_file():
            return str(Path(candidate))

    for bin_name in ("lceda-pro", "easyeda-pro"):
        found = shutil.which(bin_name)
        if found and Path(found).is_file():
            return str(Path(found))

    if sys.platform == "win32":
        for candidate in WIN_CANDIDATE_PATHS:
            if candidate and Path(candidate).is_file():
                return str(Path(candidate))

        import winreg

        uninstall_roots = (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        )
        for hive, subkey in uninstall_roots:
            try:
                with winreg.OpenKey(hive, subkey) as root:
                    for idx in range(winreg.QueryInfoKey(root)[0]):
                        try:
                            key_name = winreg.EnumKey(root, idx)
                            with winreg.OpenKey(root, key_name) as item:
                                disp, _ = winreg.QueryValueEx(item, "DisplayName")
                                if any(k in str(disp) for k in ("嘉立创EDA", "LCEDA", "EasyEDA")):
                                    loc, _ = winreg.QueryValueEx(item, "InstallLocation")
                                    for exe_name in ("lceda-pro.exe", "easyeda-pro.exe"):
                                        exe_path = Path(str(loc)) / exe_name
                                        if exe_path.is_file():
                                            return str(exe_path)
                        except OSError:
                            continue
            except OSError:
                continue
    elif sys.platform == "darwin":
        for candidate in MAC_CANDIDATE_PATHS:
            if Path(candidate).is_file():
                return candidate

    raise FileNotFoundError(
        "Could not locate `lceda-pro` or `easyeda-pro` desktop executable. "
        "Install EasyEDA / 嘉立创EDA专业版 v4.1.70+ or set LCEDA_PRO_EXE."
    )


class LcedaBridge:
    """High-level wrapper over `lceda-pro` native CLI commands."""

    def __init__(self, executable: str | None = None) -> None:
        self.executable = resolve_executable(executable)

    def run_raw(self, args: list[str], timeout_sec: float = 90.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.executable, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )

    def run_json(self, args: list[str], timeout_sec: float = 90.0) -> dict[str, Any]:
        proc = self.run_raw(args, timeout_sec=timeout_sec)
        out = proc.stdout.strip()
        if not out:
            raise LcedaCliError(f"Empty stdout from `{args}` (rc={proc.returncode}): {proc.stderr.strip()}")
        try:
            payload = json.loads(out)
        except json.JSONDecodeError as exc:
            raise LcedaCliError(f"Non-JSON response from `{args}`: {out[:400]}") from exc
        if not payload.get("ok"):
            raise LcedaCliError(f"CLI command `{args}` failed: {json.dumps(payload.get('error'), ensure_ascii=False)}")
        return payload

    def doctor(self) -> dict[str, Any]:
        return self.run_json(["doctor"])["value"]

    def list_sessions(self, alive_only: bool = False) -> list[dict[str, Any]]:
        sessions: list[dict[str, Any]] = self.run_json(["session", "list"])["value"]
        if alive_only:
            return [s for s in sessions if s.get("status") == "alive"]
        return sessions

    def open_session(self, project_path: str | None = None, headless: bool = True) -> dict[str, Any]:
        cmd = ["open", "--headless", "true" if headless else "false"]
        if project_path:
            p = Path(project_path)
            if p.is_dir():
                for pat in ("*.eprj3", "*.eprj2", "*.eprj", "*.epro2", "*.epro", "*.elib"):
                    hits = sorted(p.glob(pat))
                    if hits:
                        p = hits[0]
                        break
            cmd.extend(["--path", str(p).replace("\\", "/")])
        return self.run_json(cmd, timeout_sec=60.0)["value"]

    def close_session(self, session_id: str, destroy: bool = True) -> dict[str, Any]:
        cmd = ["session", "close", "--session", session_id]
        if destroy:
            cmd.extend(["--destroy", "true"])
        return self.run_json(cmd, timeout_sec=30.0)["value"]

    def invoke_js(
        self,
        session_id: str,
        js_code: str,
        args_obj: dict[str, Any] | None = None,
        timeout_ms: int = 60000,
    ) -> Any:
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
            tf.write(js_code)
            js_path = tf.name
        try:
            cmd = [
                "invoke",
                "--session",
                session_id,
                "--code-file",
                js_path,
                "--timeout",
                str(timeout_ms),
            ]
            if args_obj is not None:
                cmd.extend(["--args", json.dumps(args_obj, ensure_ascii=False)])
            return self.run_json(cmd, timeout_sec=max(timeout_ms / 1000.0 + 15.0, 30.0))["value"]
        finally:
            Path(js_path).unlink(missing_ok=True)

    def validate_format_file(self, file_path: str | Path, lenient: bool = False) -> dict[str, Any]:
        cmd = ["format", "validate", "--file", str(file_path).replace("\\", "/")]
        if lenient:
            cmd.append("--lenient")
        proc = self.run_raw(cmd, timeout_sec=30.0)
        payload = json.loads(proc.stdout.strip())
        val = payload.get("value", {})
        return {
            "cli_ok": bool(payload.get("ok")),
            "valid": bool(payload.get("ok") and val.get("ok")),
            "summary": val.get("summary"),
            "problems": val.get("problems", []),
        }
