"""Tk integration check with no real credential prompts or network calls."""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from tkinter import Tk
from unittest.mock import patch

from waveform_git import forgejo, team
from waveform_git.gui import App
from tests.test_team import song, author
from tests.test_connection import URL, HOST, TOKEN


def main():
    root = Tk()
    root.withdraw()
    app = App(root)
    failures = []
    root.report_callback_exception = lambda _kind, value, _tb: failures.append(value)

    def wait(frame):
        deadline = time.monotonic() + 60
        while frame.busy:
            assert time.monotonic() < deadline
            root.update()
            time.sleep(.03)
        root.update()
        assert not failures, failures
        assert not errors.called, errors.call_args

    with TemporaryDirectory() as folder, patch("tkinter.messagebox.showerror") as errors, \
            patch("tkinter.messagebox.askyesno", return_value=True) as confirm, \
            patch.object(forgejo, "settings_path", return_value=Path(folder)/"profiles.json"), \
            patch.object(forgejo, "_credential", return_value=TOKEN) as cred, \
            patch.object(forgejo, "_issue", return_value=TOKEN) as issue, \
            patch.object(forgejo, "identity"), patch.object(forgejo, "_probe") as probe:
        probe.return_value = forgejo.Check("player", "OK", "1 WAV", True)
        with patch.object(app, "clone_song") as clone:
            app.connect_button.invoke()
            view = app.connection
            view.address.set(URL)
            view.username.set("player")
            view.password.insert(0, "fixture-value")
            view.otp.insert(0, "123456")
            view.address.set(URL)
            assert not view.password.get() and not view.otp.get()
            view.username.set("player")
            view.password.insert(0, "fixture-value")
            confirm.return_value = False
            view.login.invoke()
            assert not cred.called and not issue.called and not view.password.get()
            confirm.return_value = True
            view.password.insert(0, "fixture-value")
            view.login.invoke()
            wait(view)
            assert not view.password.get() and issue.call_count == 1
            assert issue.call_args.args[1:] == ("fixture-value", "")
            assert view.fields["git"].get() == "OK" and view.use.instate(["!disabled"])
            view.address.set("https://other.example.invalid/a/song.git")
            assert not view.username.get() and view.use.instate(["disabled"])
            view.address.set(URL)
            assert view.username.get() == "player"
            view.test.invoke()
            wait(view)
            view.use.invoke()
            clone.assert_called_once_with(URL)
            assert app.connection is None
        local = song(Path(folder))
        team.initialize(local)
        author(local)
        app.load(local)
        wait(app)
        app.share.invoke()
        panel = app.git_window
        wait(panel)
        panel.connect_button.invoke()
        view = panel.connection
        assert view.address.get() == URL
        probe.return_value = forgejo.Check("player", "Empty", "No media", empty=True)
        view.test.invoke()
        wait(view)
        assert view.use.instate(["!disabled"])
        view.use.invoke()
        wait(panel)
        assert panel.state.origin == URL and "player" in panel.account.get()
        panel.connect_button.invoke()
        view = panel.connection
        assert view.url_box.instate(["disabled"])
        view.logout.invoke()
        wait(view)
        assert not forgejo.lookup(URL) and view.test.instate(["disabled"])
        view.close()
        assert not panel.account.get()
        panel.close()
        wait(app)
        app.close()
    print("Forgejo connection desktop OK")


if __name__ == "__main__":
    main()
