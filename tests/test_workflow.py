"""Small synthetic Waveform-like fixtures. No user audio or network required."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import wave

from waveform_git.changes import import_track
from waveform_git.cli import main
from waveform_git.history import diff, git, merge, preflight
from waveform_git.native import Invalid, count, decode, encode, walk
from waveform_git.workspace import (documents, dump, pack, read_edit, split, verify)


def node(tag, *children, **props):
    return {"type": tag, "props": props, "children": list(children)}


def demo(path):
    return node("EDIT",
                node("TRACK",
                     node("PLUGIN", id=800, state={"raw": "CAABAv8="}),
                     node("AUDIOCLIP", id=801, source=str(path), start=0.0, length=0.1),
                     node("AUDIOCLIP", id=802, source=str(path), start=1.0, length=0.1),
                     name="ギター", id={"i64": 100}, solo=False),
                node("TRACK", node("MIDICLIP", node("NOTE", v=80), id=803),
                     id={"i64": 200}, name="Drums"),
                node("TEMPOSEQUENCE", node("TEMPO", bpm=120.0)),
                projectID="0/probe", appVersion="Waveform 14.1.27", large={"i64": 2**55},
                signed=-100, active=True, undefined={"raw": "CQ=="}, blank={"raw": ""})


def wav(path, sample=1):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 48000, 4800, "NONE", ""))
        out.writeframes(bytes([sample, 0]) * 4800)


class Codec(unittest.TestCase):
    def test_compressed_length_and_types(self):
        self.assertEqual(count(0), b"\0")
        self.assertEqual(count(256), b"\2\0\1")
        edit = demo("a.wav")
        edit["props"]["text"] = "あ" * 512
        data = encode(edit)
        self.assertEqual(decode(data), edit)
        self.assertEqual(encode(decode(data)), data)

    def test_reject_partial_or_unknown(self):
        data = encode(demo("a.wav"))
        for bad in (b"", b"other", data[:-1], data + b".", b"EDIT\0\x81",
                    data.replace(b"Waveform 14", b"Waveform 13")):
            with self.assertRaises(Invalid):
                decode(bad)


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = self.folder = Path(tmp.name)
        self.root = folder / "song"
        self.file = folder / "test.tracktionedit"
        self.media = folder / "audio.wav"
        wav(self.media)
        self.raw = encode(demo(self.media))
        self.file.write_bytes(self.raw)
        self.stats = split(self.file, self.root)
        self.output = folder / "録音用"
        self.edit = self.output / "Session.tracktionedit"
        self.base = self.output / "base.json"

    def prepare(self):
        pack(self.root, self.output)
        return read_edit(self.edit)

    def init_git(self):
        git(self.root, "init", "-qb", "main")
        for k, v in (("user.name", "test"), ("user.email", "test@example.invalid"),
                     ("commit.gpgSign", "false"), ("core.hooksPath", "unused")):
            git(self.root, "config", k, v)
        # Ordinary Git blobs here. Real LFS is tested with the local song copy.
        attrs = self.root / ".gitattributes"
        attrs.write_bytes(attrs.read_bytes().replace(b"filter=lfs diff=lfs merge=lfs", b"-merge"))
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")

    def test_lossless_and_portable(self):
        original = pack(self.root, self.folder / "original", original=True)
        self.assertEqual(Path(original["edit"]).read_bytes(), self.raw)
        self.assertEqual(self.stats["objects"], 1)
        self.assertNotIn(str(self.folder), str(documents(self.root)))
        tree = self.prepare()
        paths = [Path(n["props"]["source"]) for n in walk(tree) if n["type"] == "AUDIOCLIP"]
        self.assertEqual(paths[0], paths[1])
        self.assertTrue(paths[0].is_relative_to(self.output))
        self.assertEqual(paths[0].read_bytes(), self.media.read_bytes())
        self.assertFalse(import_track(self.root, self.edit, "t100", self.base)["changed"])
        self.assertEqual(self.file.read_bytes(), self.raw)

    def test_moved_clip_and_ignored_plugin(self):
        tree = self.prepare()
        original = documents(self.root)
        tree["children"][0]["children"][0]["props"]["volume"] = 0.9
        tree["children"][0]["children"][1]["props"]["start"] = 0.25
        tree["children"][1]["children"][0]["children"][0]["props"]["v"] = 90
        self.edit.write_bytes(encode(tree))
        preview = import_track(self.root, self.edit, "t100", self.base)
        self.assertTrue(preview["ignored_settings"])
        self.assertEqual(preview["delta"]["moves"], [{"id": 801, "from": 0.0, "to": 0.25}])
        self.assertEqual(documents(self.root), original)
        import_track(self.root, self.edit, "t100", self.base, apply=True, expected=preview)
        shared, tracks = documents(self.root)
        self.assertEqual(shared, original[0])
        self.assertEqual(tracks["t200"], original[1]["t200"])
        self.assertNotIn("volume", tracks["t100"]["children"][0]["props"])
        with self.assertRaisesRegex(Invalid, "stale"):
            import_track(self.root, self.edit, "t100", self.base, apply=True)
        import_track(self.root, self.edit, "t200", self.base, apply=True)
        self.assertEqual(verify(self.root)["notes"], 1)

    def test_recording_and_preview_pin(self):
        tree = self.prepare()
        new = self.output / "take.wav"
        wav(new, 2)
        tree["children"][0]["children"][1]["props"]["source"] = str(new)
        self.edit.write_bytes(encode(tree))
        planned = import_track(self.root, self.edit, "t100", self.base)
        self.assertTrue(planned["changed"])
        wav(new, 3)
        with self.assertRaisesRegex(Invalid, "Preview"):
            import_track(self.root, self.edit, "t100", self.base, apply=True, expected=planned)
        self.assertEqual(verify(self.root)["objects"], 1)
        import_track(self.root, self.edit, "t100", self.base, apply=True)
        self.assertEqual(verify(self.root)["objects"], 2)
        with self.assertRaisesRegex(Invalid, "changed"):
            pack(self.root, self.folder / "bad-original", original=True)

    def test_safety_and_incompatible_edits(self):
        data = self.prepare()
        for what in ("foreign", "tempo", "id", "outside", "erase"):
            with self.subTest(what=what):
                tree = decode(encode(data))
                if what == "foreign":
                    tree["props"]["projectID"] = "other"
                if what == "tempo":
                    tree["children"][2]["children"][0]["props"]["bpm"] = 140.0
                if what == "id":
                    tree["children"][0]["children"][1]["props"]["id"] = 803
                if what == "outside":
                    tree["children"][0]["children"][1]["props"]["source"] = str(self.media)
                if what == "erase":
                    del tree["children"][0]["children"][1:]
                self.edit.write_bytes(encode(tree))
                with self.assertRaises(Invalid):
                    import_track(self.root, self.edit, "t100", self.base, apply=True)
                self.assertEqual(verify(self.root)["audio"], 2)

    def test_bad_audio_and_never_overwrite(self):
        self.prepare()
        with self.assertRaises(Invalid):
            pack(self.root, self.output)
        with self.assertRaises(Invalid):
            split(self.file, self.root)
        file = next((self.root / "objects").glob("*/*"))
        file.write_bytes(b"version https://git-lfs.github.com/spec/v1\n")
        with self.assertRaisesRegex(Invalid, "LFS"):
            verify(self.root)
        file.write_bytes(b"damaged")
        with self.assertRaisesRegex(Invalid, "mismatch"):
            pack(self.root, self.folder / "fail")
        self.assertFalse((self.folder / "fail").exists())

    def test_cli(self):
        out = StringIO()
        with redirect_stdout(out):
            code = main(["inspect", str(self.file), "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["tracks"][0]["key"], "t100")

    def test_git_parallel_branches(self):
        self.init_git()
        for name, key, value in (("one", "t100", "left"), ("two", "t200", "right"),
                                 ("alternate", "t100", "alt")):
            git(self.root, "switch", "-qc", name, "main")
            track = documents(self.root)[1][key]
            track["props"]["name"] = value
            (self.root / "tracks" / (key + ".json")).write_bytes(dump(track))
            git(self.root, "commit", "-qam", name)
        git(self.root, "switch", "-q", "one")
        before = git(self.root, "write-tree")
        report = merge(self.root, "alternate")
        self.assertEqual(report["conflicts"], ["same_track:t100"])
        self.assertEqual(before, git(self.root, "write-tree"))
        self.assertEqual(preflight(self.root, "one", "two")[0]["state"], "ready")
        self.assertEqual(merge(self.root, "two")["state"], "staged")
        self.assertEqual(set(diff(self.root, "main")["tracks"]), {"t100", "t200"})
        git(self.root, "merge", "--abort")
        self.assertEqual(before, git(self.root, "write-tree"))
