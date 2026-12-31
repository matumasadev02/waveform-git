"""Forgejo HTTPS login. Secrets live in an app-specific GCM namespace."""
import base64
from dataclasses import asdict, dataclass, replace
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from . import portable
from .native import Invalid, require
from .workspace import transfer

FORMAT = "専用ホストの HTTPS の曲 URL を入力してください。例　https://git.example.org/band/song.git"
AUTH = "認証できません。接続先とトークンの有効期限・権限を確認して再ログインしてください。"
RETRY = "接続を確認し、もう一度お試しください。手元のコミットは保持されています。"
GCM = "Git Credential Manager を使用できません。同梱版はZIPをすべて展開し直してください。"
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}")


def address(value):
    """Phase 5 uses a dedicated HTTPS origin and one owner/repository path."""
    value = value.strip()
    require(re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/?", value), FORMAT)
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError:
        raise Invalid(FORMAT) from None
    require(port != 0 and all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
                              for part in parsed.hostname.split(".")), FORMAT)
    owner, repo = parsed.path.strip("/").split("/")
    repo = repo.removesuffix(".git")
    require(NAME.fullmatch(owner) and NAME.fullmatch(repo) and not repo.endswith(".git"), FORMAT)
    host = parsed.hostname + (f":{port}" if port and port != 443 else "")
    return f"https://{host}/{owner}/{repo}.git"


@dataclass(frozen=True)
class Account:
    url: str
    user: str
    slot: str
    scoped: bool = False

    @property
    def key(self):
        return self.url.casefold() if self.scoped else self.host

    @property
    def repository(self):
        return urlsplit(self.url).path[1:].removesuffix(".git")

    @property
    def token_name(self):
        return "waveform-git-" + self.slot

    @property
    def host(self):
        return urlsplit(self.url).netloc


def settings_path():
    parent = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CONFIG_HOME")
    return (Path(parent) if parent else Path.home() / ".config") / "waveform-git" / "forgejo.json"


def accounts():
    path = settings_path()
    try:
        if not path.exists():
            return {}
        require(path.stat().st_size < 256 * 1024, "接続設定が大きすぎます。")
        items = json.loads(path.read_text(encoding="utf-8"))
        result = {}
        for item in items:
            acc = Account(**item)
            active = NAME.fullmatch(acc.user) and re.fullmatch("[0-9a-f]{32}", acc.slot)
            require(address(acc.url) == acc.url and (active or acc.user == acc.slot == ""), FORMAT)
            require(type(acc.scoped) is bool and acc.key not in result, FORMAT)
            result[acc.key] = acc
        return result
    except (OSError, ValueError, TypeError, AttributeError):
        raise Invalid(f"接続設定を読み取れません。 {path}") from None


def save(profiles):
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix("." + secrets.token_hex(8) + ".tmp")
    try:
        with tmp.open("x", encoding="utf-8") as out:
            json.dump([asdict(item) for item in profiles.values()], out, indent=2)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def profile_for(profiles, url):
    # Existing manually issued credentials retain their server-wide behavior.
    host = urlsplit(url).netloc.lower().removesuffix(":443")
    try:
        key = address(url).casefold()
    except Invalid:
        return profiles.get(host)
    return profiles.get(key, profiles.get(host))


def lookup(url, *, for_transfer=False):
    if not url.lower().startswith("https://"):
        return None
    account = profile_for(accounts(), url)
    if account and not account.slot:
        require(not for_transfer, "ログアウト済みです。「Forgejo 接続設定」から再ログインしてください。")
        return None
    return account


def _env(env, account, interactive=False):
    # A per-login namespace also prevents a failed account switch erasing the old token.
    env.update(GCM_NAMESPACE="waveform-git-" + account.slot, GCM_PROVIDER="generic",
               GCM_ALLOW_WINDOWSAUTH="false", GCM_INTERACTIVE="1" if interactive else "0",
               GCM_GUI_PROMPT="1", GIT_TERMINAL_PROMPT="0")
    if os.name == "nt":
        env["GCM_CREDENTIAL_STORE"] = "wincredman"
    for key in ("GIT_ASKPASS", "SSH_ASKPASS", "GCM_TRACE", "GCM_TRACE_SECRETS", "GIT_SSL_NO_VERIFY",
                "GIT_TRACE_CURL", "GIT_CURL_VERBOSE", "GIT_TRACE", "GIT_TRACE_PACKET"):
        env.pop(key, None)


def configure_git(env, account):
    _env(env, account)
    settings = [("credential.helper", ""), ("credential.helper", "manager"),
                ("credential.useHttpPath", "false"), ("credential.username", account.user),
                ("http.followRedirects", "false"), ("http.sslVerify", "true")]
    count = int(env.get("GIT_CONFIG_COUNT", "0"))
    for i, (key, value) in enumerate(settings, count):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    env["GIT_CONFIG_COUNT"] = str(count + len(settings))


def _credential(account, action, *, token=None, interactive=False):
    """Never put a token in a command line, URL, log, exception or Tk variable."""
    env = os.environ.copy()
    _env(env, account, interactive)
    payload = f"protocol=https\nhost={account.host}\nusername={account.user}\n"
    if token is not None:
        require(re.fullmatch(r"[!-~]{1,1024}", token), AUTH)
        payload += "password=" + token + "\n"
    try:
        result = subprocess.run([portable.executable(env), "credential-manager", action], env=env,
                                input=(payload + "\n").encode(), capture_output=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                timeout=180 if interactive else 25)
    except (OSError, subprocess.TimeoutExpired):
        raise Invalid(GCM) from None
    if result.returncode:
        if action != "get" or b"not a git command" in result.stderr:
            raise Invalid(GCM)
        if interactive:
            raise Invalid("ログインがキャンセルされたか、認証画面を開けませんでした。")
        raise Invalid("認証情報を取得できません。再ログインしてください。")
    if action == "get":
        values = dict(line.split(b"=", 1) for line in result.stdout.splitlines() if b"=" in line)
        raw = values.get(b"password", b"")
        require(re.fullmatch(rb"[!-~]{1,1024}", raw), AUTH)
        return raw.decode("ascii")


class PasswordChangeRequired(Invalid):
    pass


def _request(account, method, path, authorization, *, data=None, otp=""):
    """One certificate-checked request, no redirects, no automatic retries."""
    headers = {"Authorization": authorization, "Accept": "application/json"}
    if otp:
        headers["X-Forgejo-OTP"] = otp
    if data is not None:
        headers["Content-Type"] = "application/json"
    conn = HTTPSConnection(account.host, timeout=15, context=ssl.create_default_context())
    try:
        conn.request(method, "/api/v1" + path, headers=headers,
                     body=None if data is None else json.dumps(data).encode("utf8"))
        response = conn.getresponse()
        status = response.status
        raw = response.read(262145)
        if status == 204:
            return status, {}
        if 200 <= status < 300:
            info = json.loads(raw)
            require(len(raw) <= 262144 and isinstance(info, dict), "Forgejo の応答を確認できません。")
            return status, info
        if status == 403 and b"must change your password" in raw.lower():
            raise PasswordChangeRequired("初回は「初回パスワード変更」から変更を済ませ、新しいパスワードでログインしてください。")
        return status, {}
    except Invalid:
        raise
    except ssl.SSLError:
        raise Invalid("HTTPS の証明書を確認できません。サーバー名と証明書を確認してください。") from None
    except (OSError, ValueError, HTTPException, RecursionError):
        raise Invalid("Forgejo に接続できません。" + RETRY) from None
    finally:
        conn.close()


def _token_request(account, password, otp, *, remove=False):
    require(account.scoped and NAME.fullmatch(account.user) and address(account.url) == account.url
            and re.fullmatch("[a-f0-9]{32}", account.slot), FORMAT)
    require(isinstance(password, str) and password and not any(c in password for c in "\r\n\0"),
            "Forgejo のパスワードを入力してください。")
    require(not otp or re.fullmatch("[0-9]{6}", otp), "二段階認証コードは数字6桁です。")
    path = "/users/" + account.user + "/tokens"
    auth = "Basic " + base64.b64encode((account.user + ":" + password).encode("utf8")).decode("ascii")
    if remove:
        return _request(account, "DELETE", path + "/" + account.token_name, auth, otp=otp)
    owner, name = account.repository.split("/")
    body = {"name": account.token_name, "scopes": ["write:repository"],
            "repositories": [{"owner": owner, "name": name}]}
    return _request(account, "POST", path, auth, data=body, otp=otp)


def _revoke(account, password, otp):
    try:
        status, _ = _token_request(account, password, otp, remove=True)
        return status in (204, 404)
    except (Invalid, OSError):
        return False


def _issue(account, password, otp):
    try:
        status, data = _token_request(account, password, otp)
    except PasswordChangeRequired:
        raise
    except Invalid as exc:
        raise Invalid(str(exc) + " 発行状況が不明な場合は「トークン管理」で " + account.token_name + " を確認してください。") from None
    if status == 401:
        raise Invalid("ユーザー名とパスワードを確認してください。二段階認証を有効にした方は最新の6桁のコードも入力してください。")
    if status == 403:
        raise Invalid("ログインが許可されません。初回パスワード変更、二段階認証、サーバーの設定を確認してください。")
    if status in (400, 404, 422):
        raise Invalid("曲のURL、参加権限、Forgejo の曲別トークン対応を確認してください。")
    if status == 429:
        raise Invalid("しばらく待ってからログインしてください。")
    require(status == 201, f"トークンを発行できません（HTTP {status}）。")
    repos = data.get("repositories")
    token = data.get("sha1")
    if (data.get("name") != account.token_name or data.get("scopes") != ["write:repository"]
            or not isinstance(repos, list) or len(repos) != 1 or not isinstance(repos[0], dict)
            or str(repos[0].get("full_name", "")).casefold() != account.repository.casefold()
            or not isinstance(token, str) or not re.fullmatch("[!-~]{1,1024}", token)):
        revoked = _revoke(account, password, otp)
        raise Invalid("発行結果が対象の曲と権限に一致しません。" +
                      ("" if revoked else "「トークン管理」で " + account.token_name + " を削除してください。"))
    return token


def identity(account, token):
    # A repository-specific token cannot read /user. Forgejo binds its issuance
    # to the authenticated username, and we verify access to the requested song.
    path = "/repos/" + account.repository if account.scoped else "/user"
    status, data = _request(account, "GET", path, "token " + token)
    require(status not in (401, 403), AUTH)
    require(status == 200, f"Forgejo の接続を確認できません（HTTP {status}）。")
    if account.scoped:
        require(str(data.get("full_name", "")).casefold() == account.repository.casefold(),
                "ログイン先と曲が一致しません。")
    else:
        require(str(data.get("login", "")).casefold() == account.user.casefold(),
                "入力したユーザー名とトークンの所有者が一致しません。")


def logout(key, *, password=None, otp=""):
    profiles = accounts()
    account = profiles.get(key)
    require(account and account.slot, "このサーバーのログイン情報はありません。")
    if password is not None:
        require(account.scoped and _revoke(account, password, otp),
                "失効を確認できません。パスワード・二段階認証コードを確認するか、Forgejo のトークン管理で削除してください。")
    _credential(account, "erase")
    profiles[key] = Account(account.url, "", "", account.scoped)
    save(profiles)


def network_message(reason):
    lower = reason.lower()
    if any(k in lower for k in ("protected", "hook declined", "not allowed", "permission denied")):
        return "この操作は許可されていません。権限と提出先ブランチを確認してください。手元のコミットは残っています。"
    if any(k in lower for k in ("non-fast-forward", "fetch first")):
        return "共有先に新しい変更があります。取得して統合後、再度プッシュしてください。"
    if any(k in lower for k in ("certificate", "ssl", "tls")):
        return "HTTPS 接続に失敗しました。証明書を確認してください。"
    if any(k in lower for k in ("authentication", "401", "403", "password", "username", "credential")):
        return AUTH + " 手元のコミットは残っています。"
    if "404" in lower or "not found" in lower:
        return "曲が見つかりません。URL と閲覧権限を確認してください。"
    return "共有先との通信に失敗しました。" + RETRY


@dataclass(frozen=True)
class Check:
    user: str
    git: str
    lfs: str
    can_clone: bool = False
    empty: bool = False
    warning: str = ""


def _probe(url, account, report):
    from .history import git
    from .team import _layout, OBJECT
    with TemporaryDirectory(prefix="waveform-check-") as temp:
        root = Path(temp) / "check"
        report("git", "既定ブランチを確認中…")
        git(Path(temp), "clone", "--no-checkout", "--no-tags", "--depth=1", "--", url,
            str(root), account=account, timeout=90)
        rev = git(root, "rev-parse", "--verify", "-q", "HEAD", allowed=(0, 1)).decode().strip()
        if not rev:
            heads = git(root, "ls-remote", "--heads", "origin", account=account, timeout=30)
            require(not heads.strip(), "共有先で既定ブランチを設定してください。")
            return Check(account.user, "接続済み・空のリポジトリ", "音声の登録後に再確認してください。", empty=True)
        _layout(root, rev)
        message = "曲の読み取り成功  " + rev[:9]
        report("git", message)
        report("lfs", "最も小さい音声を1件取得して照合中…")
        try:
            git(root, "lfs", "install", "--local")
            git(root, "config", "--local", "lfs.storage", (root/".git"/"lfs").as_posix())
            listing = json.loads(git(root, "lfs", "ls-files", "--json", "HEAD"))["files"]
            if not listing:
                require(not git(root, "ls-files", "--with-tree=HEAD", "--", "objects").strip(),
                        "LFS の一覧を確認できません。")
                return Check(account.user, message, "音声素材なし・転送未確認", can_clone=True)
            item = min(listing, key=lambda x: x["size"])
            name, oid = item["name"], item["oid"]
            match = OBJECT.fullmatch(name)
            require(match and match[2] == oid, "音声の識別子が一致しません。")
            git(root, "lfs", "fetch", "--include=" + name, "--exclude=", "origin", "HEAD",
                account=account, timeout=120)
            path = root / ".git" / "lfs" / "objects" / oid[:2] / oid[2:4] / oid
            transfer(path, expected=oid)
        except (OSError, ValueError, KeyError, TypeError):
            return Check(account.user, message, "取得・照合できません。Git LFS、素材、権限、接続を確認して再テストしてください。")
        return Check(account.user, message, f"音声1件を取得・照合済み（全{len(listing)}件）", can_clone=True)


def connect(value, username, *, login=False, password=None, otp="", report=lambda field, value: None):
    """Issue credentials only for explicit logins. Keep the old profile on failure."""
    url = address(value)
    profiles = accounts()
    auto = password is not None
    require(login or not auto, "ログインを選択してください。")
    require(NAME.fullmatch(username), "Forgejo のユーザー名を確認してください。")
    if login:
        account = Account(url, username, secrets.token_hex(16), auto)
        old = profiles.get(account.key)
        if not auto:
            require(url.casefold() not in profiles, "この曲はパスワードでログインしてください。")
    else:
        old = profile_for(profiles, url)
        require(old and old.slot and old.user == username, "初回またはアカウント変更時は「ログイン」を押してください。")
        account = replace(old, url=url)
    report("user", "この曲専用の認証情報を発行中…" if auto else
           "認証画面で個人トークンを入力してください。" if login else "保存した認証情報を確認中…")
    token = _issue(account, password, otp) if auto else _credential(account, "get", interactive=login)
    attempted = False
    try:
        identity(account, token)
        report("user", "確認済み  " + account.user)
        if login:
            attempted = True
            _credential(account, "store", token=token)
        del token
        result = _probe(url, account, report)
        if account != old:
            profiles.pop(account.key, None)
            profiles[account.key] = account
            save(profiles)
    except Exception:
        if attempted:
            try:
                _credential(account, "erase")
            except Invalid:
                pass
        if auto and not _revoke(account, password, otp):
            raise Invalid("接続に失敗しました。「トークン管理」で " + account.token_name + " を削除してください。") from None
        raise
    if login and old and old.slot:
        warnings = []
        if auto and old.user.casefold() == username.casefold():
            if not _revoke(old, password, otp):
                warnings.append("「トークン管理」で以前の " + old.token_name + " を確認してください。")
        elif old.scoped:
            warnings.append("旧ユーザーのトークンは本人が Forgejo で削除してください。")
        try:
            _credential(old, "erase")
        except Invalid:
            warnings.append("以前の資格情報を端末から削除できませんでした。")
        if warnings:
            result = replace(result, warning=" ".join(warnings))
    return result
