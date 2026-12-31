"""Finder entry point for the standalone macOS application."""
import os
from pathlib import Path
import ssl
import sys
import tkinter as tk
from tkinter import messagebox

import certifi
from waveform_git.gui import App
from waveform_git import portable


def setup_environment():
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())


def main():
    setup_environment()
    root = tk.Tk()
    root.withdraw()
    app = App(root)
    try:
        portable.executable(os.environ.copy())
    except OSError as exc:
        messagebox.showerror("Waveform Git", str(exc), parent=root)
        app.close()
        return
    if sys.argv[1:] == ["--self-test"]:
        portable.self_test()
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
    root.after(180, portable.open_preset, app)
    root.mainloop()


if __name__ == "__main__":
    main()
