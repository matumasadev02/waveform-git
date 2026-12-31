"""Exercise the Git window locally with a tiny artificial song and a bare remote."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from tkinter import Tk
from unittest.mock import patch

from tests.test_team import song, edit_track
from waveform_git.gui import App
from waveform_git.history import git, resolve


def wait(app, errors):
    end = monotonic() + 180
    while app.busy or (app.git_window and app.git_window.busy):
        assert monotonic() < end, "Timeout"
        app.window.update()
        sleep(.04)
    app.window.update()
    assert not errors.called, errors.call_args


def main():
    win = Tk()
    win.withdraw()
    app = App(win)
    with TemporaryDirectory() as directory, patch("tkinter.messagebox.showerror") as errors, \
            patch("tkinter.messagebox.askyesno", return_value=True):
        folder = Path(directory)
        root, remote = song(folder), folder / "origin.git"
        git(folder, "init", "-q", "--bare", "-b", "main", str(remote))
        app.load(root)
        wait(app, errors)
        app.share.invoke()
        wait(app, errors)
        panel = app.git_window
        def invoke(mode):
            btn, = [button for name, button in panel.controls if name == mode]
            assert btn.instate(["!disabled"]), (mode, panel.notice.get())
            btn.invoke()
            wait(app, errors)
        invoke("init")
        git(root, "config", "--local", "commit.gpgSign", "false")
        with patch.object(panel, "ask", side_effect=["rehearsal", "demo@example.invalid"]):
            invoke("repo")
        assert "rehearsal <demo@example.invalid>" in panel.author_label.get()
        panel.subject.set("最初の版")
        invoke("commit")
        assert panel.state.clean
        with patch.object(panel, "ask", return_value=str(remote)):
            invoke("register")
        with patch("tkinter.messagebox.askyesno", return_value=False):
            invoke("push")
            assert not git(remote, "branch")
        invoke("push")
        assert resolve(remote, "main") == panel.state.head
        with patch.object(panel, "ask", return_value="edit/bass"):
            invoke("clean")
        assert panel.state.branch == "edit/bass"
        edit_track(root, "t100", "Bass 2")
        invoke("reload")
        assert "Bass 2" in panel.files.get("1.0", "end")
        panel.subject.set("Bass test")
        invoke("commit")
        desired = panel.state.head
        invoke("switch")
        assert panel.state.branch == "main"
        panel.target.set(next(label for label, ref in panel.options.items() if ref == "refs/heads/edit/bass"))
        invoke("preview")
        assert panel.plan[1]["state"] == "ready"
        assert "Bass 2" in panel.review.get("1.0", "end")
        invoke("listen")
        panel.review_window.close()
        invoke("merge")
        assert panel.state.head == desired
        invoke("fetch")
        # Two edits to the same track. Try a resolution, then roll it back.
        with patch.object(panel, "ask", return_value="edit/other"):
            invoke("clean")
        edit_track(root, "t100", "Bass 3")
        invoke("reload")
        panel.subject.set("other")
        invoke("commit")
        other = panel.state.head
        panel.current.set("main")
        invoke("switch")
        edit_track(root, "t100", "Bass 4")
        invoke("reload")
        panel.subject.set("main")
        invoke("commit")
        current = panel.state.head
        panel.target.set(next(label for label, ref in panel.options.items() if ref == "refs/heads/edit/other"))
        invoke("preview")
        assert panel.compare_btn.cget("text") == "競合を解決"
        invoke("listen")
        review = panel.review_window
        assert review.apply.instate(["disabled"]) and review.key == "t100"
        assert review.logs["right", "t100"][0][1] == "rehearsal"
        review.cards["right"][4].invoke()
        review.apply.invoke()
        wait(app, errors)
        assert panel.state.merging == other and "Bass 3" in panel.files.get("1.0", "end")
        invoke("abort")
        assert panel.state.clean and panel.state.head == current
        invoke("close")
        assert app.rows.item("t100", "values")[1] == "Bass 4"
        app.close()
    print("Git desktop smoke OK")


if __name__ == "__main__":
    main()
