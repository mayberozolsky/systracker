"""Stdlib-only GitHub Release auto-update checker and verified self-updater for systracker."""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import webbrowser
import zipfile

APP_VERSION = "1.3.1"
REPO = "mayberozolsky/systracker"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
ALLOWED_PREFIX = f"https://github.com/{REPO}/releases/download/"
_HEADERS = {
    "User-Agent": f"systracker/{APP_VERSION}",
    "Accept": "application/vnd.github+json",
}


def parse_version(v: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(v or "").lstrip("vV"))]
    return tuple(nums) if nums else (0,)


def detect_install_mode() -> str:
    """Return 'setup' (Inno Setup), 'portable' (frozen zip), or 'source' (Python script)."""
    if getattr(sys, "frozen", False):
        app_dir = os.path.dirname(os.path.abspath(sys.executable))
        try:
            if any(f.lower().startswith("unins") and f.lower().endswith(".exe")
                   for f in os.listdir(app_dir)):
                return "setup"
        except Exception:
            pass
        return "portable"
    return "source"


def check_for_update(timeout=6.0) -> tuple[dict | None, str | None]:
    """Query GitHub latest release. Returns (info_dict, None) or (None, error_msg)."""
    try:
        req = urllib.request.Request(LATEST_API, headers=_HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
        tag = str(data.get("tag_name") or "").strip()
        if not tag:
            return None, "Release tag missing in GitHub response"
        assets = {
            a["name"]: a["browser_download_url"]
            for a in data.get("assets", [])
            if isinstance(a, dict) and a.get("name") and a.get("browser_download_url")
        }
        info = {
            "version": tag.lstrip("vV"),
            "tag": tag,
            "url": data.get("html_url") or f"https://github.com/{REPO}/releases/latest",
            "notes": (data.get("body") or "").strip(),
            "assets": assets,
            "has_update": parse_version(tag) > parse_version(APP_VERSION),
        }
        return info, None
    except Exception as e:
        return None, str(e)


def fetch_sha256_map(sums_url: str, timeout=10.0) -> dict[str, str]:
    """Download and parse SHA256SUMS.txt from the official GitHub release."""
    if not sums_url.startswith(ALLOWED_PREFIX):
        raise ValueError("Refusing untrusted checksum URL")
    req = urllib.request.Request(sums_url, headers={"User-Agent": _HEADERS["User-Agent"]})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        text = resp.read().decode("utf-8", errors="replace")
    out = {}
    for line in text.splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]{64})\s+(.+?)\s*$", line)
        if m:
            out[m.group(2).strip()] = m.group(1).lower()
    return out


def download_and_verify(url: str, dest_path: str, expected_sha256: str | None = None,
                        on_progress=None, timeout=30.0) -> str:
    """Stream a GitHub release asset to disk and verify its SHA-256 digest."""
    if not url.startswith(ALLOWED_PREFIX):
        raise ValueError("Refusing untrusted download URL")
    req = urllib.request.Request(url, headers={"User-Agent": _HEADERS["User-Agent"]})
    sha = hashlib.sha256()
    downloaded = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            with open(dest_path, "wb") as f:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    sha.update(chunk)
                    downloaded += len(chunk)
                    if on_progress:
                        on_progress(downloaded, total)
    except Exception:
        if os.path.exists(dest_path):
            try:
                os.remove(dest_path)
            except Exception:
                pass
        raise

    digest = sha.hexdigest().lower()
    if expected_sha256 and digest != expected_sha256.lower():
        try:
            os.remove(dest_path)
        except Exception:
            pass
        raise ValueError("SHA-256 checksum mismatch — download aborted")
    return digest


def _safe_extract_zip(zip_path: str, dest_dir: str) -> None:
    root = os.path.abspath(dest_dir)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            target = os.path.abspath(os.path.join(root, member.filename))
            if not (target == root or target.startswith(root + os.sep)):
                raise ValueError(f"Unsafe path in zip archive: {member.filename}")
        zf.extractall(root)


def _find_extracted_root(staging_dir: str) -> str:
    if os.path.isfile(os.path.join(staging_dir, "systracker.exe")):
        return staging_dir
    for name in os.listdir(staging_dir):
        sub = os.path.join(staging_dir, name)
        if os.path.isdir(sub) and os.path.isfile(os.path.join(sub, "systracker.exe")):
            return sub
    raise FileNotFoundError("systracker.exe not found inside portable archive")


def apply_update(release_info: dict, on_status=None, on_progress=None) -> tuple[bool, str, bool]:
    """Download, verify, and apply a release update.

    Returns (ok, message, should_exit_app).
    """
    def status(msg):
        if on_status:
            on_status(msg)

    mode = detect_install_mode()
    assets = release_info.get("assets") or {}

    try:
        sha_map = {}
        if "SHA256SUMS.txt" in assets:
            status("Fetching SHA-256 checksums...")
            sha_map = fetch_sha256_map(assets["SHA256SUMS.txt"])

        if mode == "setup":
            name = next((n for n in assets if n.endswith("-setup.exe")), None)
            if not name:
                webbrowser.open(release_info["url"])
                return True, "No installer asset found; opened Release page.", False
            expected = sha_map.get(name) if sha_map else None
            if sha_map and not expected:
                return False, f"{name} is missing from SHA256SUMS.txt", False
            dest = os.path.join(tempfile.gettempdir(), name)
            status(f"Downloading {name}...")
            download_and_verify(assets[name], dest, expected, on_progress=on_progress)
            status("Verified SHA-256. Launching installer...")
            subprocess.Popen([dest, "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"])
            return True, "Installer launched — closing systracker to update.", True

        if mode == "portable":
            name = next((n for n in assets if n.endswith("-portable-win64.zip")), None)
            if not name:
                webbrowser.open(release_info["url"])
                return True, "No portable ZIP found; opened Release page.", False
            expected = sha_map.get(name) if sha_map else None
            if sha_map and not expected:
                return False, f"{name} is missing from SHA256SUMS.txt", False
            tmp_dir = tempfile.mkdtemp(prefix="systracker_upd_")
            zip_path = os.path.join(tmp_dir, name)
            stage_dir = os.path.join(tmp_dir, "stage")
            os.makedirs(stage_dir, exist_ok=True)
            status(f"Downloading {name}...")
            download_and_verify(assets[name], zip_path, expected, on_progress=on_progress)
            status("Verified SHA-256. Extracting update...")
            _safe_extract_zip(zip_path, stage_dir)
            src_dir = _find_extracted_root(stage_dir)
            app_dir = os.path.dirname(os.path.abspath(sys.executable))
            pid = os.getpid()
            helper = os.path.join(tempfile.gettempdir(), f"systracker_apply_{pid}.cmd")
            script = (
                "@echo off\r\n"
                "setlocal\r\n"
                ":wait\r\n"
                f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul\r\n'
                "if not errorlevel 1 (\r\n"
                "  ping 127.0.0.1 -n 2 >nul\r\n"
                "  goto wait\r\n"
                ")\r\n"
                f'robocopy "{src_dir}" "{app_dir}" /E /R:5 /W:1 >nul\r\n'
                f'start "" "{os.path.join(app_dir, "systracker.exe")}"\r\n'
                f'rmdir /s /q "{tmp_dir}" 2>nul\r\n'
                'del /f /q "%~f0" 2>nul\r\n'
            )
            with open(helper, "w", encoding="utf-8") as f:
                f.write(script)
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            subprocess.Popen(["cmd.exe", "/c", helper], creationflags=flags)
            status("Applying update and restarting...")
            return True, "Applying portable update — systracker will restart shortly.", True

        # Source mode: fast-forward git pull if inside a clean repo, else open release page.
        repo_dir = os.path.dirname(os.path.abspath(__file__))
        if os.path.isdir(os.path.join(repo_dir, ".git")):
            status("Updating repository via git pull...")
            res = subprocess.run(
                ["git", "pull", "--ff-only"],
                cwd=repo_dir,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                capture_output=True, text=True, timeout=20,
            )
            if res.returncode == 0:
                return True, "Updated via git pull! Restart systracker to use the new version.", False
        webbrowser.open(release_info["url"])
        return True, "Opened latest Release page in your browser.", False
    except Exception as e:
        return False, str(e), False
