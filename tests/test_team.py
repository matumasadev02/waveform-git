"""Exercise the same operations as the Git window using real local Git and LFS."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tests.test_workflow import demo, wav
from waveform_git import team
from waveform_git.changes import import_track
from waveform_git.history import git, resolve
from waveform_git.native import Invalid, encode
from waveform_git.workspace import documents, dump, pack, read_edit, split, verify


def song(folder):
    take = folder / "音声.wav"
    wav(take)
    edit = folder / "source.tracktionedit"
    edit.write_bytes(encode(demo(take)))
    root = folder / "曲"
    split(edit, root)
    return root


def author(root):
    team.set_identity(root, team.status(root), "テスト", "local@example.invalid")
    git(root, "config", "--local", "commit.gpgSign", "false")


def edit_track(root, key, name):
    track = documents(root)[1][key]
    track["props"]["name"] = name
    (root / "tracks" / (key + ".json")).write_bytes(dump(track))


class TeamWorkflow(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        root = self.root = song(self.folder)
        team.initialize(root)
        author(root)
        self.first = team.commit(root, team.status(root), "初期版")

    def change(self, key, name):
        edit_track(self.root, key, name)
        return team.commit(self.root, team.status(self.root), name)

    def test_only_song_files_and_preview(self):
        r = self.root
        self.assertNotIn(b"local/", git(r, "ls-files"))
        self.assertIn(b"oid sha256:", git(r, "show", "HEAD:" + git(
            r, "ls-files", "objects").decode().strip()))
        edit_track(r, "t100", "案1")
        old = team.status(r)
        edit_track(r, "t100", "案2")
        with self.assertRaisesRegex(Invalid, "表示後"):
            team.commit(r, old, "古い確認")
        dirty = team.status(r)
        with self.assertRaises(Invalid):
            team.switch(r, dirty, "feature", create=True)
        (r / "notes.txt").write_text("private")
        git(r, "add", "notes.txt")
        before = git(r, "write-tree")
        with self.assertRaisesRegex(Invalid, "対象外"):
            team.commit(r, team.status(r), "私用メモは含めない")
        self.assertEqual(git(r, "write-tree"), before)
        self.assertEqual(resolve(r, "HEAD"), self.first)

    def test_local_round_trip_and_stale_push(self):
        r, dest, bare = self.root, self.folder / "second player", self.folder / "local.git"
        git(self.folder, "init", "--bare", "-b", "main", str(bare))
        team.set_origin(r, team.status(r), str(bare))
        team.push(r, team.status(r))
        team.clone(str(bare), dest)
        author(dest)
        self.assertEqual(verify(dest)["objects"], 1)
        team.switch(dest, team.status(dest), "edit/bass", create=True)
        # A new take exists only on the player's machine until Git LFS transports it.
        checkout = dest / "work" / "record"
        edit = Path(pack(dest, checkout)["edit"])
        take = checkout / "take.wav"
        wav(take, sample=5)
        tree = read_edit(edit)
        tree["children"][0]["children"][1]["props"]["source"] = str(take)
        edit.write_bytes(encode(tree))
        self.assertTrue(import_track(dest, edit, "t100", checkout / "base.json", apply=True)["applied"])
        other = team.commit(dest, team.status(dest), "Bass")
        state = team.status(dest)
        team.push(dest, state)
        self.assertEqual(resolve(bare, "refs/heads/edit/bass"), other)
        team.fetch(r, team.status(r))
        state = team.status(r)
        ref = "refs/remotes/origin/edit/bass"
        plan = team.preview(r, state, ref)
        self.assertEqual(team.integrate(r, state, ref, plan), "updated")
        self.assertEqual(resolve(r, "HEAD"), other)
        self.assertEqual(verify(r)["objects"], 2)
        self.assertEqual(dump(documents(r)), dump(documents(dest)))
        self.assertEqual(team.preview(r, team.status(r), ref)["state"], "up_to_date")
        team.push(r, team.status(r))
        team.switch(dest, team.status(dest), "main")
        edit_track(dest, "t200", "別案")
        team.commit(dest, team.status(dest), "別の更新")
        with self.assertRaises(Invalid):
            team.push(dest, team.status(dest))
        self.assertEqual(resolve(bare, "main"), other)

    def test_merge_preview_cancel_commit_and_conflict(self):
        r = self.root
        def go(branch, create=False):
            team.switch(r, team.status(r), branch, create=create)
        go("bass", True)
        bass = self.change("t100", "Bass")
        go("main")
        go("drums", True)
        drums = self.change("t200", "Drums 2")
        state = team.status(r)
        ref = "refs/heads/bass"
        plan = team.preview(r, state, ref)
        self.assertEqual(plan["state"], "ready")
        self.assertEqual(team.integrate(r, state, ref, plan), "staged")
        team.abort(r, team.status(r))
        self.assertEqual(resolve(r, "HEAD"), drums)
        state = team.status(r)
        team.integrate(r, state, ref, plan)
        team.commit(r, team.status(r), "両方を統合")
        self.assertEqual(git(r, "show", "-s", "--format=%P").decode().split(), [drums, bass])
        go("main")
        self.change("t100", "alternative")
        state = team.status(r)
        blocked = team.preview(r, state, ref)
        self.assertEqual(blocked["conflicts"], ["same_track:t100"])
        with self.assertRaises(Invalid):
            team.integrate(r, state, ref, blocked)
        self.assertEqual(state, team.status(r))

    def test_address_and_parent_protection(self):
        for value in ("--bad", "ext::test", "https://person:token@example.com/a",
                      "https://example.com/a?token=xxx"):
            with self.subTest(value=value), self.assertRaises(Invalid):
                team._address(value)
        nested = self.root / "work"
        nested.mkdir()
        with self.assertRaises(Invalid):
            team.status(nested)
        with self.assertRaises(Invalid):
            team.initialize(self.root)
