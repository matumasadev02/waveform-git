"""Forgejo HTTPS login. Secrets live in an app-specific GCM namespace."""
from dataclasses import asdict, dataclass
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
            result[acc.host] = acc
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


def lookup(url, *, for_transfer=False):
    if not url.lower().startswith("https://"):
        return None
    parsed = urlsplit(url)
    key = parsed.netloc.lower().removesuffix(":443")
    account = accounts().get(key)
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


def identity(account, token):
    # Do not follow redirects with the Authorization header.
    conn = HTTPSConnection(account.host, timeout=15, context=ssl.create_default_context())
    try:
        conn.request("GET", "/api/v1/user", headers={"Authorization": "token " + token,
                                                      "Accept": "application/json"})
        response = conn.getresponse()
        require(response.status not in (401, 403), AUTH + " ユーザーの読み取り権限も必要です。")
        require(response.status == 200, f"Forgejo のユーザー情報を確認できません（HTTP {response.status}）。")
        data = json.loads(response.read(65537))
        require(isinstance(data, dict) and str(data.get("login", "")).casefold() == account.user.casefold(),
                "入力したユーザー名とトークンの所有者が一致しません。")
    except Invalid:
        raise
    except ssl.SSLError:
        raise Invalid("HTTPS の証明書を確認できません。サーバー名と証明書を確認してください。") from None
    except (OSError, ValueError, HTTPException):
        raise Invalid("Forgejo に接続できません。" + RETRY) from None
    finally:
        conn.close()


def logout(host):
    profiles = accounts()
    account = profiles.pop(host, None)
    require(account and account.slot, "このサーバーのログイン情報はありません。")
    _credential(account, "erase")
    # Keep the URL so transfers never silently fall back to another Git identity.
    profiles[host] = Account(account.url, "", "")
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


def connect(value, username, *, login=False, report=lambda field, value: None):
    """Only a deliberate login may prompt. Keep the old account until the new one works."""
    url = address(value)
    host = urlsplit(url).netloc
    profiles = accounts()
    old = profiles.get(host)
    if old and not old.slot:
        old = None
    if login:
        require(NAME.fullmatch(username), "Forgejo のユーザー名を確認してください。")
        account = Account(url, username, secrets.token_hex(16))
    else:
        require(old and old.user == username, "初回またはアカウント変更時は「ログイン」を押してください。")
        account = Account(url, old.user, old.slot)
    report("user", "認証画面で個人トークンを入力してください。" if login else "保存した認証情報を確認中…")
    token = _credential(account, "get", interactive=login)
    identity(account, token)
    report("user", "確認済み  " + account.user)
    if login:
        _credential(account, "store", token=token)
    del token
    try:
        result = _probe(url, account, report)
        if account != old:
            profiles.pop(host, None)
            profiles[host] = account
            save(profiles)
    except Exception:
        if login:
            _credential(account, "erase")
        raise
    if login and old:
        _credential(old, "erase")
    return result
