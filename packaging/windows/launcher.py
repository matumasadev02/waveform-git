"""Windows entry point for the portable desktop application."""
import os
import sys
import tkinter as tk
from tkinter import messagebox

from waveform_git import portable
from waveform_git.gui import App


def main():
    portable.prepare_app()
    root = tk.Tk()
    root.withdraw()
    if sys.argv[1:] == ["--self-test"]:
        try:
            app = App(root)
            root.update_idletasks()
            portable.self_test()
            app.close()
        except Exception:
            # A windowed test cannot rely on a console or an interactive dialog.
            import tempfile
            import traceback
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                             prefix="waveform-self-test-", suffix=".log") as log:
                traceback.print_exc(file=log)
            return 1
        return 0
    try:
        portable.executable(os.environ.copy())
    except OSError as exc:
        messagebox.showerror("Waveform Git", str(exc), parent=root)
        root.destroy()
        return 1
    app = App(root)
    root.deiconify()
    root.after(180, portable.open_preset, app)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
