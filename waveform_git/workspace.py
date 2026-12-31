"""Lossless native Edit partitions, content-addressed local audio and portable checkout."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import sleep

from .native import LIMIT, decode, encode, ident, require, walk
from .xml_edit import decode_xml

ATTRS = """edit.json text eol=lf -merge
tracks/*.json text eol=lf -merge
objects/** filter=lfs diff=lfs merge=lfs -text
"""
IGNORE = "/local/\n/work/\n/build/\n*.tracktionedit\n*.tracktionedit.*\n"
FORM = "waveform-git/1"
AUDIO = {".wav", ".aif", ".aiff", ".flac", ".ogg", ".mp3", ".m4a"}
DIGEST = re.compile(r"[0-9a-f]{64}")
KEY = re.compile(r"t[1-9][0-9]{0,18}")


def dump(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()


def parse(data):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "Duplicate JSON key")
        return obj
    require(len(data) <= LIMIT * 4, "JSON exceeds limit")
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique)


def digest(data):
    return sha256(data).hexdigest()


def plain(path):
    return not path.is_symlink() and not getattr(path, "is_junction", lambda: False)()


def file_bytes(path, limit=LIMIT * 4):
    require(path.is_file() and plain(path) and path.stat().st_size <= limit,
            f"Missing, linked or oversized file: {path}")
    return path.read_bytes()


def load_saved(path):
    require(path.suffix.lower() == ".tracktionedit", "Select a .tracktionedit file")
    raw = file_bytes(path, LIMIT)
    if raw.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
        return decode_xml(raw), True
    return decode(raw), False


def read_edit(path):
    return load_saved(path)[0]


def key_for(track):
    value = ident(track)
    require(type(value) is int and value > 0, "Track ID must be a positive integer")
    return f"t{value}"


def summary(node):
    counts = Counter(n["type"] for n in walk(node))
    return {"audio": counts["AUDIOCLIP"], "midi": counts["MIDICLIP"],
            "notes": counts["NOTE"], "plugins": counts["PLUGIN"]}


def needs_midi_check(track):
    # A warning only. Unrecognised plugins and external MIDI routes need manual review.
    plugins = [n["props"].get("type") for n in track["children"] if n["type"] == "PLUGIN"]
    outputs = [d["props"].get("name") for n in track["children"] if n["type"] == "OUTPUTDEVICES"
               for d in n["children"] if d["type"] == "DEVICE"]
    return outputs == ["(default audio output)"] and set(plugins) <= {"volume", "level"}


def describe(tree):
    tracks = []
    for track in tree["children"]:
        if track["type"] == "TRACK":
            row = {"key": key_for(track), "name": track["props"].get("name", ""), **summary(track)}
            if row["notes"] and needs_midi_check(track):
                row["midi_check"] = True
            tracks.append(row)
    return {"version": tree["props"]["appVersion"], "projectID": tree["props"].get("projectID"),
            "tracks": tracks, **summary(tree)}


def check_tree(tree):
    require(tree["type"] == "EDIT" and isinstance(tree["props"].get("projectID"), str)
            and tree["props"]["projectID"], "Missing native Edit projectID")
    direct = {id(t) for t in tree["children"] if t["type"] == "TRACK"}
    require(direct, "No top-level TRACK nodes")
    ids = set()
    for node in walk(tree):
        kind = node["type"]
        require(kind not in {"FOLDERTRACK", "EDITCLIP", "VIDEOCLIP", "TAKES"},
                f"Unsupported native structure: {kind}")
        require(kind != "TRACK" or id(node) in direct, "Nested TRACK is unsupported")
        require(kind == "AUDIOCLIP" or "source" not in node["props"],
                f"Unsupported source on {kind}")
        if "id" in node["props"] or kind in {"TRACK", "AUDIOCLIP", "MIDICLIP"}:
            value = ident(node)
            require(type(value) is int and value > 0 and value not in ids,
                    f"Missing or duplicate native ID: {value}")
            ids.add(value)


def transfer(source, destination=None, expected=None):
    require(plain(source) and source.is_file(), f"Missing or linked media: {source}")
    h = sha256()
    with source.open("rb") as f:
        header = f.read(64)
        require(not header.startswith(b"version https://git-lfs.github.com/spec/v1"),
                "Unresolved Git LFS pointer. Run git lfs pull first")
        require(header, f"Empty media: {source}")
        f.seek(0)
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
            if destination is not None:
                destination.write(chunk)
    result = h.hexdigest()
    require(expected is None or expected == result, f"Audio hash mismatch: {source.name}")
    return result


def locate(path, media):
    require(isinstance(path, str) and path and not path.startswith(("\\\\", "//")),
            "Only local file references are supported")
    src = Path(path)
    require(".." not in src.parts and src.suffix.lower() in AUDIO, "Unsupported audio reference")
    if not src.is_absolute():
        src = media / src
    require(plain(src) and src.resolve().is_relative_to(media), "Audio outside the selected media root")
    return src.resolve(strict=True)


def obj(root, h):
    require(isinstance(h, str) and DIGEST.fullmatch(h), "Invalid audio digest")
    path = root / "objects" / h[:2] / h
    require(plain(path.parent.parent) and plain(path.parent) and plain(path), "Linked object path")
    return path


def ingest(tree, media, stage=None):
    """Replace only AUDIOCLIP.source. Keep all native property types and ordering."""
    media = media.resolve(strict=True)
    require(media.is_dir(), "Select a media folder")
    paths, cache = {}, {}
    for node in walk(tree):
        if node["type"] != "AUDIOCLIP":
            continue
        raw = node["props"].get("source")
        src = locate(raw, media)
        if src not in cache:
            if stage is None:
                cache[src] = transfer(src)
            else:
                pending = stage / "audio.tmp"
                with pending.open("xb") as dest:
                    h = transfer(src, dest)
                target = obj(stage, h)
                target.parent.mkdir(exist_ok=True, parents=True)
                if target.exists():
                    pending.unlink()
                else:
                    pending.rename(target)
                cache[src] = h
        paths[str(ident(node))] = raw
        node["props"]["source"] = {"sha256": cache[src], "suffix": src.suffix.lower()}
    return paths


def assets(tree):
    for node in walk(tree):
        if node["type"] == "AUDIOCLIP":
            ref = node["props"].get("source")
            require(isinstance(ref, dict) and set(ref) == {"sha256", "suffix"}
                    and isinstance(ref["sha256"], str) and DIGEST.fullmatch(ref["sha256"])
                    and isinstance(ref["suffix"], str) and ref["suffix"] in AUDIO,
                    f"Invalid AUDIOCLIP.source for {ident(node)}")
            yield node, ref["sha256"], ref["suffix"]


def partition(tree):
    shared = {**tree, "children": []}
    tracks = {}
    for node in tree["children"]:
        if node["type"] == "TRACK":
            key = key_for(node)
            require(key not in tracks, "Duplicate track ID")
            tracks[key] = node
            shared["children"].append({"track": key})
        else:
            shared["children"].append(node)
    return {"format": FORM, "edit": shared}, tracks


def assemble(shared, tracks):
    require(shared.get("format") == FORM, "Unknown workspace format")
    tree = deepcopy(shared["edit"])
    remaining = tracks.copy()
    for i, child in enumerate(tree["children"]):
        if set(child) == {"track"}:
            key = child["track"]
            require(key in remaining, f"Missing or repeated slot: {key}")
            node = remaining.pop(key)
            require(node["type"] == "TRACK" and key_for(node) == key, f"Wrong track: {key}")
            tree["children"][i] = node
        else:
            require(child["type"] != "TRACK", "Embedded track outside the track directory")
    require(not remaining, f"Unreferenced tracks: {list(remaining)[:3]}")
    check_tree(tree)
    return tree


def render(tree, link):
    result = deepcopy(tree)
    for node, h, ext in assets(result):
        node["props"]["source"] = link(str(ident(node)), h, ext)
    data = encode(result)
    require(decode(data) == result, "Native Edit verification failed")
    return data


def documents(root):
    folder = root / "tracks"
    require(plain(folder) and folder.is_dir(), "Expected a tracks directory")
    tracks = {}
    for path in sorted(folder.glob("*.json")):
        require(KEY.fullmatch(path.stem), f"Unexpected track file: {path.name}")
        tracks[path.stem] = parse(file_bytes(path))
    return parse(file_bytes(root / "edit.json")), tracks


def verify(root):
    tree = assemble(*documents(root))
    render(tree, lambda _, h, ext: h + ext)
    unique = {h for _, h, _ in assets(tree)}
    for h in unique:
        transfer(obj(root, h), expected=h)
    return {**describe(tree), "objects": len(unique), "verified": True}


def publish_folder(stage, output):
    # Short-lived file handles can delay a directory rename on Windows.
    for attempt in range(6):
        require(not os.path.lexists(output), f"Output already exists: {output}")
        try:
            stage.rename(output)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 5:
                raise
            sleep(0.04 * 2**attempt)


def split(path, output, media_root=None):
    require(not os.path.lexists(output), "Choose a new workspace directory")
    require(path.suffix.lower() == ".tracktionedit", "Select a .tracktionedit file")
    raw = file_bytes(path, LIMIT)
    require(raw.startswith(b"EDIT\0"), "分割にはバイナリ原本が必要です。XML の作業用 Edit は比較と取り込みで使用してください。")
    tree = decode(raw)
    check_tree(tree)
    output.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=output.parent, prefix=".wg-") as tmp:
        stage = Path(tmp) / "song"
        for name in ("tracks", "objects", "local"):
            (stage / name).mkdir(parents=True)
        paths = ingest(tree, media_root or path.parent, stage)
        shared, tracks = partition(tree)
        (stage / "edit.json").write_bytes(dump(shared))
        for key, track in tracks.items():
            (stage / "tracks" / (key + ".json")).write_bytes(dump(track))
        (stage / "local" / "original.json").write_bytes(dump({
            "hash": digest(raw), "paths": paths, "baseline": marker(shared, tracks)}))
        (stage / ".gitattributes").write_bytes(ATTRS.encode())
        (stage / ".gitignore").write_bytes(IGNORE.encode())
        report = verify(stage)
        restored = render(assemble(*documents(stage)), lambda i, *_: paths[i])
        require(restored == raw, "Split changed Edit bytes")
        publish_folder(stage, output)
    return {**report, "roundtrip": digest(raw), "workspace": str(output)}


def marker(shared, tracks):
    return {"format": FORM, "projectID": shared["edit"]["props"]["projectID"],
            "shared": digest(dump(shared)),
            "tracks": {key: digest(dump(t)) for key, t in tracks.items()}}


def pack(root, output, original=False):
    output = output.absolute()
    require(not os.path.lexists(output), "Choose a new output folder")
    require(not any(output.resolve().is_relative_to(root.resolve() / d)
                    for d in ("tracks", "objects", ".git", "local")), "Invalid output location")
    shared, tracks = documents(root)
    tree = assemble(shared, tracks)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".wg-") as tmp:
        stage = Path(tmp) / "delivery"
        stage.mkdir()
        if original:
            require(plain(root / "local"), "Linked local folder")
            old = parse(file_bytes(root / "local" / "original.json"))
            require(old["baseline"] == marker(shared, tracks), "Edit has changed since split")
            data = render(tree, lambda i, *_: old["paths"][i])
            require(digest(data) == old["hash"], "Original path mode is for unchanged Edits only")
        else:
            media = stage / "Recorded" / "Audio"
            media.mkdir(parents=True)
            for _, h, ext in assets(tree):
                path = media / (h + ext)
                if not path.exists():
                    with path.open("xb") as dest:
                        transfer(obj(root, h), dest, h)
            audio_root = output.resolve() / "Recorded" / "Audio"
            data = render(tree, lambda _, h, ext: str(audio_root / (h + ext)))
            (stage / "base.json").write_bytes(dump(marker(shared, tracks)))
        edit = stage / "Session.tracktionedit"
        edit.write_bytes(data)
        require(file_bytes(edit, LIMIT) == data, "Cannot verify saved Edit")
        publish_folder(stage, output)
    return {"edit": str(output / edit.name), "sha256": digest(data),
            "tracks": len(tracks), "original_paths": original}
