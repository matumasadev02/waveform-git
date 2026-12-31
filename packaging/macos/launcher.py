"""Finder entry point for the standalone macOS application."""
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox

import certifi
from waveform_git.gui import App


def setup_environment():
    # Apps started by Finder don't normally inherit Homebrew's shell profile.
    paths = ["/opt/homebrew/bin", "/usr/local/bin", *os.get_exec_path()]
    os.environ["PATH"] = os.pathsep.join(dict.fromkeys(p for p in paths if p))
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())


def missing_tools():
    missing = []
    for name, command in (
        ("Git", ["git", "--version"]),
        ("Git LFS", ["git", "lfs", "version"]),
        ("Git Credential Manager", ["git", "credential-manager", "--version"]),
    ):
        try:
            subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                           check=True, timeout=12)
        except (OSError, subprocess.SubprocessError):
            missing.append(name)
    return missing


def main():
    setup_environment()
    root = tk.Tk()
    root.withdraw()
    app = App(root)
    if sys.argv[1:] == ["--self-test"]:
        # Run from the final archive with a minimal PATH and disposable HOME.
        assert getattr(sys, "frozen", False)
        assert Path(certifi.where()).is_file()
        assert ssl.create_default_context().cert_store_stats()["x509_ca"] > 0
        root.update_idletasks()
        root.deiconify()
        root.update()
        app.connect()
        root.update()
        assert app.connection is not None
        app.connection.address.set("https://git.example.org/example/demo.git")
        app.connection.username.set("demo")
        root.update()
        app.connection.close()
        assert app.connection is None
        app.close()
        print("OK: bundled Python, Tk, TLS trust store and connection window")
        return
    root.deiconify()

    def check_dependencies():
        missing = missing_tools()
        if missing:
            messagebox.showwarning(
                "Waveform Git",
                "共有に必要なツールを確認できません。\n\n" + "\n".join(missing)
                + "\n\nインストール後にアプリを開き直してください。ローカル編集は続行できます。",
                parent=root,
            )

    root.after(200, check_dependencies)
    root.mainloop()


if __name__ == "__main__":
    main()
