"""Resolve a chosen destination without claiming access or completed delivery."""
from pathlib import Path, PureWindowsPath

from .model import require


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _absolute(value):
    return _text(value) and (Path(value).is_absolute() or PureWindowsPath(value).is_absolute())


def destination_missing(route):
    """Return unanswered location details; a generic label is not a folder."""
    if not isinstance(route, dict):
        return ["destination"]
    kind = {"upload": "chat", "folder": "computer", "drive": "cloud"}.get(route.get("kind"), route.get("kind"))
    if kind == "chat":
        return []
    if kind == "computer":
        path = route.get("path", route.get("label"))
        return [] if _absolute(path) else ["path"]
    if kind == "cloud":
        return (["provider"] if not _text(route.get("provider")) else []) + (
            ["folder"] if not _text(route.get("folder", route.get("resource_id"))) else [])
    return ["destination"]


def normalize_destination(route):
    missing = destination_missing(route)
    require(not missing, "Complete the destination details: " + ", ".join(missing))
    kind = {"upload": "chat", "folder": "computer", "drive": "cloud"}.get(route["kind"], route["kind"])
    if kind == "computer":
        return {"kind": kind, "path": route.get("path", route.get("label")).strip()}
    if kind == "cloud":
        return {"kind": kind, "provider": route["provider"].strip(),
                "folder": route.get("folder", route.get("resource_id")).strip()}
    return {"kind": kind}


def validate_delivered_location(destination, row):
    """Check route consistency. External access still needs actual host evidence."""
    expected_method = {"chat": "chat_attachment", "computer": "local_file", "cloud": "cloud_verified"}[destination["kind"]]
    require(row.get("method") == expected_method,
            "Delivery method differs from the user's chosen destination; agree a changed destination first")
    if destination["kind"] == "computer":
        locator = Path(row["locator"])
        chosen = Path(destination["path"])
        require(locator.is_absolute() and locator.resolve().is_relative_to(chosen.resolve()),
                "Delivered local file is outside the chosen folder")
        require(locator.is_file(), "The delivered local file does not exist")
        import hashlib
        require(hashlib.sha256(locator.read_bytes()).hexdigest() == row["sha256"],
                "Delivered local file differs from the prepared file")
    elif destination["kind"] == "cloud":
        require(row.get("provider") == destination["provider"] and row.get("folder") == destination["folder"],
                "Verified cloud delivery must identify the chosen provider and folder")
