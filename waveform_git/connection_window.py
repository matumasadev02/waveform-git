"""Connect a new or registered song to a dedicated Forgejo HTTPS server."""
from queue import SimpleQueue
import tkinter as tk
from tkinter import messagebox, ttk
from urllib.parse import urlsplit
import webbrowser

from . import forgejo
from .native import Invalid


class ConnectionWindow:
    def __init__(self, parent, pool, *, origin="", accept=None, register=False, on_close=None):
        self.parent, self.pool = parent, pool
        self.accept, self.on_close = accept, on_close
        self.action_register = register
        self.origin, self.busy, self.checked = origin, False, None
        self.profiles = forgejo.accounts()
        recent = list(reversed(self.profiles.values()))
        self.address = tk.StringVar(value=origin or (recent[0].url if recent else ""))
        self.username = tk.StringVar()
        self.notice = tk.StringVar()
        self.fields = {k: tk.StringVar(value="未確認") for k in ("user", "git", "lfs")}
        w = self.window = tk.Toplevel(parent)
        w.title("Waveform Git  /  Forgejo 接続設定")
        w.transient(parent)
        w.resizable(True, False)
        w.minsize(610, 1)
        w.protocol("WM_DELETE_WINDOW", self.close)
        head = tk.Frame(w, bg="#17243b", padx=20, pady=13)
        head.pack(fill="x")
        tk.Label(head, text="Forgejo に接続", font=("Segoe UI", 15, "bold"),
                 bg="#17243b", fg="white").pack(side="left")
        tk.Label(head, text="HTTPS   /   Git LFS", bg="#17243b", fg="#bdcedd").pack(side="right")
        body = ttk.Frame(w, padding=(20, 14))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="曲の HTTPS URL").pack(anchor="w")
        self.url_box = ttk.Combobox(body, width=68, textvariable=self.address,
                                    values=[p.url for p in recent])
        self.url_box.pack(fill="x", pady=(2, 3))
        ttk.Label(body, text="例  https://git.example.org/band/song.git    認証情報は含めないでください。",
                  foreground="#465b72").pack(anchor="w")
        line = ttk.Frame(body)
        line.pack(fill="x", pady=(12, 4))
        ttk.Label(line, text="Forgejo ユーザー名").pack(side="left")
        self.entry = ttk.Entry(line, textvariable=self.username, width=23)
        self.entry.pack(side="left", padx=10)
        self.token_link = ttk.Button(line, text="トークン作成ページを開く", command=self.open_tokens)
        self.token_link.pack(side="right")
        ttk.Label(body, text="権限はユーザーの読み取りとリポジトリの読み書きです。ログイン時に開く\n"
                  "Git Credential Manager のパスワード欄に個人アクセストークンを入力します。",
                  foreground="#465b72", justify="left").pack(anchor="w", pady=(3, 10))
        buttons = ttk.Frame(body)
        buttons.pack(fill="x")
        self.login = ttk.Button(buttons, text="ログイン", style="Action.TButton", command=lambda: self.run(True))
        self.login.pack(side="left")
        self.test = ttk.Button(buttons, text="接続テスト", command=lambda: self.run(False))
        self.test.pack(side="left", padx=7)
        self.logout = ttk.Button(buttons, text="ログアウト", command=self.forget)
        self.logout.pack(side="right")
        self.progress = ttk.Progressbar(body, mode="indeterminate", length=150)
        self.progress.pack(fill="x", pady=(12, 6))
        box = tk.Frame(body, bg="white", padx=10, pady=6)
        box.pack(fill="x")
        for i, (key, title) in enumerate((("user", "アカウント"), ("git", "Git  ／  曲"), ("lfs", "LFS  ／  音声"))):
            tk.Label(box, text=title, width=15, anchor="w", fg="#465b72", bg="white").grid(row=i, column=0, pady=4)
            tk.Label(box, textvariable=self.fields[key], justify="left", wraplength=415,
                     fg="#17243b", bg="white").grid(row=i, column=1, sticky="w")
        self.info = ttk.Label(body, textvariable=self.notice, wraplength=560, justify="left",
                              foreground="#16655b", padding=(0, 10))
        self.info.pack(anchor="w", fill="x")
        foot = ttk.Frame(body)
        foot.pack(fill="x")
        self.use = ttk.Button(foot, text="共有先に登録" if register else "曲を複製", style="Action.TButton", command=self.use_checked)
        if accept:
            self.use.pack(side="right")
        self.dismiss = ttk.Button(foot, text="閉じる", command=self.close)
        self.dismiss.pack(side="right", padx=6)
        self.address.trace_add("write", self.changed)
        self.username.trace_add("write", self.invalidate)
        self.changed()
        w.grab_set()
        (self.entry if self.address.get() else self.url_box).focus_set()

    def current(self):
        try:
            host = urlsplit(forgejo.address(self.address.get())).netloc
        except Invalid:
            return None
        profile = self.profiles.get(host)
        return profile if profile and profile.slot else None

    def changed(self, *_):
        profile = self.current()
        self.username.set(profile.user if profile else "")
        self.invalidate()

    def invalidate(self, *_):
        self.checked = None
        for field in self.fields.values():
            field.set("未確認")
        self.notice.set("接続テストで保存済みのアカウントを確認できます。" if self.current()
                        else "初回はログインしてください。最小の音声を1件取得して接続を確認します。")
        self.enable()

    def enable(self):
        stored = self.current()
        normal = "disabled" if self.busy else "normal"
        self.url_box.configure(state="disabled" if self.origin else normal)
        for widget in (self.entry, self.login, self.token_link, self.dismiss):
            widget.configure(state=normal)
        self.login.configure(text="再ログイン" if stored else "ログイン")
        self.test.configure(state=normal if stored and stored.user == self.username.get().strip() else "disabled")
        self.logout.configure(state=normal if stored else "disabled")
        self.use.configure(state=normal if self.checked else "disabled")

    def open_tokens(self):
        try:
            host = urlsplit(forgejo.address(self.address.get())).netloc
            webbrowser.open("https://" + host + "/user/settings/applications")
        except Invalid as exc:
            self.notice.set(str(exc))

    def run(self, login):
        try:
            url = forgejo.address(self.address.get())
        except Invalid as exc:
            self.notice.set(str(exc))
            return
        name = self.username.get().strip()
        if not forgejo.NAME.fullmatch(name):
            self.notice.set("Forgejo のユーザー名を入力してください。")
            return
        if login and not messagebox.askyesno(
                "ログイン先の確認", f"{url}\n\nユーザー  {name}\n\nこのサーバーにログインしますか？\n"
                "成功すると、このPCで同じサーバーを使う全曲のログインが切り替わります。",
                parent=self.window, default="no"):
            return
        self.invalidate()
        self.pending_field = "user"
        def done(result):
            self.fields["git"].set(result.git)
            self.fields["lfs"].set(result.lfs)
            if result.can_clone or (result.empty and self.action_register):
                self.checked = url
            self.notice.set("初回の曲を登録できます。曲の複製は初回コミット後に行ってください。" if result.empty
                            else "この曲は読み取れます。書き込み権限は送信時に確認します。" if result.can_clone
                            else "ログイン済みです。音声の取得に失敗しました。接続テストを再実行してください。")
        self.start(lambda report: forgejo.connect(url, name, login=login, report=report), done)

    def forget(self):
        account = self.current()
        if account and messagebox.askyesno(
                "ログアウト", f"{account.host}   /   {account.user}\n\nこのPCで同じサーバーを使う全曲からログアウトしますか？"
                "\n曲のファイルは残ります。トークン自体の失効は Forgejo で行います。", parent=self.window, default="no"):
            def done(_):
                self.changed()
                self.notice.set("このアプリの保存済み認証情報を削除しました。")
            self.start(lambda report: forgejo.logout(account.host), done)

    def start(self, task, done):
        self.busy = True
        self.enable()
        self.progress.start(12)
        self.pending_field = "user"
        self.notice.set("接続を確認しています…")
        events = SimpleQueue()
        future = self.pool.submit(task, lambda k, v: events.put((k, v)))
        def finish():
            complete = future.done()
            while not events.empty():
                field, value = events.get()
                self.pending_field = field
                self.fields[field].set(value)
            if not complete:
                self.window.after(70, finish)
                return
            self.busy = False
            self.progress.stop()
            try:
                result = future.result()
                self.profiles = forgejo.accounts()
                self.url_box.configure(values=[p.url for p in reversed(list(self.profiles.values()))])
                done(result)
                self.info.configure(foreground="#16655b")
            except Exception as exc:
                self.checked = None
                self.fields[getattr(self, "pending_field", "user")].set("確認できません")
                self.info.configure(foreground="#a13737")
                self.notice.set(str(exc) if isinstance(exc, Invalid) else "接続処理に失敗しました。設定と保存先を確認してください。")
            self.enable()
        self.window.after(70, finish)

    def use_checked(self):
        if self.checked and self.accept and not self.busy:
            url = self.checked
            self.close()
            self.accept(url)

    def close(self):
        if self.busy:
            return
        self.window.grab_release()
        self.window.destroy()
        if isinstance(self.parent, tk.Toplevel):
            self.parent.grab_set()
        if self.on_close:
            self.on_close()
