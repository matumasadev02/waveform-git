#!/bin/bash
# Run from the repository root on a native macOS host.
set -euo pipefail
arch=$(uname -m)
[[ $arch = arm64 || $arch = x86_64 ]]
python3 packaging/macos/icon.py
iconutil -c icns build/Waveform.iconset -o build/Waveform.icns
python3 -m PyInstaller --noconfirm --windowed --onedir --noupx \
    --name "Waveform Git" --paths "$PWD" --target-architecture "$arch" \
    --osx-bundle-identifier org.waveformgit.desktop --icon "$PWD/build/Waveform.icns" \
    --collect-data certifi --specpath build packaging/macos/launcher.py
app="dist/Waveform Git.app"
resources="$app/Contents/Resources"
python3 - "$resources" <<'PY'
from importlib.metadata import distribution
import sysconfig
from pathlib import Path
import sys
import shutil
out = Path(sys.argv[1]) / "Notices"
out.mkdir()
license_file = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
if license_file.exists():
    shutil.copyfile(license_file, out / "Python.txt")
for pkg in ("pyinstaller", "certifi"):
    dist = distribution(pkg)
    for file in dist.files or ():
        if file.name.lower().startswith(("license", "copying")):
            shutil.copyfile(dist.locate_file(file), out / (pkg + "-" + file.name))
PY
python3 packaging/bundle_git.py "$resources"
codesign --force --sign - --timestamp=none "$app"
codesign --verify --deep --strict --verbose=2 "$app"
bundle="dist/Waveform-Git-macOS-$arch.zip"
ditto -c -k --keepParent --norsrc "$app" "$bundle"
tmp=$(mktemp -d)
ditto -x -k "$bundle" "$tmp"
restored="$tmp/Waveform Git.app"
codesign --verify --deep --strict --verbose=2 "$restored"
exe="$restored/Contents/MacOS/Waveform Git"
lipo "$exe" -verify_arch "$arch"
mkdir -p "$tmp/home"
env -i HOME="$tmp/home" PATH=/usr/bin:/bin:/usr/sbin:/sbin TMPDIR="$TMPDIR" \
    LANG=en_US.UTF-8 "$exe" --self-test
shasum -a 256 "$bundle"
