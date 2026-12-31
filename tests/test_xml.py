"""Save variants produced by the Waveform 14.1.27 desktop round trip."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.sax.saxutils import quoteattr

from tests.test_workflow import node, wav
from waveform_git.changes import import_track
from waveform_git.native import Invalid, encode
from waveform_git.workspace import describe, documents, dump, pack, read_edit, split, verify
from waveform_git.xml_edit import decode_xml


class XMLSave(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        sample = directory / "a.wav"
        wav(sample)
        raw = node("EDIT",
                   node("TRACK", node("PLUGIN", id=800, state="keep"),
                        node("AUDIOCLIP", id={"i64": 801}, source=str(sample),
                             start=23.647058823529413, length=22.941176000000127, disabled=False),
                        id=100, name="Bass"),
                   node("TRACK", node("MIDICLIP", node("SEQUENCE", node("NOTE", p=60, v=90)),
                                      id=803), id=200),
                   node("TEMPOSEQUENCE", node("TEMPO", bpm=170.0)),
                   appVersion="Waveform 14.1.27", projectID="0/test", creationTime={"i64": 2345678901234})
        original = directory / "base.tracktionedit"
        original.write_bytes(encode(raw))
        self.root = directory / "song"
        split(original, self.root)
        checkout = directory / "コピー & test"
        pack(self.root, checkout)
        self.edit, self.base = checkout / "Session.tracktionedit", checkout / "base.json"
        self.source = next(checkout.rglob("*.wav"))
        self.xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<EDIT appVersion="Waveform 14.1.27" projectID={quoteattr(str(self.edit.resolve()))} creationTime="2345678901234">
  <TEMPOSEQUENCE><TEMPO bpm="170.0"/></TEMPOSEQUENCE>
  <TRACK id="100" name="Bass">
    <AUDIOCLIP id="801" source={quoteattr(str(self.source))} disabled="0"
               length="22.94117600000013" start="23.64705882352941"/>
    <PLUGIN id="800" base64:layout="opaque" state="changed"/>
  </TRACK>
  <TRACK id="200"><MIDICLIP id="803"><SEQUENCE><NOTE p="60" v="90"/></SEQUENCE>
    <PATTERNGENERATOR><PROGRESSION/></PATTERNGENERATOR>
  </MIDICLIP></TRACK>
</EDIT>"""
        self.edit.write_text(self.xml, encoding="utf-8-sig")

    def compare(self, key="t100", **kwargs):
        return import_track(self.root, self.edit, key, self.base, **kwargs)

    def test_xml_only_save_is_clean(self):
        self.assertFalse(self.compare()["changed"])
        self.assertFalse(self.compare("t200")["changed"])
        with self.assertRaisesRegex(Invalid, "performance only"):
            self.compare(include_settings=True)
        with self.assertRaises(Invalid):
            split(self.edit, self.edit.parent / "song")

    def test_move_and_repack(self):
        before = documents(self.root)
        self.edit.write_text(self.xml.replace("23.64705882352941", "22.58823529411765"), encoding="utf8")
        plan = self.compare()
        self.assertEqual(plan["delta"]["modified"], [801])
        self.assertTrue(self.compare(apply=True, expected=plan)["applied"])
        before[1]["t100"]["children"][1]["props"]["start"] = 22.58823529411765
        self.assertEqual(dump(documents(self.root)), dump(before))
        output = pack(self.root, self.root / "work" / "B")
        saved = read_edit(Path(output["edit"]))
        self.assertEqual(saved["props"]["projectID"], "0/test")
        self.assertEqual(saved["children"][0]["children"][0]["props"]["state"], "keep")
        self.assertEqual(verify(self.root)["objects"], 1)
        with self.assertRaisesRegex(Invalid, "stale"):
            self.compare()

    def test_midi_and_new_note(self):
        notes = '<NOTE p="60" v="75"/><NOTE p="61" v="85" b="2.0" l="0.25"/>'
        self.edit.write_text(self.xml.replace('<NOTE p="60" v="90"/>', notes), encoding="utf8")
        self.assertTrue(self.compare("t200", apply=True)["applied"])
        seq = documents(self.root)[1]["t200"]["children"][0]["children"]
        self.assertEqual(len(seq), 1)
        self.assertEqual(seq[0]["children"][0]["props"]["v"], 75)
        self.assertEqual(seq[0]["children"][1]["props"], {"p": 61, "v": 85, "b": 2.0, "l": .25})

    def test_wrong_checkout_or_changed_timing(self):
        before = dump(documents(self.root))
        for old, new in (("2345678901234", "1234"), ("Session.tracktionedit", "Other.tracktionedit"),
                         ('id="200"', 'id="201"'), ('bpm="170.0"', 'bpm="169.0"'),
                         ('id="803"', 'id="801"'), ('disabled="0"', 'disabled="oops"'),
                         ('start="23.64705882352941"', 'start="NaN"')):
            with self.subTest(new=new):
                self.edit.write_text(self.xml.replace(old, new), encoding="utf8")
                with self.assertRaises(ValueError):
                    self.compare(apply=True)
                self.assertEqual(dump(documents(self.root)), before)
        self.edit.write_text(self.xml, encoding="utf8")
        wrong = self.root / "wrong.json"
        wrong.write_bytes(self.base.read_bytes())
        with self.assertRaisesRegex(Invalid, "identity"):
            import_track(self.root, self.edit, "t100", wrong)

    def test_midi_audio_output_warning(self):
        edit = read_edit(self.edit)
        track = edit["children"][2]
        track["children"].append(node("OUTPUTDEVICES", node("DEVICE", name="(default audio output)")))
        track["children"].append(node("PLUGIN", type="volume"))
        self.assertTrue(describe(edit)["tracks"][1]["midi_check"])
        track["children"].append(node("PLUGIN", type="sampler"))
        self.assertNotIn("midi_check", describe(edit)["tracks"][1])

    def test_malformed_or_unsafe_xml(self):
        for data in (b'<!DOCTYPE EDIT [<!ENTITY a "oops">]><EDIT/>',
                     b'<EDIT appVersion="Waveform 13.1"/>', b'<EDIT><a>', b'<EDIT>text</EDIT>',
                     b'<EDIT appVersion="Waveform 14.1">' + b"<a>" * 98 + b"</a>" * 98 + b"</EDIT>"):
            with self.assertRaises(Invalid):
                decode_xml(data)
