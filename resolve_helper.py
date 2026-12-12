"""Talks to DaVinci Resolve through its scripting API. Hunter runs this as a separate
process, so if Resolve's library misbehaves it can't take Hunter down with it.

    python resolve_helper.py status
    python resolve_helper.py paste '{"action": "bin"|"timeline", "files": [{"path":..., "seconds":..., "video": true}]}'

Prints one line of JSON. Needs DaVinci Resolve *Studio* with
Preferences > System > General > "External scripting using" set to Local.
(The free version doesn't let other apps control it.)
"""
from __future__ import annotations

import json
import math
import os
import sys
import time


# ------------------------------------------------------------------ connecting

def _candidates():
    if sys.platform == "win32":
        pd = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        api = os.path.join(pd, "Blackmagic Design", "DaVinci Resolve", "Support", "Developer", "Scripting")
        libs = [os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                             "Blackmagic Design", "DaVinci Resolve", "fusionscript.dll")]
    elif sys.platform == "darwin":
        api = "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting"
        libs = ["/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so",
                "/Applications/DaVinci Resolve Studio/DaVinci Resolve Studio.app/Contents/Libraries/Fusion/fusionscript.so"]
    else:
        api = "/opt/resolve/Developer/Scripting"
        libs = ["/opt/resolve/libs/Fusion/fusionscript.so"]
    api = os.environ.get("RESOLVE_SCRIPT_API", api)
    if os.environ.get("RESOLVE_SCRIPT_LIB"):
        libs.insert(0, os.environ["RESOLVE_SCRIPT_LIB"])
    return api, libs


def connect():
    api, libs = _candidates()
    lib = next((p for p in libs if os.path.exists(p)), None)
    if not lib:
        raise RuntimeError("DaVinci Resolve isn't installed in the usual place.")
    if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
        os.add_dll_directory(os.path.dirname(lib))
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.ExtensionFileLoader("fusionscript", lib)
    spec = importlib.util.spec_from_file_location("fusionscript", lib, loader=loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    resolve = mod.scriptapp("Resolve")
    if resolve is None:
        raise PermissionError("Resolve didn't let Hunter in. That needs DaVinci Resolve Studio with "
                              "Preferences > System > General > External scripting using: Local.")
    return resolve


# ------------------------------------------------------------------ helpers

def _walk(folder, out, limit=3000):
    for clip in folder.GetClipList() or []:
        if len(out) >= limit:
            return
        try:
            p = clip.GetClipProperty("File Path")
        except Exception:  # noqa: BLE001
            p = ""
        if p:
            out.append(p)
    for sub in folder.GetSubFolderList() or []:
        if len(out) >= limit:
            return
        _walk(sub, out, limit)


def tc_to_frames(tc: str, fps: float, drop: bool) -> int:
    tc = tc.replace(";", ":").replace(".", ":")
    h, m, s, f = (int(x) for x in tc.split(":"))
    nominal = int(round(fps))
    frames = ((h * 3600 + m * 60 + s) * nominal) + f
    if drop and nominal in (30, 60):
        d = 2 if nominal == 30 else 4
        total_min = h * 60 + m
        frames -= d * (total_min - total_min // 10)
    return frames


def _num(v, default=0.0):
    try:
        return float(str(v).split()[0])
    except (TypeError, ValueError, IndexError):
        return default


def _free_track(tl, kind: str, start: int, end: int) -> int:
    n = int(tl.GetTrackCount(kind) or 0)
    for i in range(1, n + 1):
        try:
            if hasattr(tl, "GetIsTrackLocked") and tl.GetIsTrackLocked(kind, i):
                continue
        except Exception:  # noqa: BLE001
            pass
        busy = False
        for it in tl.GetItemListInTrack(kind, i) or []:
            if it.GetStart() < end and it.GetEnd() > start:
                busy = True
                break
        if not busy:
            return i
    added = tl.AddTrack(kind, "stereo") if kind == "audio" else tl.AddTrack(kind)
    return n + 1 if added else 0


# ------------------------------------------------------------------ commands

def cmd_status(_args):
    resolve = connect()
    pm = resolve.GetProjectManager()
    proj = pm.GetCurrentProject() if pm else None
    media: list[str] = []
    tl_name = ""
    if proj:
        mp = proj.GetMediaPool()
        if mp:
            _walk(mp.GetRootFolder(), media)
        tl = proj.GetCurrentTimeline()
        tl_name = tl.GetName() if tl else ""
    return {"ok": True, "product": resolve.GetProductName(), "version": resolve.GetVersionString(),
            "project": proj.GetName() if proj else "", "timeline": tl_name, "media": media}


def cmd_paste(args):
    action = args.get("action", "bin")
    files = args.get("files") or []
    paths = [f["path"] for f in files]
    resolve = connect()
    proj = resolve.GetProjectManager().GetCurrentProject()
    if not proj:
        return {"ok": False, "message": "No project is open in Resolve."}
    mp = proj.GetMediaPool()
    items = mp.ImportMedia(paths) or []
    if not items:
        return {"ok": False, "message": "Resolve wouldn't import the file."}
    folder = mp.GetCurrentFolder()
    bin_name = folder.GetName() if folder else "media pool"
    if action != "timeline":
        return {"ok": True, "message": f"Imported {len(items)} into bin '{bin_name}'."}

    tl = proj.GetCurrentTimeline()
    if not tl:
        tl = mp.CreateTimelineFromClips(f"Hunter {time.strftime('%H-%M-%S')}", items)
        return {"ok": bool(tl), "message": "No timeline was open, so Hunter made one with the clip."
                if tl else "Imported, but couldn't make a timeline."}

    tl_fps = _num(tl.GetSetting("timelineFrameRate"), 0) or _num(proj.GetSetting("timelineFrameRate"), 24)
    drop = str(tl.GetSetting("timelineDropFrameTimecode")) == "1"
    try:
        frame = tc_to_frames(tl.GetCurrentTimecode(), tl_fps, drop)
    except Exception:  # noqa: BLE001
        frame = tl.GetEndFrame()
    placed = 0
    for item, info in zip(items, files):
        clip_fps = _num(item.GetClipProperty("FPS"), tl_fps) or tl_fps
        has_video = bool(info.get("video", True))
        frames = int(_num(item.GetClipProperty("Frames"), 0))
        if frames <= 0:
            frames = int(math.ceil(float(info.get("seconds") or 1) * (clip_fps if has_video else tl_fps)))
        tl_len = int(math.ceil(frames * tl_fps / (clip_fps if has_video else tl_fps)))
        end = frame + tl_len
        infos = []
        if has_video:
            v = _free_track(tl, "video", frame, end)
            if v:
                infos.append({"mediaPoolItem": item, "startFrame": 0, "endFrame": frames - 1,
                              "mediaType": 1, "trackIndex": v, "recordFrame": frame})
        a = _free_track(tl, "audio", frame, end) if info.get("audio", True) else 0
        if a:
            infos.append({"mediaPoolItem": item, "startFrame": 0, "endFrame": frames - 1,
                          "mediaType": 2, "trackIndex": a, "recordFrame": frame})
        made = mp.AppendToTimeline(infos) if infos else None
        if not made:
            made = mp.AppendToTimeline([item])          # older Resolve: just add it at the end
            if made:
                placed += 1
                continue
            return {"ok": False, "message": "Imported to the bin, but Resolve wouldn't put it on the timeline."}
        if len(made) > 1 and hasattr(tl, "SetClipsLinked"):
            try:
                tl.SetClipsLinked(made, True)
            except Exception:  # noqa: BLE001
                pass
        placed += 1
        frame = end
    return {"ok": True, "message": f"Placed {placed} at the playhead on free tracks (nothing overwritten)."}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    try:
        res = {"status": cmd_status, "paste": cmd_paste}[cmd](args)
    except PermissionError as e:
        res = {"ok": False, "noapi": True, "message": str(e)}
    except Exception as e:  # noqa: BLE001
        res = {"ok": False, "message": f"{type(e).__name__}: {e}"}
    sys.stdout.write(json.dumps(res))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
