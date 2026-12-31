"""Keep packaged Git, LFS and GCM together without changing the user's PATH."""
import os
from pathlib import Path
import sys


def root():
    if not getattr(sys, "frozen", False):
        return None
    directory = Path(sys.executable).resolve().parent
    if sys.platform == "darwin":
        directory = directory.parent / "Resources"
    return directory / "portable-git"


def executable(env, bundle=None):
    directory = root() if bundle is None else Path(bundle)
    if directory is None:
        return "git"
    win = os.name == "nt"
    prefix = directory / "ucrt64" if win else directory
    core = prefix / "libexec" / "git-core"
    binary = directory / ("cmd/git.exe" if win else "bin/git")
    required = [binary, core / ("git-lfs.exe" if win else "git-lfs"),
                prefix / "bin/git-credential-manager.exe" if win else core / "git-credential-manager",
                directory / "etc/gitconfig"]
    for path in required:
        if not path.is_file():
            raise FileNotFoundError(f"同梱ツールが見つかりません。ZIPをフォルダーごと展開してください。 {path.name}")
    tools = [binary.parent, core]
    if win:
        tools.extend((prefix / "bin", directory / "usr/bin"))
    env["PATH"] = os.pathsep.join([str(p) for p in tools] + [p for p in os.get_exec_path(env) if p])
    env["GIT_EXEC_PATH"] = str(core)
    env["GIT_TEMPLATE_DIR"] = str(prefix / "share/git-core/templates")
    env["GIT_CONFIG_SYSTEM"] = str(directory / "etc/gitconfig")
    if not win:
        env["PREFIX"] = str(directory)
        if "SSL_CERT_FILE" in env:
            env.setdefault("GIT_SSL_CAINFO", env["SSL_CERT_FILE"])
    return str(binary)


def open_preset(app):
    """Optional plain HTTPS song address next to a distributed app. Never log in automatically."""
    from . import forgejo
    from .native import Invalid

    if not getattr(sys, "frozen", False):
        return
    exe = Path(sys.executable).resolve()
    folder = exe.parents[3] if sys.platform == "darwin" else exe.parent
    preset = folder / "waveform-git-url.txt"
    try:
        if preset.is_symlink() or not preset.is_file() or preset.stat().st_size > 1024:
            return
        url = forgejo.address(preset.read_text(encoding="utf-8-sig"))
        if forgejo.lookup(url):
            return
    except (OSError, ValueError, Invalid):
        return
    app.connect()
    if app.connection:
        app.connection.address.set(url)
        app.connection.entry.focus_set()


def prepare_app():
    if os.name == "nt" and getattr(sys, "frozen", False):
        # Do not inject PyInstaller's DLLs into Git for Windows and its helpers.
        import ctypes
        if not ctypes.windll.kernel32.SetDllDirectoryW(None):
            raise ctypes.WinError()


def self_test():
    """Exercise the packaged binaries, Git hooks and a local LFS round trip."""
    from tempfile import TemporaryDirectory
    from .history import git
    assert root() is not None
    with TemporaryDirectory(prefix="Waveform Git ") as tmp:
        base = Path(tmp)
        env = os.environ.copy()
        tool = executable(env)
        assert Path(tool).is_absolute()
        assert Path(git(base, "--exec-path").decode().strip()).resolve() == Path(env["GIT_EXEC_PATH"]).resolve()
        for args, version in [(("--version",), "2.56.1"), (("lfs", "version"), "3.8.1"),
                              (("credential-manager", "--version"), "2.9.1")]:
            actual = git(base, *args).decode().strip()
            assert version in actual, actual
            if sys.stdout:
                print(actual, flush=True)
        remote = base / "remote.git"
        one = base / "one"
        two = base / "two"
        git(base, "init", "-q", "-b", "main", "--bare", str(remote))
        git(base, "init", "-q", "-b", "main", str(one))
        git(one, "lfs", "install", "--local")
        (one / ".gitattributes").write_text("objects/** filter=lfs diff=lfs merge=lfs -text\n", encoding="ascii")
        item = one / "objects/demo"
        item.parent.mkdir()
        item.write_bytes(b"local smoke test\n" * 256)
        git(one, "add", "--", ".gitattributes", "objects")
        git(one, "-c", "user.name=demo", "-c", "user.email=demo@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-qm", "Test")
        assert git(one, "show", "HEAD:objects/demo").startswith(b"version https://git-lfs.")
        git(one, "remote", "add", "origin", str(remote))
        git(one, "push", "origin", "main")
        git(base, "clone", "--no-checkout", str(remote), str(two))
        git(two, "lfs", "install", "--local")
        git(two, "restore", "--source=HEAD", "--staged", "--worktree", "--", ".")
        assert item.read_bytes() == (two / "objects/demo").read_bytes()
        if sys.stdout:
            print("Bundled Git/LFS/GCM and local push/clone OK", flush=True)
