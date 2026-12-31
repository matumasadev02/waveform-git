"""Unit checks for the packaged Git environment without invoking system Git."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from waveform_git import portable


class PortableTests(unittest.TestCase):
    def test_source_checkout_uses_existing_git(self):
        env = {"PATH": "original"}
        with patch.object(sys, "frozen", False, create=True):
            self.assertEqual(portable.executable(env), "git")
        self.assertEqual(env, {"PATH": "original"})

    def test_frozen_app_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve() / "Waveform Git"
            with patch.object(sys, "frozen", True, create=True):
                with patch.object(sys, "platform", "darwin"), patch.object(
                        sys, "executable", str(base / "Contents/MacOS/Waveform Git")):
                    self.assertEqual(portable.root(), base / "Contents/Resources/portable-git")
                with patch.object(sys, "platform", "win32"), patch.object(
                        sys, "executable", str(base / "Waveform-Git.exe")):
                    self.assertEqual(portable.root(), base / "portable-git")

    def test_require_every_tool_and_prefer_bundle(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve() / "テスト git"
            win = os.name == "nt"
            prefix = root / "ucrt64" if win else root
            core = prefix / "libexec/git-core"
            binary = root / ("cmd/git.exe" if win else "bin/git")
            helper = prefix / "bin/git-credential-manager.exe" if win else core / "git-credential-manager"
            required = (binary, core / ("git-lfs.exe" if win else "git-lfs"), helper, root / "etc/gitconfig")
            for path in required:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            with patch.object(portable, "root", return_value=root):
                env = {"PATH": "outside"}
                self.assertEqual(portable.executable(env), str(binary))
                self.assertEqual(env["GIT_EXEC_PATH"], str(core))
                self.assertEqual(env["GIT_CONFIG_SYSTEM"], str(root / "etc/gitconfig"))
                self.assertEqual(os.get_exec_path(env)[:2], [str(binary.parent), str(core)])
                for path in required:
                    with self.subTest(path=path):
                        path.unlink()
                        with self.assertRaises(FileNotFoundError):
                            portable.executable({"PATH": "outside"})
                        path.touch()
