"""Resolve only whole-track conflicts, before touching the working copy."""
from pathlib import Path
from tempfile import TemporaryDirectory

from . import team
from .history import git, resolve, snapshot
from .native import require
from .workspace import (KEY, assemble, assets, documents, dump, obj, plain, render,
                        transfer, verify)

SIDES = {"base": "base", "left": "left_commit", "right": "right_commit"}


def selectable(report):
    """Do not offer a track choice for global, structural or file-level conflicts."""
    conflicts = report["conflicts"]
    if (report["state"] != "blocked" or not conflicts or report["left"]["shared"]
            or report["right"]["shared"]):
        return ()
    keys = []
    for conflict in conflicts:
        kind, _, key = conflict.partition(":")
        if kind != "same_track" or not KEY.fullmatch(key):
            return ()
        if any(report[side]["tracks"][key]["status"] != "modified" for side in ("left", "right")):
            return ()
        keys.append(key)
    return tuple(keys)


def versions(root, report):
    return {side: snapshot(root, report[field]) for side, field in SIDES.items()}


def history(root, revision, key):
    require(KEY.fullmatch(key), "Invalid track key")
    records = git(root, "log", "-3", "--format=%h%x00%an%x00%ae%x00%aI%x00%s",
                  revision, "--", f"tracks/{key}.json")
    return [tuple(line.decode("utf8", "replace").split("\0", 4)) for line in records.splitlines()
            if line.count(b"\0") == 4]


def media_file(root, sha):
    """Use only existing checkout files or the local LFS cache. Do not fetch on play."""
    path = obj(root, sha)
    if not path.exists():
        common = Path(team.text(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        base = common / "lfs" / "objects"
        path = base / sha[:2] / sha[2:4] / sha
        require(all(plain(p) for p in (base.parent, base, path.parent.parent, path.parent))
                and path.is_file(), "音声素材がありません。共有版の取得と Git LFS を確認してください。")
    transfer(path, expected=sha)
    return path


def _resolved_tree(root, report, picks):
    keys = selectable(report)
    require(keys and set(picks) == set(keys) and all(s in SIDES for s in picks.values()),
            "すべての競合で採用する版を選択してください。")
    left, right = report["left_commit"], report["right_commit"]
    docs = versions(root, report)
    shared, ours = docs["left"]
    require(all(dump(s) == dump(shared) and t.keys() == ours.keys() for s, t in docs.values()),
            "共有設定またはトラック構成が異なります。")
    # Compute an independent expected song. A non-conflicting change always survives.
    tracks = {k: docs[picks.get(k, "right" if k in report["right"]["tracks"] else "left")][1][k]
              for k in ours}
    candidate = assemble(shared, tracks)
    render(candidate, lambda _, h, ext: h + ext)
    team._layout(root, right)
    raw = git(root, "merge-tree", "--write-tree", "-z", "--name-only", "--no-messages",
              left, right, allowed=(0, 1)).rstrip(b"\0").decode().split("\0")
    require(set(raw[1:]) <= {f"tracks/{k}.json" for k in keys},
            "トラック以外のファイルに競合があります。")
    needed = {h for _, h, _ in assets(candidate)}
    for h in needed:
        media_file(root, h)
    with TemporaryDirectory(prefix="wg-resolve-") as temp:
        index = Path(temp) / "index"
        git(root, "read-tree", raw[0], index=index)
        for side, field in SIDES.items():
            paths = [f"tracks/{k}.json" for k, v in picks.items() if v == side]
            if paths:
                git(root, "restore", "--staged", "--source=" + report[field], "--", *paths, index=index)
        # A rejected take can be a new LFS object. Keep it on its original branch,
        # without adding an unreferenced recording to the selected working tree.
        added = git(root, "diff", "--no-renames", "--name-only", "-z", "--diff-filter=A",
                    left, raw[0], "--", "objects").decode().split("\0")
        extra = [p for p in added if p and team.OBJECT.fullmatch(p) and p.rsplit("/", 1)[1] not in needed]
        if extra:
            git(root, "update-index", "--force-remove", "--", *extra, index=index)
        tree = git(root, "write-tree", index=index).decode().strip()
    require(dump(team._layout(root, tree)) == dump((shared, tracks)), "統合予定の内容が選択と異なります。")
    return tree


def stage(root, state, ref, report, picks):
    """Prepare a pinned two-parent merge. The user still reviews and commits or aborts."""
    require(report == team.preview(root, state, ref), team.STALE)
    tree = _resolved_tree(root, report, dict(picks))
    verify(root)
    team._check(root, state, clean=True)
    left, right = report["left_commit"], report["right_commit"]
    require(resolve(root, ref) == right and resolve(root, "HEAD") == left, team.STALE)
    folder = team._folder(root)
    note = folder / team.PLAN
    require(plain(note), "Invalid resolution marker")
    # 'ours' establishes MERGE_HEAD without exposing conflict markers. The actual
    # result is the validated tree built above, not the whole of either branch.
    note.write_bytes(dump({"left": left, "right": right, "tree": tree, "choices": picks}))
    try:
        git(root, "merge", "--no-ff", "--no-commit", "--no-overwrite-ignore",
            "--no-autostash", "-s", "ours", right)
        require(resolve(root, "MERGE_HEAD") == right and resolve(root, "HEAD") == left, team.STALE)
        git(root, "read-tree", "-m", "-u", left, tree)
        require(team.text(root, "write-tree") == tree and
                dump(snapshot(root, tree)) == dump(documents(root)), "統合後の内容を確認してください。")
        verify(root)
    except Exception:
        # If application failed before replacing the tree, leave no empty merge.
        if ((folder / "MERGE_HEAD").exists() and resolve(root, "MERGE_HEAD") == right
                and resolve(root, "HEAD") == left and not git(root, "status", "--porcelain")):
            git(root, "merge", "--abort")
        if not (folder / "MERGE_HEAD").exists():
            note.unlink(missing_ok=True)
        raise
    return "staged"
