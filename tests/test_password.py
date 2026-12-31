"""Password login uses a single-song token, never the account password, with Git."""
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import ssl

from waveform_git import forgejo as f
from waveform_git.native import Invalid
from tests.test_connection import URL, HOST, TOKEN


class PasswordLogin(TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.file = Path(tmp) / "profiles.json"
        self.enterContext(patch.object(f, "settings_path", return_value=self.file))
        self.cred = self.enterContext(patch.object(f, "_credential", return_value=TOKEN))
        self.probe = self.enterContext(patch.object(f, "_probe", return_value=f.Check("player", "ok", "ok", True)))
        self.client = self.enterContext(patch.object(f, "HTTPSConnection")).return_value
        self.enterContext(patch.object(f.secrets, "token_hex", return_value="a"*32))
        self.password = "dummy:パスワード"
        self.name = "waveform-git-" + "a"*32

    def response(self, status, data):
        reply = Mock(status=status)
        reply.read.return_value = json.dumps(data).encode()
        return reply

    def issued(self, **changes):
        values = {"name": self.name, "sha1": TOKEN, "scopes": ["write:repository"],
                  "repositories": [{"full_name": "band/song"}]}
        return self.response(201, {**values, **changes})

    def login(self, otp=""):
        return f.connect(URL, "player", login=True, password=self.password, otp=otp)

    def test_limited_scope_and_password_never_reaches_git_or_disk(self):
        repo = self.response(200, {"full_name": "band/song"})
        self.client.getresponse.side_effect = [self.issued(), repo, repo]
        self.login("012345")
        first, second = self.client.request.call_args_list
        self.assertEqual(first.args, ("POST", "/api/v1/users/player/tokens"))
        headers = first.kwargs["headers"]
        self.assertEqual(headers["X-Forgejo-OTP"], "012345")
        self.assertEqual(base64.b64decode(headers["Authorization"].split()[1]).decode(), "player:" + self.password)
        self.assertEqual(json.loads(first.kwargs["body"]), {
            "name": self.name, "scopes": ["write:repository"], "repositories": [{"owner": "band", "name": "song"}]})
        self.assertEqual(second.args, ("GET", "/api/v1/repos/band/song"))
        self.assertEqual(second.kwargs["headers"]["Authorization"], "token " + TOKEN)
        self.assertNotIn("X-Forgejo-OTP", second.kwargs["headers"])
        self.assertEqual(self.cred.call_args.kwargs["token"], TOKEN)
        for secret in (TOKEN, self.password, "012345", headers["Authorization"]):
            self.assertNotIn(secret, self.file.read_text())
        self.assertNotIn(self.password, str(self.cred.call_args_list))
        self.assertIsNone(f.lookup(URL.replace("song.git", "other.git")))
        self.assertEqual(f.lookup(URL[:-4]), f.lookup(URL))
        f.connect(URL, "player")
        self.assertEqual([c.args[0] for c in self.client.request.call_args_list], ["POST","GET","GET"])
        self.assertFalse(self.cred.call_args.kwargs["interactive"])

    def test_reject_redirect_invalid_auth_and_password_change_without_echo(self):
        for code in [301, 307, 401, 403, 404, 429, 500]:
            self.client.getresponse.return_value = self.response(code, {"message": self.password})
            with self.subTest(code=code), self.assertRaises(Invalid) as error:
                self.login()
            self.assertNotIn(self.password, str(error.exception))
        self.assertEqual(self.client.request.call_count, 7)
        self.client.getresponse.return_value = self.response(403, {"message": "You must change your password."})
        with self.assertRaises(f.PasswordChangeRequired):
            self.login()
        self.client.request.side_effect = ssl.SSLError()
        with self.assertRaisesRegex(Invalid, "証明書"):
            self.login()
        self.cred.assert_not_called()
        self.assertFalse(self.file.exists())

    def test_invalid_input_not_sent(self):
        with self.assertRaises(Invalid):
            self.login("12345\n")
        with self.assertRaises(Invalid):
            f.connect(URL, "player", login=True, password="")
        with self.assertRaises(Invalid):
            f.connect(URL, "player", password=self.password)
        self.client.request.assert_not_called()

    def test_reject_broader_or_wrong_scope_and_revoke(self):
        for option in ({"repositories": None}, {"repositories": [{"full_name": "band/other"}]},
                       {"scopes": ["all"]}, {"sha1": "bad\npassword"}):
            self.client.getresponse.side_effect = [self.issued(**option), self.response(204, {})]
            with self.subTest(option=option), self.assertRaises(Invalid):
                self.login()
            self.assertEqual(self.client.request.call_args.args, ("DELETE", "/api/v1/users/player/tokens/" + self.name))
        self.assertFalse(self.file.exists())
        self.cred.assert_not_called()

    def test_failed_probe_removes_new_token_and_keeps_previous_profile(self):
        old = f.Account(URL, "player", "b"*32, True)
        f.save({old.key: old})
        self.client.getresponse.side_effect = [self.issued(), self.response(200, {"full_name": "band/song"}),
                                               self.response(204, {})]
        self.probe.side_effect = Invalid("offline")
        with self.assertRaisesRegex(Invalid, "offline"):
            self.login()
        self.assertEqual(self.client.request.call_args.args, ("DELETE", "/api/v1/users/player/tokens/" + self.name))
        self.assertEqual(self.cred.call_args.args[1], "erase")
        self.assertNotEqual(self.cred.call_args.args[0], old)
        self.assertEqual(f.lookup(URL), old)

    def test_legacy_profile_and_scoped_logout(self):
        legacy = f.Account(URL, "player", "c"*32)
        scoped = f.Account(URL, "player", "b"*32, True)
        f.save({legacy.key: legacy, scoped.key: scoped})
        self.assertEqual(f.lookup(URL), scoped)
        self.assertEqual(f.lookup(URL.replace("song.git", "other.git")), legacy)
        self.client.getresponse.return_value = self.response(401, {})
        with self.assertRaises(Invalid):
            f.logout(scoped.key, password=self.password)
        self.assertEqual(f.lookup(URL), scoped)
        self.client.getresponse.return_value = self.response(204, {})
        f.logout(scoped.key, password=self.password)
        self.assertIsNone(f.lookup(URL))
        with self.assertRaises(Invalid):
            f.lookup(URL, for_transfer=True)
        self.assertEqual(f.lookup(URL.replace("song.git", "other.git")), legacy)
