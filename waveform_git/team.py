"""Git operations for the desktop. Each operation targets one song repository."""
from dataclasses import dataclass
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from .history import git, merge, preflight, resolve, snapshot
from .native import require
from .workspace import (ATTRS, IGNORE, parse, assemble, assets, digest, documents, dump, file_bytes,
                        marker, plain, publish_folder, verify)

PLAN = "waveform-git-resolution.json"
FIXED = {".gitattributes", ".gitignore", "edit.json"}
TRACK = re.compile(r"tracks/t[1-9][0-9]{0,18}\.json")
OBJECT = re.compile(r"objects/([0-9a-f]{2})/([0-9a-f]{64})")
STALE = "表示後に曲またはGitの状態が変わりました。「更新」で確認し直してください。"


def text(root, *args, allowed=(0,)):
    return git(root, *args, allowed=allowed).decode("utf-8", "replace").strip()


def _folder(root):
    require((root / ".git").exists(), "この曲はまだGit管理されていません。")
    folder = Path(text(root, "rev-parse", "--show-toplevel"))
    require(folder.resolve() == root.resolve(), "曲専用のリポジトリの直下を選んでください。")
    return Path(text(root, "rev-parse", "--absolute-git-dir"))


def _address(value):
    """Accept plain local paths or common remote URLs. Never display embedded secrets."""
    error = "共有先は絶対パス、HTTPS または SSH を指定してください。パスワードやトークンは入力しないでください。"
    require(value and not value.startswith("-") and not any(ord(c) < 32 for c in value), error)
    if Path(value).is_absolute():
        return value
    if re.fullmatch(r"git@[\w.-]+:[\w./-]+", value):
        return value
    url = urlsplit(value)
    require(url.scheme in ("https", "ssh") and url.hostname and url.path and not url.query
            and not url.fragment and url.password is None and "\\" not in value
            and (url.username is None or (url.scheme == "ssh" and url.username == "git")), error)
    return value


def _remote(root):
    if "origin" not in text(root, "remote").splitlines():
        return ""
    fetch = text(root, "remote", "get-url", "--all", "origin").splitlines()
    push = text(root, "remote", "get-url", "--push", "--all", "origin").splitlines()
    require(len(fetch) == 1 and fetch == push, "origin の送信先と取得先を同一の1か所にしてください。")
    return _address(fetch[0])


def _rules(root):
    for name, content in ((".gitattributes", ATTRS), (".gitignore", IGNORE)):
        require(file_bytes(root / name).decode().replace("\r\n", "\n") == content,
                f"{name} が曲の初期設定と異なります。素材と除外設定を確認してください。")


def _layout(root, tree):
    """Constrain incoming and outgoing snapshots to song files and LFS pointers."""
    listing = git(root, "ls-tree", "-rlz", tree)
    names = set()
    audio = []
    for line in listing.split(b"\0"):
        if not line:
            continue
        details, raw = line.split(b"\t", 1)
        mode, kind, oid, size = details.split()
        name = raw.decode()
        match = OBJECT.fullmatch(name)
        require(mode == b"100644" and kind == b"blob"
                and (name in FIXED or TRACK.fullmatch(name) or match),
                "曲以外のファイルまたはリンクが含まれています。 " + name)
        names.add(name)
        if match:
            require(match[1] == match[2][:2] and int(size) <= 1024, "Git LFS 管理外の素材があります。")
            audio.append((oid, match[2], int(size)))
    require(FIXED <= names, "曲の管理ファイルが不足しています。")
    for name, content in ((".gitattributes", ATTRS), (".gitignore", IGNORE)):
        require(git(root, "show", tree + ":" + name) == content.encode(),
                "Git上の管理設定が異なります。 " + name)
    if audio:
        content = git(root, "cat-file", "--batch", data=b"".join(h + b"\n" for h, _, _ in audio))
        pos = 0
        for oid, sha, size in audio:
            header = oid + b" blob " + str(size).encode() + b"\n"
            require(content.startswith(header, pos), "素材のGitオブジェクトが取得できません。")
            pos += len(header)
            pointer = content[pos:pos + size]
            require(re.fullmatch(rb"version https://git-lfs.github.com/spec/v1\noid sha256:"
                                 + sha.encode() + rb"\nsize [1-9]\d*\n", pointer),
                    "素材のGit LFSポインタが不正です。 " + sha[:12])
            pos += size + 1
    current = snapshot(root, tree)
    for _, sha, _ in assets(assemble(*current)):
        require(f"objects/{sha[:2]}/{sha}" in names, "Gitに必要な音声がありません。 " + sha[:12])
    return current


@dataclass(frozen=True)
class State:
    branch: str
    head: str
    merging: str
    origin: str
    changes: tuple
    fingerprint: str
    refs: tuple
    log: tuple

    @property
    def clean(self):
        return bool(self.head) and not self.merging and not self.changes


def status(root):
    folder = _folder(root)
    require(not any((folder / name).exists() for name in (
        "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer")),
        "現在のGit操作を完了してください。")
    branch = text(root, "symbolic-ref", "-q", "--short", "HEAD", allowed=(0, 1))
    require(branch, "ブランチをチェックアウトしてください。")
    head = text(root, "rev-parse", "-q", "--verify", "HEAD", allowed=(0, 1))
    merging = resolve(root, "MERGE_HEAD") if (folder / "MERGE_HEAD").exists() else ""
    rows = git(root, "status", "--porcelain=v1", "-z", "--no-renames", "-uall")
    changes = tuple((r[:2].decode(), r[3:].decode()) for r in rows.split(b"\0") if r)
    require(not any("U" in code or code in ("AA", "DD") for code, _ in changes),
            "Gitに未解決の競合があります。")
    refs = tuple(tuple(row.split("\t")) for row in text(
        root, "for-each-ref", "--format=%(refname)%09%(objectname)", "refs/heads", "refs/remotes/origin"
    ).splitlines() if not row.startswith("refs/remotes/origin/HEAD\t"))
    log = tuple(text(root, "log", "-6", "--format=%h  %as  %an <%ae>  %s").splitlines()) if head else ()
    stamp = marker(*documents(root))
    # Include the index for staged changes. A second edit must invalidate a preview.
    index = git(root, "ls-files", "-s", "-z") if changes or merging else b""
    return State(branch, head, merging, _remote(root), changes, digest(dump(stamp) + index), refs, log)


def _check(root, expected, *, clean=False):
    require(status(root) == expected, STALE)
    if clean:
        require(expected.clean, "先にコミットしてください。未保存の変更またはマージがあります。")


def initialize(root):
    require(not (root / ".git").exists(), "この曲は既に初期化されています。")
    verify(root)
    _rules(root)
    git(root, "lfs", "version")
    git(root, "init", "-q", "-b", "main")
    git(root, "lfs", "install", "--local")


def set_origin(root, state, address):
    _check(root, state)
    require(not state.origin, "既存の共有先は上書きできません。")
    git(root, "remote", "add", "origin", _address(address))


def clone(address, output):
    """Check an incoming repository before materialising the working tree."""
    output = output.absolute()
    require(not output.exists() and output.parent.is_dir(), "新しい保存先を指定してください。")
    with TemporaryDirectory(dir=output.parent, prefix=".wg-clone-") as temp:
        dest = Path(temp) / "song"
        git(output.parent, "clone", "--no-local", "--no-checkout", "--no-tags", "--",
            _address(address), str(dest), remote=address)
        _folder(dest)
        _remote(dest)
        _layout(dest, resolve(dest, "HEAD"))
        git(dest, "lfs", "install", "--local")
        git(dest, "restore", "--source=HEAD", "--staged", "--worktree", "--", ".", remote=address)
        verify(dest)
        require(status(dest).clean, "取得した曲に未確定の変更があります。")
        publish_folder(dest, output)


def _message(message):
    msg = message.strip()
    require(msg and "\0" not in msg, "コミットの説明を入力してください。")
    return msg


def _identity(root):
    for field in ("name", "email"):
        require(text(root, "config", "--get", "user." + field, allowed=(0, 1)),
                "Gitの作者名とメールアドレスを設定してください。")


def set_identity(root, state, name, email):
    _check(root, state)
    for value in (name, email):
        require(value.strip() and not any(c in value for c in "\0\r\n<>"), "作者情報を確認してください。")
    require("@" in email, "メールアドレスを確認してください。")
    git(root, "config", "--local", "user.name", name.strip())
    git(root, "config", "--local", "user.email", email.strip())


def resolution_note(root, state):
    if not state.merging:
        return None
    note = _folder(root) / PLAN
    if not note.exists():
        return None
    data = parse(file_bytes(note, 1024 * 1024))
    require((data["left"], data["right"]) == (state.head, state.merging), STALE)
    return data


def commit(root, state, message):
    msg = _message(message)
    _check(root, state)
    _identity(root)
    verify(root)
    _rules(root)
    require(state.changes or state.merging, "コミットする変更がありません。")
    docs = documents(root)
    wanted = {f"objects/{h[:2]}/{h}" for _, h, _ in assets(assemble(*docs))}
    paths = []
    for code, name in state.changes:
        require(name in FIXED or TRACK.fullmatch(name) or name in wanted,
                "対象外の変更があります。別に保管してください。 " + name)
        require(code == "??" or " " in code, "一部だけステージされた変更があります。 " + name)
        if state.merging:
            require(code[1] == " ", "マージ開始後に別の編集があります。")
        elif code[1] != " ":
            paths.append(name)
    _check(root, state)
    if paths:
        git(root, "add", "--pathspec-from-file=-", "--pathspec-file-nul",
            data=b"".join(p.encode() + b"\0" for p in paths))
    tree = text(root, "write-tree")
    plan = resolution_note(root, state)
    if plan:
        require(plan["tree"] == tree, "競合の選択後にステージが変わりました。")
    require(dump(_layout(root, tree)) == dump(docs) == dump(documents(root)), STALE)
    require(text(root, "symbolic-ref", "--short", "HEAD") == state.branch and
            text(root, "rev-parse", "-q", "--verify", "HEAD", allowed=(0, 1)) == state.head, STALE)
    require((resolve(root, "MERGE_HEAD") if (_folder(root) / "MERGE_HEAD").exists() else "") == state.merging,
            STALE)
    git(root, "commit", "-q", "-F", "-", data=(msg + "\n").encode())
    if plan:
        (_folder(root) / PLAN).unlink(missing_ok=True)
    head = resolve(root, "HEAD")
    require(text(root, "rev-parse", head + "^{tree}") == tree, "コミット後の内容を確認してください。")
    return head


def switch(root, state, branch, *, create=False):
    _check(root, state, clean=True)
    require(branch and not branch.startswith("-") and not any(c in branch for c in "\r\n\0"),
            "ブランチ名を確認してください。")
    git(root, "check-ref-format", "refs/heads/" + branch)
    require(branch != "HEAD" and not branch.startswith("@{-"), "ブランチ名を確認してください。")
    verify(root)
    refs = dict(state.refs)
    ref = "refs/heads/" + branch
    if create:
        require(ref not in refs, "同じ名前のブランチがあります。")
        git(root, "switch", "-q", "-c", branch)
    else:
        require(ref in refs and resolve(root, ref) == refs[ref], STALE)
        _layout(root, refs[ref])
        git(root, "switch", "-q", "--no-guess", branch)
    verify(root)


def fetch(root, state):
    _check(root, state)
    require(state.origin and not state.merging, "共有先またはマージ状態を確認してください。")
    git(root, "fetch", "--no-tags", "--no-recurse-submodules", "origin",
        "refs/heads/*:refs/remotes/origin/*", remote=state.origin)
    tips = {oid for ref, oid in status(root).refs if ref.startswith("refs/remotes/origin/")}
    if tips:
        git(root, "lfs", "fetch", "origin", *sorted(tips), remote=state.origin)


def push(root, state):
    _check(root, state, clean=True)
    require(state.origin, "先に共有先を登録してください。")
    verify(root)
    require(dump(_layout(root, state.head)) == dump(documents(root)), STALE)
    require(text(root, "config", "--bool", "--get", "remote.origin.mirror", allowed=(0, 1)) != "true",
            "ミラー送信はサポートしていません。")
    _check(root, state, clean=True)
    # Pin the approved commit and destination. No implicit tags, other branches or force.
    git(root, "lfs", "push", "origin", state.head, remote=state.origin)
    git(root, "push", "--no-follow-tags", "--recurse-submodules=no", "origin",
        state.head + ":refs/heads/" + state.branch, remote=state.origin)


def preview(root, state, ref):
    _check(root, state, clean=True)
    require(ref in dict(state.refs), "選択したブランチがありません。")
    result, _ = preflight(root, "HEAD", ref)
    require((result["left_commit"], result["right_commit"]) == (state.head, dict(state.refs)[ref]), STALE)
    if result["state"] == "ready":
        _layout(root, result["right_commit"])
    return result


def integrate(root, state, ref, report):
    require(report["state"] == "ready" and report == preview(root, state, ref), STALE)
    # An ordinary update from origin/main should not create a spurious merge commit.
    if report["base"] == state.head:
        verify(root)
        _check(root, state, clean=True)
        git(root, "merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", report["right_commit"])
        verify(root)
        require(resolve(root, "HEAD") == report["right_commit"], STALE)
        return "updated"
    result = merge(root, ref, expected=report)
    require(result["state"] == "staged", STALE)
    return "staged"


def abort(root, state):
    _check(root, state)
    require(state.merging and all(c[1] == " " for c, _ in state.changes),
            "マージ後に別の変更があります。作業内容を確認してください。")
    plan = resolution_note(root, state)
    expected = plan["tree"] if plan else text(root, "merge-tree", "--write-tree", state.head, state.merging)
    require(expected == text(root, "write-tree"), "ステージ済みの内容がマージ時と異なるため中止できません。")
    git(root, "merge", "--abort")
    if plan:
        (_folder(root) / PLAN).unlink(missing_ok=True)
    verify(root)
