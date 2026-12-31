"""Committed song comparisons and conservative three-way preflight."""
import os
from pathlib import Path
import re
import subprocess

from . import forgejo, portable
from .changes import delta
from .native import Invalid, require
from .workspace import KEY, assemble, assets, documents, dump, parse, render, verify


def git(root, *args, allowed=(0,), data=None, index=None, remote=None, account=None, timeout=600):
    env = {k: v for k, v in os.environ.items() if k not in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")}
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never", GIT_MERGE_AUTOEDIT="no")
    if remote:
        account = forgejo.lookup(remote, for_transfer=True)
    if account:
        forgejo.configure_git(env, account)
    try:
        result = subprocess.run([portable.executable(env), *args], cwd=root, input=data, capture_output=True, timeout=timeout,
                                env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise Invalid("Git がタイムアウトしました。" + forgejo.RETRY) from None
    if result.returncode not in allowed:
        reason = (result.stderr or result.stdout).decode("utf8", "replace").strip()
        if account:
            raise Invalid(forgejo.network_message(reason))
        reason = re.sub(r"(?i)(https?://)[^\s/]*@", r"\1***@", reason)
        raise Invalid("Git failed: " + (reason[:900] or str(result.returncode)))
    return result.stdout


def resolve(root, ref):
    return git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def snapshot(root, revision):
    paths = git(root, "ls-tree", "-rz", revision, "--", "edit.json", "tracks")
    records = []
    for entry in paths.split(b"\0"):
        if not entry:
            continue
        details, name = entry.split(b"\t", 1)
        name = name.decode()
        mode, kind, oid = details.split()
        require(mode == b"100644" and kind == b"blob", f"Unexpected entry: {name}")
        if name != "edit.json":
            require(name.startswith("tracks/") and name.endswith(".json") and KEY.fullmatch(name[7:-5]),
                    f"Unexpected track filename: {name}")
        records.append((name, oid))
    require(records, f"No waveform-git project at {revision}")
    sizes = git(root, "cat-file", "--batch-check=%(objectsize)",
                data=b"".join(h + b"\n" for _, h in records)).splitlines()
    total = sum(int(n) for n in sizes)
    require(total <= 256 * 1024 * 1024, "Oversized Git snapshot")
    content = git(root, "cat-file", "--batch", data=b"".join(h + b"\n" for _, h in records))
    pos = 0
    files = {}
    for (name, oid), length in zip(records, sizes, strict=True):
        header = oid + b" blob " + length + b"\n"
        require(content.startswith(header, pos), "Git object unavailable")
        pos += len(header)
        files[name] = parse(content[pos:pos + int(length)])
        pos += int(length) + 1
    require("edit.json" in files, "Missing edit.json")
    shared = files.pop("edit.json")
    tracks = {k[7:-5]: v for k, v in files.items()}
    assemble(shared, tracks)
    return shared, tracks


def compare(base, current):
    shared, before = base
    target, after = current
    require(shared["edit"]["props"]["projectID"] == target["edit"]["props"]["projectID"],
            "Different Edit projectID")
    changes = {k: delta(before.get(k), after.get(k)) for k in sorted(before.keys() | after.keys())
               if dump(before.get(k)) != dump(after.get(k))}
    return {"shared": dump(shared) != dump(target), "tracks": changes}


def diff(root, ref):
    before = snapshot(root, resolve(root, ref))
    now = documents(root)
    assemble(*now)
    return compare(before, now)


def preflight(root, left, right):
    require(not git(root, "rev-parse", "--show-prefix").strip(), "Use the song repository root")
    require(not git(root, "ls-files", "-u"), "Resolve existing Git conflicts first")
    a, b = resolve(root, left), resolve(root, right)
    bases = git(root, "merge-base", "--all", a, b, allowed=(0, 1)).decode().splitlines()
    require(len(bases) == 1, "Expected exactly one common ancestor")
    base, ours, theirs = (snapshot(root, rev) for rev in (bases[0], a, b))
    x, y = compare(base, ours), compare(base, theirs)
    conflicts = []
    if dump(ours[0]) != dump(theirs[0]) and ((x["shared"] and (y["tracks"] or y["shared"])) or
                                             (y["shared"] and (x["tracks"] or x["shared"]))):
        conflicts.append("shared_structure")
    for k in sorted(x["tracks"].keys() & y["tracks"].keys()):
        if dump(ours[1].get(k)) != dump(theirs[1].get(k)):
            conflicts.append("same_track:" + k)
    report = {"left_commit": a, "right_commit": b, "base": bases[0], "left": x, "right": y,
              "conflicts": conflicts}
    if not conflicts:
        merged = git(root, "merge-tree", "--write-tree", "-z", "--name-only", "--no-messages",
                     a, b, allowed=(0, 1)).rstrip(b"\0").split(b"\0")
        conflicts.extend("git:" + path.decode() for path in merged[1:])
        if not conflicts:
            try:
                candidate = snapshot(root, merged[0].decode())
                tree = assemble(*candidate)
                render(tree, lambda _, h, ext: h + ext)
                paths = set(git(root, "ls-tree", "-rz", "--name-only", merged[0].decode(),
                                "--", "objects").decode().split("\0"))
                for _, h, _ in assets(tree):
                    require(f"objects/{h[:2]}/{h}" in paths, "Missing Git object: " + h)
            except Invalid as exc:
                conflicts.append("invalid_combination:" + str(exc))
            if not conflicts:
                return {**report, "state": "up_to_date" if b == bases[0] else "ready"}, candidate
    return {**report, "state": "blocked"}, None


def merge(root, right, *, expected=None):
    def clean():
        folder = Path(git(root, "rev-parse", "--absolute-git-dir").decode().strip())
        require(not any((folder / n).exists() for n in
                        ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")),
                "Another Git operation is in progress")
        require(not git(root, "status", "--porcelain"), "Commit or move uncommitted files before merging")
    clean()
    report, candidate = preflight(root, "HEAD", right)
    require(expected is None or report == expected, "Branch moved during preview")
    if report["state"] != "ready":
        return report
    verify(root)
    clean()
    require(resolve(root, "HEAD") == report["left_commit"] and resolve(root, right) == report["right_commit"],
            "Branch moved during preview")
    try:
        git(root, "-c", "rerere.enabled=false", "merge", "--no-ff", "--no-commit",
            "--no-autostash", "--no-overwrite-ignore", "-s", "ort", report["right_commit"])
        require(resolve(root, "MERGE_HEAD") == report["right_commit"], "Wrong merge parent")
        index = git(root, "write-tree").decode().strip()
        require(dump(snapshot(root, index)) == dump(candidate) == dump(documents(root)),
                "Staged tracks differ from the merge preview")
        verify(root)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise Invalid(f"{exc}. Inspect git status. To cancel a pending merge use git merge --abort") from exc
    return {**report, "state": "staged"}
