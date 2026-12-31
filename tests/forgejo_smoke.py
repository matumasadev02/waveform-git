"""Run with python -m tests.forgejo_smoke on Windows Docker Desktop.

Use a new loopback-only HTTPS instance, fake accounts and a tiny WAV.
No changes to system trust, Git config or existing remotes.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.request as http
from contextlib import contextmanager, ExitStack
from unittest.mock import patch

from waveform_git import team, resolution, forgejo
from waveform_git.history import git, resolve
from waveform_git.workspace import documents, dump, verify, pack, read_edit, ingest, assemble
from waveform_git.native import Invalid, encode
from waveform_git.changes import import_track
from tests.test_workflow import wav
from tests.test_team import song, edit_track

HOST = "127.0.0.1:3481"
URL = "https://" + HOST
D = ["docker", "--context", "desktop-linux"]
PROJECT = "wg-local-test-" + secrets.token_hex(8)
FOLDER = Path(__file__).resolve().parents[1] / "deploy" / "forgejo"


def compose(*args):
    subprocess.run([*D, "compose", "-p", PROJECT, "-f", "compose.yaml",
                    "-f", "compose.local.yaml", *args], cwd=FOLDER, check=True,
                   env={**os.environ, "WG_HOST": HOST}, timeout=150)


def container(service, *cmd):
    user = "git" if service == "waveform-forgejo" else "root"
    args = [*D, "exec", "-u", user, f"{PROJECT}-{service}-1", *cmd]
    p = subprocess.run(args, capture_output=True, timeout=45)
    if p.returncode:
        raise RuntimeError(f"{service} {cmd[0]} failed " + p.stderr.decode(errors="replace")[:240])
    return p.stdout


def forge(*cmd):
    return container("waveform-forgejo", *cmd)


def admin(*cmd):
    return forge("forgejo", "admin", "user", *cmd)


class NoRedirect(http.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def local_certificate():
    # Trust this disposable proxy only. A port collision must fail closed.
    for _ in range(40):
        try:
            ca = container("test-proxy", "cat", "/data/caddy/pki/authorities/local/root.crt")
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.load_verify_locations(cadata=ca.decode())
            session = http.build_opener(http.ProxyHandler({}), http.HTTPSHandler(context=ctx), NoRedirect())
            try:
                session.open(URL + "/api/v1/version", timeout=3).close()
            except urllib.error.HTTPError as exc:
                if exc.code == 403:
                    return ca, session
        except (OSError, RuntimeError):
            pass
        time.sleep(1)
    raise RuntimeError("Local HTTPS did not start or anonymous API access wasn't blocked.")


def api(path, token=None, method="GET", data=None, *, allowed=(200, 201, 204)):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "token " + token
    body = None if data is None else json.dumps(data).encode()
    req = http.Request(URL + "/api/v1" + path, headers=headers, method=method, data=body)
    try:
        with session.open(req, timeout=20) as res:
            status, raw = res.status, res.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    if status not in allowed:
        raise RuntimeError(f"{method} {path} HTTP {status}")
    return json.loads(raw) if status < 300 and raw else status


def accounts():
    names = ["mixer", "player"]
    tokens, passwords = {}, {}
    for name in names:
        created = admin("create", "--username", name, "--email", name + "@example.invalid",
              "--random-password", "--must-change-password=false")
        passwords[name] = created.decode().splitlines()[0].strip().split()[-1].strip("`'\"")
        assert len(passwords[name]) > 8
        scope = "write:repository,write:user" if name == "mixer" else "write:repository,read:user"
        raw = admin("generate-access-token", "--username", name, "--token-name", "lab",
                    "--scopes", scope, "--raw")
        tokens[name] = raw.decode().strip().splitlines()[-1]
        assert api("/user", tokens[name])["login"] == name
    return *names, tokens, passwords


@contextmanager
def login(ca, name, token):
    helper = """!f() { if test "$1" = get; then printf 'username=%s\\npassword=%s\\n' "$WG_TEST_ACTOR" "$WG_TEST_TOKEN"; fi; }; f"""
    extra = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(ca.parent/"config"),
             "GIT_SSL_CAINFO": ca.as_posix(), "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
             "WG_TEST_ACTOR": name, "WG_TEST_TOKEN": token}
    pairs = [("credential.helper", ""), ("credential."+URL+".helper", helper), ("http.sslBackend", "openssl"),
           ("http.sslCAInfo", ca.as_posix()), ("http.sslVerify", "true"), ("http.followRedirects", "false"),
           ("http.proxy", ""), ("commit.gpgSign", "false"), ("user.name", name), ("user.email", name+"@example.invalid")]
    extra["GIT_CONFIG_COUNT"] = str(len(pairs))
    for i, (k, v) in enumerate(pairs):
        extra["GIT_CONFIG_KEY_"+str(i)] = k
        extra["GIT_CONFIG_VALUE_"+str(i)] = v
    with patch.dict(os.environ, extra):
        os.environ.pop("GIT_SSL_NO_VERIFY", None)
        yield



@contextmanager
def profile(ca, name):
    """A distinct PC profile per member. Only trust the temporary test CA."""
    cfg = ca.parent / "profiles" / name / "settings.json"
    env = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(ca.parent/"config"),
           "GIT_SSL_CAINFO": ca.as_posix(), "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
    pairs = [("credential.helper", ""), ("http.sslBackend", "openssl"),
             ("http.sslCAInfo", ca.as_posix()), ("http.proxy", ""), ("commit.gpgSign", "false"),
             ("user.name", name), ("user.email", name+"@example.invalid")]
    env["GIT_CONFIG_COUNT"] = str(len(pairs))
    for i, (key, value) in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(ca))
    with patch.dict(os.environ, env), patch.object(forgejo, "settings_path", return_value=cfg), \
            patch.object(ssl, "create_default_context", return_value=context):
        yield


def login_once(stack, ca, url, name, password):
    """Exercise actual password login, scoped issuance, credential storage and revocation."""
    def cleanup():
        with profile(ca, name):
            saved = forgejo.lookup(url)
            if saved:
                token = forgejo._credential(saved, "get")
                forgejo.logout(saved.key, password=password)
                assert not forgejo.lookup(url)
                assert api("/repos/mixer/song", token, allowed=(401, 403, 404)) in (401, 403, 404)
                try:
                    forgejo._credential(saved, "get")
                except Invalid:
                    pass
                else:
                    raise AssertionError("Test login was not erased")
                print("Logged out and revoked", name)

    stack.callback(cleanup)
    if name == "player":
        admin("must-change-password", name)
        try:
            forgejo.connect(url, name, login=True, password=password)
        except forgejo.PasswordChangeRequired:
            print("Initial password change required")
        else:
            raise AssertionError("Password change should be enforced")
        admin("must-change-password", "--unset", name)
    check = forgejo.connect(url, name, login=True, password=password)
    print("Forgejo", name, check.git, check.lfs)
    old = forgejo.lookup(url)
    token = forgejo._credential(old, "get")
    assert old.scoped and token != password
    assert api("/user", token, allowed=(403,)) == 403
    assert password not in forgejo.settings_path().read_text()
    assert token not in forgejo.settings_path().read_text()
    assert check.empty if name == "mixer" else check.can_clone
    if name == "player":
        assert forgejo.connect(url, name) == check
        assert forgejo.connect(url, name, login=True, password=password) == check
        assert forgejo.lookup(url).slot != old.slot
        assert api("/repos/mixer/song", token, allowed=(401, 403, 404)) in (401, 403, 404)
        print("Saved session OK, previous token revoked")


def api_git(url, suffix, data=None):
    body = None if data is None else json.dumps(data).encode()
    mime = "application/vnd.git-lfs+json"
    headers = {"Accept": mime, "Content-Type": mime} if body else {}
    req = http.Request(url + suffix, data=body, headers=headers)
    try:
        with session.open(req, timeout=10) as res:
            raise AssertionError(f"Anonymous access allowed: {suffix}, {res.status}")
    except urllib.error.HTTPError as exc:
        if exc.code not in (401, 403, 404):
            raise


def stats(phase):
    mem, peak, events = forge("sh", "-c", "cd /sys/fs/cgroup; cat memory.current memory.peak; grep '^oom_kill ' memory.events").decode().splitlines()
    print(phase, "MiB incl file cache current/peak", round(int(mem)/2**20, 1), round(int(peak)/2**20, 1), events)
    assert events == "oom_kill 0"


def exercise(certificate):
    stats("startup")
    leader, player, tokens, passwords = accounts()
    print("Two local accounts ready")
    repo = "/repos/"+leader+"/song"
    url = URL+"/"+leader+"/song.git"
    api("/user/repos", tokens[leader], "POST", {"name": "song", "private": True, "default_branch": "main"})
    api(repo+"/collaborators/"+player, tokens[leader], "PUT", {"permission": "write"})
    api(repo, allowed=(401, 403, 404))
    with tempfile.TemporaryDirectory(prefix="wglab-") as lab, ExitStack() as stack:
        base = Path(lab)
        ca = base/"ca.pem"
        ca.write_bytes(certificate)
        def as_user(name):
            return profile(ca, name) if args.gcm else login(ca, name, tokens[name])
        b = base/"player"
        with as_user(leader):
            if args.gcm:
                login_once(stack, ca, url, leader, passwords[leader])
            a = song(base)
            team.initialize(a)
            team.set_origin(a, team.status(a), url)
            initial = team.commit(a, team.status(a), "First")
            started = time.monotonic()
            team.push(a, team.status(a))
            print("First push", round(time.monotonic()-started, 1), "seconds", verify(a)["objects"], "objects")
        stats("pushed")
        # Anonymous requests must fail for both Git data and LFS objects.
        api_git(url, "/info/refs?service=git-upload-pack")
        first = next(p for p in (a / "objects").glob("*/*") if p.is_file())
        batch = {"operation": "download", "transfers": ["basic"],
                 "objects": [{"oid": first.name, "size": first.stat().st_size}]}
        api_git(url, "/info/lfs/objects/batch", data=batch)
        print("Anonymous access denied by Git and LFS")
        rule = {"branch_name": "main", "rule_name": "main", "enable_push": True, "enable_push_whitelist": True,
              "push_whitelist_usernames": [leader], "enable_merge_whitelist": True, "merge_whitelist_usernames": [leader]}
        protected = api(repo+"/branch_protections", tokens[leader], "POST", rule)
        assert protected["enable_push_whitelist"]
        with as_user(player):
            if args.gcm:
                login_once(stack, ca, url, player, passwords[player])
            started = time.monotonic()
            team.clone(url, b)
            print("Fresh clone", round(time.monotonic()-started, 1), "seconds", verify(b)["objects"], "objects")
            assert team.status(b).head == initial and dump(documents(a)) == dump(documents(b))
        stats("clone")
        run_edits(a, b, as_user, leader, player, initial, url)


def run_edits(a, b, as_user, leader, player, initial, url):
    key = "t100"
    ref = "refs/remotes/origin/edit/part"
    def change(root, actor):
        if actor == player:
            checkout = root/"work"/"take"
            edit = Path(pack(root, checkout)["edit"])
            take = checkout/"new.wav"
            wav(take, 5)
            tree = read_edit(edit)
            tree["children"][0]["children"][1]["props"]["source"] = str(take)
            edit.write_bytes(encode(tree))
            import_track(root, edit, key, checkout/"base.json", apply=True)
        else:
            edit_track(root, key, "Mix")
        return team.commit(root, team.status(root), "Change from "+actor)
    with as_user(player):
        other = change(b, player)
        try:
            team.push(b, team.status(b))
        except Invalid as e:
            assert any(k in str(e).lower() for k in ("protected", "hook declined", "permission", "permission denied", "not allowed", "許可されていません")), str(e)
            print("Member's push to main blocked")
        else:
            raise AssertionError("main was writable")
        team.switch(b, team.status(b), "edit/part", create=True)
        team.push(b, team.status(b))
        print("Member branch sent")
        their_track = documents(b)[1][key]
    with as_user(leader):
        ours = change(a, leader)
        team.fetch(a, team.status(a))
        assert resolve(a, "origin/main") == initial
        assert resolve(a, ref) == other
        state = team.status(a)
        report = team.preview(a, state, ref)
        assert resolution.selectable(report) == (key,), report["conflicts"]
        resolution.stage(a, state, ref, report, {key: "right"})
        final = team.commit(a, team.status(a), "Both parts reviewed")
        assert git(a, "show", "-s", "--format=%P").decode().split() == [ours, other]
        assert documents(a)[1][key] == their_track
        team.push(a, team.status(a))
        print("Conflict resolved, both parents, main published")
    with as_user(player):
        fresh = b.parent/"restore"
        team.clone(url, fresh)
        assert team.status(fresh).head == final
        assert dump(documents(a)) == dump(documents(fresh))
        print("Restored files OK", verify(fresh)["objects"])
        output = fresh/"work"/"restored"
        tree = read_edit(Path(pack(fresh, output)["edit"]))
        ingest(tree, output)
        assert dump(tree) == dump(assemble(*documents(a)))
    assert verify(fresh)["objects"] == 2
    stats("end")
    print("Verified new edit and LFS")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Tests need Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gcm", action="store_true", help="Verify dedicated GCM credentials and Forgejo sign-in")
    args = parser.parse_args()
    try:
        compose("up", "-d", "--pull", "never")
        certificate, session = local_certificate()
        exercise(certificate)
    finally:
        # Remove only the unique test project, including its throwaway tokens and media.
        compose("down", "--volumes", "--timeout", "15")
