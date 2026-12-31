"""Prepare official portable Git with Git LFS, GCM and component notices."""
import argparse
import hashlib
from pathlib import Path
import platform
import shutil
import tarfile
import tempfile
from urllib.request import urlopen


RELEASE = "https://github.com/desktop/dugite-native/releases/download/v2.56.1-1/"
DIGESTS = {
    "macOS-arm64": "50d3cc0c2370304a137f52083912607b458fd05b2e1fed323379a8d264b5582a",
    "macOS-x64": "4522e2bdcc52c8f205f5fe561d337a24fa0a16d190ac47eb85fcc09a5fdb9da4",
    "windows-x64": "1f5d4b9bea63233fdf76edd66b5b9555da12e5ca6769fc5bed2937a7d9bd4725"
}
NOTICES = {
    "LICENSE-Git.txt": [
        "https://raw.githubusercontent.com/git/git/v2.56.1/COPYING",
        "5b2198d1645f767585e8a88ac0499b04472164c0d2da22e75ecf97ef443ab32e"
    ],
    "LICENSE-Git-LFS.txt": [
        "https://raw.githubusercontent.com/git-lfs/git-lfs/v3.8.1/LICENSE.md",
        "4fae9062ab5cdd5fb15486b728534d8aded8b4ae9d84b6d66a956f5162c366b6"
    ],
    "LICENSE-GCM.txt": [
        "https://raw.githubusercontent.com/git-ecosystem/git-credential-manager/v2.9.1/LICENSE",
        "b47f1a8a744ecdc7a3da35804f88552805d33f51a726b87a2105acdfae406b07"
    ],
    "LICENSE-Dugite.txt": [
        "https://raw.githubusercontent.com/desktop/dugite-native/43cd2448fffb0ae09d78f54c88dbe1f402fd673c/LICENSE.md",
        "db296f2f7f35bca3a174efb0eb392b3b17bd94b341851429a3dff411b1c2fc73"
    ]
}


def fetch(cache, name, url, expected):
    path = cache / name
    if not path.is_file():
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            downloaded = Path(tmp) / name
            with urlopen(url, timeout=120) as remote, downloaded.open("xb") as output:
                shutil.copyfileobj(remote, output)
            check(downloaded, expected)
            downloaded.rename(path)
    check(path, expected)
    return path


def check(path, expected):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"Checksum failure: {path.name}")


def install(destination, cache):
    target = {"Darwin": "macOS", "Windows": "windows"}[platform.system()]
    arch = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64"}[platform.machine().lower()]
    key = f"{target}-{arch}"
    name = f"dugite-native-v2.56.1-43cd244-{key}.tar.gz"
    cache.mkdir(parents=True, exist_ok=True)
    pkg = fetch(cache, name, RELEASE + name, DIGESTS[key])
    destination.mkdir(parents=True, exist_ok=True)
    git = destination / "portable-git"
    if git.exists():
        raise FileExistsError(git)
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        stage = Path(tmp) / "tools"
        stage.mkdir()
        with tarfile.open(pkg, "r:gz") as archive:
            archive.extractall(stage, filter="data")
        docs = stage / "notices"
        docs.mkdir(exist_ok=True)
        for label, (url, digest) in NOTICES.items():
            shutil.copyfile(fetch(cache, label, url, digest), docs / label)
        (docs / "versions.txt").write_text(
            "Dugite-native 2.56.1-1 (43cd244), Git 2.56.1, Git LFS 3.8.1, Git Credential Manager 2.9.1\n"
            "https://github.com/desktop/dugite-native/releases/tag/v2.56.1-1\n"
            "Corresponding Git source and packaging scripts: see the companion source archive.\n",
            encoding="utf-8",
        )
        stage.rename(git)
    print(f"Installed {name} in {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("destination", type=Path)
    parser.add_argument("--cache", type=Path, default=Path("build/dependency-cache"))
    args = parser.parse_args()
    install(args.destination, args.cache)
