"""Phase 4. Use local Git/LFS and tiny synthetic test clips only."""
from array import array
from copy import deepcopy
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
import wave

from tests.test_team import song, author, edit_track
from tests.test_workflow import node, wav
from waveform_git import resolution, team
from waveform_git.changes import import_track
from waveform_git.history import git, resolve
from waveform_git.listen import RATE, render_preview, suggest
from waveform_git.native import encode, Invalid
from waveform_git.workspace import documents, dump, pack, read_edit, verify


def variant(root, label, name, *, new_take=False):
    git(root, "switch", "-qc", label, "main")
    if new_take:
        checkout = root / "work" / label
        edit = Path(pack(root, checkout)["edit"])
        take = checkout / "new.wav"
        wav(take, 200)
        t = read_edit(edit)
        t["children"][0]["children"][1]["props"]["source"] = str(take)
        edit.write_bytes(encode(t))
        import_track(root, edit, "t100", checkout / "base.json", apply=True)
    edit_track(root, "t100", name)
    edit_track(root, "t200", "Drum " + name)
    git(root, "add", "--", "tracks", "objects")
    git(root, "-c", "user.name=" + label, "commit", "-qm", name)


class Resolution(unittest.TestCase):
    def test_multiple_choices_and_abort(self):
        with TemporaryDirectory() as d:
            root = song(Path(d))
            team.initialize(root)
            author(root)
            git(root, "add", "--", "tracks", "objects", ".gitignore", ".gitattributes", "edit.json")
            git(root, "commit", "-qm", "initial")
            variant(root, "their-branch", "B", new_take=True)
            variant(root, "our-branch", "A")
            state = team.status(root)
            ref = "refs/heads/their-branch"
            report = team.preview(root, state, ref)
            self.assertEqual(resolution.selectable(report), ("t100", "t200"))
            self.assertEqual(resolution.history(root, report["right_commit"], "t100")[0][1], "their-branch")
            blocked = deepcopy(report)
            blocked["conflicts"].append("shared_structure")
            self.assertFalse(resolution.selectable(blocked))
            with self.assertRaises(Invalid):
                resolution.stage(root, state, ref, report, {"t100": "left"})
            self.assertEqual(team.status(root), state)
            before = git(root, "write-tree")
            # Discard the new LFS take on t100 but keep the other side's t200.
            picked = {"t100": "left", "t200": "right"}
            resolution.stage(root, state, ref, report, picked)
            pending = team.status(root)
            self.assertEqual(verify(root)["objects"], 1)
            self.assertFalse(any(path.startswith("objects/") for _, path in pending.changes))
            self.assertEqual(documents(root)[1]["t200"]["props"]["name"], "Drum B")
            edit_track(root, "t200", "manual")
            with self.assertRaises(Invalid):
                team.abort(root, pending)
            edit_track(root, "t200", "Drum B")
            team.abort(root, team.status(root))
            self.assertEqual(git(root, "write-tree"), before)
            # The other branch's audio is not in this checkout. Resolve it from the LFS cache.
            shared, tracks = resolution.versions(root, report)["right"]
            self.assertTrue(render_preview(root, shared, tracks["t100"], 0, .08, Path(d) / "sample.wav"))
            resolution.stage(root, state, ref, report, {"t100": "right", "t200": "base"})
            pending = team.status(root)
            self.assertEqual(verify(root)["objects"], 2)
            self.assertEqual(documents(root)[1]["t200"]["props"]["name"], "Drums")
            team.commit(root, pending, "chosen")
            self.assertEqual(git(root, "show", "-s", "--format=%P").decode().split(),
                             [state.head, report["right_commit"]])
            self.assertFalse((root / ".git" / team.PLAN).exists())
            with self.assertRaises(Invalid):
                resolution.stage(root, state, ref, report, picked)
            self.assertTrue(team.status(root).clean)
            self.assertNotEqual(resolve(root, "HEAD"), report["right_commit"])


class Audition(unittest.TestCase):
    def test_audio_timing_and_float(self):
        with TemporaryDirectory() as d:
            root = song(Path(d))
            shared, tracks = documents(root)
            track = tracks["t100"]
            edited = deepcopy(track)
            clip = edited["children"][1]
            clip["props"]["start"] = .02
            h = clip["props"]["source"]["sha256"]
            self.assertEqual(suggest([(shared, track), (shared, edited)]), 0)
            from waveform_git.workspace import digest
            for fmt, bits, raw in [(1, 24, b"\0\0\x40" * 4410), (3, 32, struct.pack("<f", .5) * 4410)]:
                path = Path(d) / f"take{bits}.wav"
                width = bits // 8
                path.write_bytes(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36+len(raw), b"WAVE",
                                             b"fmt ", 16, fmt, 1, RATE, RATE*width, width, bits,
                                             b"data", len(raw)) + raw)
                sha = digest(path.read_bytes())
                clip["props"]["source"]["sha256"] = sha
                out = Path(d) / f"out{bits}.wav"
                self.assertTrue(render_preview(root, shared, edited, 0, .2, out, {sha: path}))
                with wave.open(str(out)) as w:
                    self.assertEqual(w.getnframes(), 8820)
                    pcm = array("h", w.readframes(8820))
                    if sys.byteorder != "little":
                        pcm.byteswap()
                    self.assertEqual(pcm[882*2], 8192)
                    self.assertFalse(any(pcm[:882*2]))
                    self.assertFalse(any(pcm[5292*2:]))
                clip["props"]["source"]["sha256"] = h
                with self.assertRaisesRegex(Invalid, "mismatch"):
                    render_preview(root, shared, edited, 0, .2, Path(d)/"wrong.wav", {h:path})

    def test_export_uses_song_clock(self):
        with TemporaryDirectory() as d:
            root = song(Path(d))
            shared, tracks = documents(root)
            source, dest = Path(d) / "mix.wav", Path(d) / "cut.wav"
            with wave.open(str(source), "wb") as w:
                w.setparams((2, 2, RATE, RATE, "NONE", ""))
                w.writeframes(b"\0" * (RATE * 2) + struct.pack("<hh", -10000, 6000) * (RATE // 2))
            self.assertTrue(render_preview(root, shared, tracks["t100"], .5, .1, dest, bounce=source))
            with wave.open(str(dest), "rb") as w:
                self.assertEqual(w.readframes(RATE), struct.pack("<hh", -5000, 3000) * (RATE // 10))

    def test_midi_reference_and_bounds(self):
        with TemporaryDirectory() as d:
            root = song(Path(d))
            shared, _ = documents(root)
            midi = node("TRACK", node("MIDICLIP", node("NOTE", p=60, v=80, b=2., l=.5),
                                      id=5, start=4., length=2., offset=0.))
            moved = deepcopy(midi)
            moved["children"][0]["children"][0]["props"]["v"] = 90
            self.assertEqual(suggest([(shared, midi), (shared, moved)]), 4.)
            self.assertFalse(render_preview(root, shared, midi, 4, .8, Path(d)/"silence.wav"))
            self.assertTrue(render_preview(root, shared, midi, 5, .2, Path(d)/"notes.wav"))
            with self.assertRaises(Invalid):
                render_preview(root, shared, midi, 0, 16, Path(d)/"long.wav")
