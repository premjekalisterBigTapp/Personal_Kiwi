"""`open "..."`: a web link, a known folder, or an app from the Start menu.

Nothing here runs a command line or opens an arbitrary path: a name either
matches something on the fixed lists below, or it is refused.
"""

from __future__ import annotations

import json
import os
import subprocess

from freefall.open_links import instant_link, link_error


class OpenError(Exception):
    pass


FOLDERS = {
    "downloads": "shell:Downloads",
    "documents": "shell:Personal",
    "desktop": "shell:Desktop",
    "pictures": "shell:My Pictures",
    "music": "shell:My Music",
    "videos": "shell:My Video",
}

# Never launched by name: from a shell or the registry, a typo becomes damage.
BLOCKED = (
    "powershell", "command prompt", "terminal", "cmd", "registry", "regedit", "run",
    "wsl", "ubuntu", "debian", "git bash", "git cmd", "anaconda prompt", "miniconda prompt",
    "developer command", "uninstall",
)


def _blocked(name: str) -> bool:
    words = f" {name.casefold()} "
    return any(f" {b} " in words or (len(b) > 4 and b in words) for b in BLOCKED)


_apps: dict[str, str] | None = None


def start_apps() -> dict[str, str]:
    """Start menu apps: display name -> AppUserModelID."""
    global _apps
    if _apps is None:
        out = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        rows = json.loads(out.stdout.decode("utf-8-sig") or "[]")
        if isinstance(rows, dict):
            rows = [rows]
        _apps = {r["Name"]: r["AppID"] for r in rows if r.get("Name") and r.get("AppID")}
    return _apps


def find_app(name: str, apps: dict[str, str]) -> str | None:
    """The display name of the one app `name` means, or None."""
    want = name.casefold().strip().removesuffix(".exe")
    if not want:
        return None
    for display in apps:
        if display.casefold() == want:
            return display
    # "chrome" -> "Google Chrome", "excel" -> "Excel": whole words only.
    hits = [d for d in apps if f" {want} " in f" {d.casefold()} " and not _blocked(d)]
    return min(hits, key=len) if hits else None


def resolve(text: str, apps=start_apps) -> tuple[str, str]:
    """(what to hand to Windows, what to call it). Raises OpenError."""
    text = text.strip()
    link = instant_link(text)
    if link:
        if error := link_error(link):
            raise OpenError(error)
        return link, link
    if text.casefold() in FOLDERS:
        return FOLDERS[text.casefold()], text
    if _blocked(text):
        raise OpenError(f"bad_command: Kiwi does not open {text}")
    known = apps()
    display = find_app(text, known)
    if display is None or _blocked(display):
        raise OpenError("open_not_found")
    app_id = known[display]
    if app_id.lower().startswith(("http://", "https://")):
        return app_id, display
    return "shell:AppsFolder\\" + app_id, display


def launch(text: str) -> str:
    target, display = resolve(text)
    os.startfile(target)  # noqa: S606 - target comes from resolve() only
    return display
