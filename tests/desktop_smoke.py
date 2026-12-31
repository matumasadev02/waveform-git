"""Run explicitly with a desktop-capable Python. No player or real media is opened."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from tkinter import Tk
from unittest.mock import patch

from waveform_git.gui import App
from waveform_git.listen import Player
from waveform_git.native import encode
from waveform_git.workspace import read_edit, split, documents
from tests.test_workflow import wav, demo


def wait(app):
    deadline = monotonic() + 35
    while app.busy:
        assert monotonic() < deadline
        app.window.update()
        sleep(.02)
    app.window.update()


def main():
    window = Tk()
    # Aqua may defer virtual selection events on a withdrawn window.
    if sys.platform != "darwin":
        window.withdraw()
    app = App(window)
    window.update()
    with patch("waveform_git.gui.messagebox.showerror") as error, \
            patch("waveform_git.gui.open_directory") as launcher, TemporaryDirectory() as tmp:
        folder = Path(tmp)
        take = folder / "take.wav"
        wav(take)
        edit = folder / "test.tracktionedit"
        edit.write_bytes(encode(demo(take)))
        repo = folder / "song"
        split(edit, repo)
        app.load(repo)
        wait(app)
        assert not error.called, error.call_args
        app.export.invoke()
        wait(app)
        launcher.assert_called_once()
        work = app.delivery / "Session.tracktionedit"
        tree = read_edit(work)
        tree["children"][0]["children"][1]["props"]["start"] = 0.2
        work.write_bytes(encode(tree))
        app.rows.selection_set("t100")
        deadline = monotonic() + 5
        while not app.preview.instate(["!disabled"]):
            window.update()
            assert monotonic() < deadline, (app.rows.selection(), app.status.get(), app.preview.state())
            sleep(.02)
        with patch.object(app, "edit_path", return_value=str(work)) as pick:
            app.preview.invoke()
            pick.assert_called_once()
            wait(app)
        assert app.pending and not error.called, (error.call_args, app.status.get(), app.detail.get())
        app.listen.invoke()
        view = app.review_window
        assert view.key == "t100"
        with patch.object(Player, "play") as play:
            view.start.set("0")
            view.length.set("3")
            for side in ("base", "right"):
                if side == "right":
                    with patch("tkinter.filedialog.askopenfilename", return_value=str(take)):
                        view.wav_buttons[side].invoke()
                    assert view.bounces[view.key, side] == take
                view.cards[side][3].invoke()
                deadline = monotonic() + 15
                while view.rendering:
                    assert monotonic() < deadline
                    window.update()
                    sleep(.02)
                assert view.active == side, view.message.get()
                assert play.call_args.args[0].is_file()
                view.stop()
            assert play.call_count == 2
            view.wav_buttons["right"].invoke()
            assert not view.bounces
        cache = Path(view.temp.name)
        view.close()
        assert not cache.exists()
        app.apply.invoke()
        wait(app)
        assert not error.called, error.call_args
        assert documents(repo)[1]["t100"]["children"][1]["props"]["start"] == .2
    app.close()
    print("Desktop smoke test OK")


if __name__ == "__main__":
    main()
