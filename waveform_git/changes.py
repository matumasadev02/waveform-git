"""Import a performance from a local native Edit. Never execute effect state."""
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .native import ident, require
from .xml_edit import CLIPS, prepare_xml
from .workspace import (assemble, assets, check_tree, digest, documents, dump, file_bytes, ingest, locate,
                        load_saved, marker, obj, parse, partition, render, summary, transfer)


def clips(track):
    return {ident(n): n for n in track["children"] if n["type"] in CLIPS}


def settings(track):
    return {**track, "children": [n for n in track["children"] if n["type"] not in CLIPS]}


def delta(old, new):
    if old is None or new is None:
        return {"status": "added" if old is None else "deleted"}
    a, b = clips(old), clips(new)
    changed = sorted(k for k in a.keys() & b.keys() if dump(a[k]) != dump(b[k]))
    return {"status": "modified", "name": new["props"].get("name", ""),
            "before": summary(old), "after": summary(new),
            "added": sorted(b.keys() - a.keys()), "removed": sorted(a.keys() - b.keys()),
            "modified": changed, "settings_changed": dump(settings(old)) != dump(settings(new)),
            "moves": [{"id": i, "from": a[i]["props"].get("start"), "to": b[i]["props"].get("start")}
                      for i in changed if a[i]["props"].get("start") != b[i]["props"].get("start")]}


def performance(old, source):
    """Retain mixer, routing, direct child slots and all other non-clip nodes."""
    incoming = list(clips(source).values())
    new = deepcopy(old)
    children = []
    cursor = 0
    insert_at = None
    for child in new["children"]:
        if child["type"] in CLIPS:
            if cursor < len(incoming):
                children.append(incoming[cursor])
                cursor += 1
            insert_at = len(children)
        else:
            children.append(child)
    index = len(children) if insert_at is None else insert_at
    children[index:index] = incoming[cursor:]
    new["children"] = children
    return new


def import_track(root, edit, key, base, media_root=None, *, apply=False, include_settings=False,
                 allow_empty=False, expected=None, audition=None):
    shared, tracks = documents(root)
    require(key in tracks, f"Unknown track: {key}")
    saved = parse(file_bytes(base))
    current = marker(shared, tracks)
    require(all(saved.get(k) == current[k] for k in ("format", "projectID", "shared"))
            and saved["tracks"].get(key) == current["tracks"][key],
            "Different song, changed shared structure or stale target. Pack a new working copy")
    incoming, xml = load_saved(edit)
    check_tree(incoming)
    home = shared["edit"]
    if xml:
        require(not include_settings, "XML saves support performance only. Omit --include-settings")
        prepare_xml(incoming, home, tracks[key], edit, base, saved)
    else:
        require(incoming["props"]["projectID"] == current["projectID"], "Different projectID")
    for field in ("TEMPOSEQUENCE", "PITCHSEQUENCE"):
        values = [dump([n for n in t["children"] if n.get("type") == field]) for t in (home, incoming)]
        require(values[0] == values[1], f"Shared timing changed: {field}")
    source = partition(incoming)[1].get(key)
    require(source is not None, "Selected native track missing in Edit")
    old = tracks[key]
    with TemporaryDirectory(dir=root, prefix=".wg-import-") as tmp:
        stage = Path(tmp)
        media = media_root or edit.parent
        paths = ingest(source, media, stage if apply else None)
        new = source if include_settings else performance(old, source)
        require(dump([n for n in old["children"] if n["type"] == "OUTPUTDEVICES"]) ==
                dump([n for n in new["children"] if n["type"] == "OUTPUTDEVICES"]),
                "Routing changes require separate review")
        candidate = assemble(shared, {**tracks, key: new})
        render(candidate, lambda _, h, ext: h + ext)
        change = delta(old, new)
        clears = any(change["before"][n] and not change["after"][n] for n in ("audio", "midi", "notes"))
        data = dump(new)
        changed = data != dump(old)
        result = {"track": key, "changed": changed, "applied": False, "clears_performance": clears,
                  "result_sha256": digest(data),
                  "ignored_settings": dump(settings(source)) != dump(settings(new)), "delta": change}
        require(expected is None or expected == result, "Preview has changed. Compare the Edit again")
        if audition is not None:
            audition.update(before=old, after=new, shared=shared,
                            sources={h: locate(paths[str(ident(n))], media.resolve())
                                     for n, h, _ in assets(source)})
        if not apply or not changed:
            return result
        require(not clears or allow_empty, "Would erase performance. Check the source or use --allow-empty")
        # Publish immutable objects first. The single track replacement is the commit point.
        for h in {h for _, h, _ in assets(candidate)}:
            dest = obj(root, h)
            if dest.exists():
                transfer(dest, expected=h)
            else:
                src = obj(stage, h)
                transfer(src, expected=h)
                dest.parent.mkdir(exist_ok=True, parents=True)
                (os.rename if os.name == "nt" else os.link)(src, dest)
        temp = stage / "updated.json"
        temp.write_bytes(data)
        require(marker(*documents(root)) == current, "Workspace changed during import")
        os.replace(temp, root / "tracks" / (key + ".json"))
        return {**result, "applied": True}
