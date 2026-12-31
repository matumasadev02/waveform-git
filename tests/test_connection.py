"""Phase 5.2. Use disposable settings and mocked HTTP/GCM, never the user's accounts."""
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from waveform_git import forgejo as f, team
from waveform_git.history import git
from waveform_git.native import Invalid

URL = "https://git.example.invalid/band/song.git"
HOST = "git.example.invalid"
TOKEN = "test-token-not-for-saving"


class Connections(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "settings.json"
        self.enterContext(patch.object(f, "settings_path", return_value=self.path))
        self.account = f.Account(URL, "player", "a"*32)

    def test_address_and_user_validation(self):
        self.assertEqual(f.address("https://GIT.example.invalid:443/band/song/"), URL)
        self.assertEqual(f.address("https://127.0.0.1:3481/u/r"), "https://127.0.0.1:3481/u/r.git")
        self.assertEqual(f.address(URL), URL)
        for bad in ("http://example.com/a/b", "git@host:band/song", "https://a:b@example.com/a/b",
                    URL+"?token="+TOKEN, URL+"#", URL+"/file", URL+"\npass", "https://host/../x",
                    "https://host:65536/x/y", "https://host/one/%2F", "https://host/path", "https://host/a/.."):
            with self.subTest(bad=bad), self.assertRaises(Invalid):
                f.address(bad)
        with self.assertRaises(Invalid):
            f.connect(URL, "a\npassword=foo", login=True)

    def test_save_retest_logout_and_no_token_on_disk(self):
        result = f.Check("player", "ok", "ok", True)
        with patch.object(f, "_credential", return_value=TOKEN) as cred, \
                patch.object(f, "identity"), patch.object(f, "_probe", return_value=result):
            self.assertEqual(f.connect(URL, "player", login=True), result)
            self.assertTrue(cred.call_args_list[0].kwargs["interactive"])
            self.assertNotIn(TOKEN, self.path.read_text())
            self.assertEqual(f.lookup(URL).user, "player")
            self.assertIsNone(f.lookup(URL.replace(HOST, HOST+".other")))
            self.assertIsNone(f.lookup(str(self.root)))
            self.assertEqual(f.connect(URL, "player"), result)
            self.assertFalse(cred.call_args.kwargs["interactive"])
            f.logout(HOST)
            self.assertEqual(cred.call_args.args[1], "erase")
            self.assertIsNone(f.lookup(URL))
            with self.assertRaisesRegex(Invalid, "ログアウト"):
                git(self.root, "fetch", remote=URL)
            with self.assertRaises(Invalid):
                f.connect(URL, "player")

    def test_cancel_expired_or_failed_change_preserves_current(self):
        f.save({HOST:self.account})
        with patch.object(f, "_credential", side_effect=Invalid("キャンセル")), self.assertRaises(Invalid):
            f.connect(URL, "other", login=True)
        with patch.object(f, "_credential", return_value=TOKEN) as cred, \
                patch.object(f, "HTTPSConnection") as client:
            conn = client.return_value
            conn.getresponse.return_value.status = 401
            with self.assertRaisesRegex(Invalid, "再ログイン"):
                f.connect(URL, "player")
            conn.getresponse.return_value.status = 302
            with self.assertRaisesRegex(Invalid, "302"):
                f.connect(URL, "other", login=True)
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = b'{"login":"player"}'
            with self.assertRaisesRegex(Invalid, "一致"):
                f.connect(URL, "other", login=True)
            self.assertEqual(cred.call_count, 3)
            conn.request.side_effect = TimeoutError()
            with self.assertRaisesRegex(Invalid, "接続"):
                f.connect(URL, "player")
        with patch.object(f, "_credential", return_value=TOKEN) as cred, \
                patch.object(f, "identity"), patch.object(f, "_probe", side_effect=Invalid("offline")):
            with self.assertRaises(Invalid):
                f.connect(URL, "other", login=True)
            self.assertEqual(cred.call_args.args[1], "erase")
            self.assertNotEqual(cred.call_args.args[0].slot, self.account.slot)
        self.assertEqual(f.lookup(URL), self.account)

    def test_gcm_isolated_and_errors_redacted(self):
        with patch.object(f.subprocess, "run", return_value=CompletedProcess([], 0, b"", b"")) as run:
            f._credential(self.account, "store", token=TOKEN)
            args = run.call_args
            self.assertNotIn(TOKEN, str(args.args))
            self.assertNotIn(TOKEN, str(args.kwargs["env"]))
            self.assertIn(TOKEN.encode(), args.kwargs["input"])
            self.assertTrue(args.kwargs["env"]["GCM_NAMESPACE"].startswith("waveform-git-"))
            self.assertEqual(args.kwargs["env"]["GCM_INTERACTIVE"], "0")
            run.return_value = CompletedProcess([], 1, b"", b"401 "+TOKEN.encode())
            with self.assertRaisesRegex(Invalid, "再ログイン") as err:
                git(self.root, "fetch", account=self.account)
            self.assertNotIn(TOKEN, str(err.exception))
            run.side_effect = TimeoutExpired(["git"], 10)
            with self.assertRaisesRegex(Invalid, "タイムアウト"):
                git(self.root, "push", account=self.account)
        with self.assertRaises(Invalid):
            f._credential(self.account, "store", token="bad\nhost=other")

    def test_git_readable_but_lfs_unavailable(self):
        def command(root, *args, **kwargs):
            if args[0] == "rev-parse":
                return b"e"*40
            if args[0] == "lfs":
                raise Invalid("offline")
            return b""
        with patch("waveform_git.history.git", side_effect=command), patch.object(team, "_layout"):
            check = f._probe(URL, self.account, lambda *_: None)
            self.assertIn("成功", check.git)
            self.assertIn("取得・照合できません", check.lfs)
            self.assertFalse(check.can_clone)

    def test_interrupted_push_keeps_local_commit(self):
        from tests.test_team import song, author
        root = song(self.root)
        team.initialize(root)
        author(root)
        head = team.commit(root, team.status(root), "part")
        team.set_origin(root, team.status(root), URL)
        state = team.status(root)
        f.save({HOST: self.account})
        def disconnect(root, *args, **kwargs):
            if args[:2] == ("lfs", "push"):
                self.assertEqual(kwargs["remote"], URL)
                raise Invalid("通信中断")
            return git(root, *args, **kwargs)
        with patch.object(team, "git", side_effect=disconnect), self.assertRaisesRegex(Invalid, "通信中断"):
            team.push(root, state)
        self.assertEqual(team.status(root), state)
        self.assertEqual(state.head, head)
