"""Build and test a standalone x64 Windows ZIP using the active Python."""
from importlib.metadata import distribution
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[2]


def notices(app):
    dest = app / "notices"
    dest.mkdir()
    base = Path(sys.base_prefix)
    shutil.copyfile(base / "LICENSE.txt", dest / "Python.txt")
    for folder in ("tcl8.6", "tk8.6"):
        path = base / "tcl" / folder / "license.terms"
        if path.is_file():
            shutil.copyfile(path, dest / (folder + ".txt"))
    dist = distribution("pyinstaller")
    license_file = next(f for f in dist.files if f.name.lower() == "copying.txt")
    shutil.copyfile(dist.locate_file(license_file), dest / "PyInstaller.txt")


def build():
    if sys.platform != "win32" or platform.machine().lower() != "amd64" or sys.maxsize <= 2**32:
        raise SystemExit("Use 64-bit Python on Windows x64")
    os.chdir(ROOT)
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        folder = Path(tmp)
        app = folder / "Waveform-Git"
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--noupx", "--windowed", "--onedir",
            "--name", app.name, "--paths", str(ROOT), "--distpath", str(folder),
            "--specpath", str(folder), "--workpath", str(folder / "build"),
            "packaging/windows/launcher.py",
        ], check=True)
        subprocess.run([sys.executable, "packaging/bundle_git.py", str(app)], check=True)
        notices(app)
        archive = folder / "Waveform-Git-Windows-x64.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(app.rglob("*")):
                if p.is_file():
                    z.write(p, p.relative_to(folder))
        # Test exactly what a recipient gets, without any Git installation on PATH.
        with zipfile.ZipFile(archive) as z:
            extracted = folder / "test path"
            z.extractall(extracted)
        system = Path(os.environ["SystemRoot"])
        env = dict(os.environ, PATH=os.pathsep.join([str(system / "System32"), str(system)]))
        subprocess.run([str(extracted / app.name / "Waveform-Git.exe"), "--self-test"],
                       check=True, env=env, cwd=extracted, timeout=120)
        result = archive.replace(out / archive.name)
        with result.open("rb") as f:
            print(hashlib.file_digest(f, "sha256").hexdigest(), result)


if __name__ == "__main__":
    build()
