"""A modal Git workspace. All repository I/O runs on the application's worker."""
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from . import forgejo, resolution, team
from .connection_window import ConnectionWindow
from .native import Invalid
from .review_window import Review, load_review
from .workspace import documents


def changes_text(state, names):
    labels = {"A": "追加", "?": "新規", "M": "変更", "D": "削除"}
    records = []
    audio = 0
    for code, name in state.changes:
        if team.OBJECT.fullmatch(name):
            audio += 1
            continue
        key = Path(name).stem
        label = names.get(key, "")
        records.append(f"{labels.get(code.strip()[0], code)}   {name}   {label}")
    if audio:
        records.append(f"音声素材  {audio} 件（Git LFS）")
    if not records:
        return "マージの確定待ち" if state.merging else "コミットする変更はありません。"
    return "\n".join(records)


def plan_text(plan, names):
    def side(key):
        changes = plan[key]
        tracks = changes["tracks"]
        parts = [k + " " + (d.get("name") or names.get(k, "")) for k, d in tracks.items()]
        if changes["shared"]:
            parts.append("共有設定")
        return "、".join(parts) or "変更なし"
    lines = [f"現在側  {side('left')}", f"相手側  {side('right')}", ""]
    for conflict in plan["conflicts"]:
        reason, _, value = conflict.partition(":")
        lines.append({"same_track": f"同じトラックを両側が変更  {value}  {names.get(value, '')}",
                      "shared_structure": "共有設定と別の編集が重なっています。",
                      "invalid_combination": "組み合わせを検証できません。 " + value,
                      "git": "Git ファイル競合  " + value}.get(reason, conflict))
    if plan["state"] == "blocked":
        lines.append("統合を保留しました。曲は変更していません。")
    elif plan["state"] == "up_to_date":
        lines.append("この内容はすでに取り込まれています。")
    elif plan["base"] == plan["left_commit"]:
        lines.append("そのまま進められます。統合すると現在のブランチが選択した版に更新されます。")
    else:
        lines.append("統合できます。反映後に内容を確認し、コミットで確定してください。")
    return "\n".join(lines)


def show(box, content):
    box.configure(state="normal")
    box.delete("1.0", "end")
    box.insert("1.0", content)
    box.configure(state="disabled")


class GitWindow:
    def __init__(self, app):
        self.app = app
        self.root = app.folder
        self.state = self.plan = None
        self.busy = False
        self.connection = None
        self.names = {}
        self.controls = []
        win = self.window = tk.Toplevel(app.window)
        win.title("Git で共有  —  " + self.root.name)
        win.geometry("800x650")
        win.minsize(700, 590)
        win.transient(app.window)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.grab_set()
        self.heading = tk.StringVar(value=self.root.name)
        self.notice = tk.StringVar()
        self.remote = tk.StringVar()
        self.author_label = tk.StringVar()
        self.subject = tk.StringVar()
        self.current = tk.StringVar()
        self.target = tk.StringVar()
        top = tk.Frame(win, bg="#17243b", padx=18, pady=12)
        top.pack(fill="x")
        self.button(top, "更新", self.refresh, "right", "reload")
        tk.Label(top, textvariable=self.heading, bg="#17243b", fg="white", anchor="w",
                 font=("TkDefaultFont", 12, "bold")).pack(fill="x")
        tk.Label(top, text=str(self.root), bg="#17243b", fg="#bdcedd", anchor="w").pack(fill="x")
        bottom = ttk.Frame(win, padding=(16, 6, 16, 12))
        bottom.pack(side="bottom", fill="x")
        self.button(bottom, "曲に戻る", self.close, "right", "close")
        self.progress = ttk.Progressbar(bottom, length=70, mode="indeterminate")
        self.progress.pack(side="right", padx=6)
        tk.Label(bottom, textvariable=self.notice, anchor="w", justify="left", wraplength=480,
                 fg="#16655b").pack(fill="x")
        tabs = self.tabs = ttk.Notebook(win)
        tabs.pack(fill="both", expand=True, padx=16, pady=12)
        self.save, self.branches, self.share = [ttk.Frame(tabs, padding=14) for _ in range(3)]
        for page, label in ((self.save, "  変更と履歴  "), (self.branches, "  ブランチと統合  "),
                            (self.share, "  共有先と送受信  ")):
            tabs.add(page, text=label)
        bar = self.row(self.save)
        self.button(bar, "Git を開始", self.init, mode="init")
        self.button(bar, "作者を設定", self.author)
        self.button(bar, "マージを取り消す", self.cancel_merge, "right", "abort")
        ttk.Label(self.save, textvariable=self.author_label, foreground="#16655b").pack(anchor="w")
        self.label(self.save, "コミット対象  ／  曲フォルダの変更をまとめて記録します")
        self.files = self.box(self.save, 5)
        bar = self.row(self.save)
        self.button(bar, "コミット", self.commit, "right", "commit", True)
        self.entry = ttk.Entry(bar, textvariable=self.subject)
        self.entry.pack(side="left", expand=True, fill="x", padx=(0, 6), ipady=5)
        self.label(self.save, "上の欄に変更内容を入力してください。例　ベースの入りを17小節目に移動")
        self.label(self.save, "現在のブランチの履歴")
        self.history = self.box(self.save, 5)
        self.label(self.branches, "作業するブランチ   ／   新規作成時は現在の版から分岐します")
        bar = self.row(self.branches)
        self.local = ttk.Combobox(bar, textvariable=self.current, state="readonly")
        self.local.pack(side="left", expand=True, fill="x", padx=(0, 8))
        self.button(bar, "切り替える", self.switch, mode="switch")
        self.button(bar, "新規作成", self.create, mode="clean")
        ttk.Separator(self.branches).pack(fill="x", pady=10)
        self.label(self.branches, "現在のブランチに取り込む相手   ／   origin は取得済みの共有版です")
        bar = self.row(self.branches)
        self.other = ttk.Combobox(bar, textvariable=self.target, state="readonly")
        self.other.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.other.bind("<<ComboboxSelected>>", self.reset_plan)
        self.button(bar, "競合を確認", self.preview, mode="preview")
        self.button(bar, "統合する", self.merge, mode="merge", primary=True)
        self.compare_btn = self.button(bar, "比較・試聴", self.compare, mode="listen")
        self.review = self.box(self.branches, 8)
        self.label(self.branches, "Waveform で編集を保存し、担当パートを取り込んでコミットしてから切り替えてください。")
        self.label(self.share, "共有先  origin")
        ttk.Label(self.share, textvariable=self.remote, wraplength=610, foreground="#16655b").pack(
            anchor="w", fill="x", pady=4)
        bar = self.row(self.share)
        self.button(bar, "共有先を登録", self.register, mode="register")
        self.connect_button = self.button(bar, "Forgejo 接続設定", self.connect, mode="connect")
        self.account = tk.StringVar()
        ttk.Label(self.share, textvariable=self.account, foreground="#465b72").pack(anchor="w")
        ttk.Separator(self.share).pack(fill="x", pady=10)
        self.label(self.share, "メンバーの変更を受け取る")
        self.label(self.share, "ブランチと音声素材を取得します。現在の曲への反映は「ブランチと統合」で選びます。")
        self.button(self.row(self.share), "取得する", self.fetch, mode="fetch")
        ttk.Separator(self.share).pack(fill="x", pady=10)
        self.label(self.share, "現在のブランチを共有する")
        self.label(self.share, "コミット履歴と音声素材を送ります。送信の前に共有先と公開範囲を確認してください。")
        self.button(self.row(self.share), "プッシュ", self.push, mode="push", primary=True)
        self.refresh()

    @staticmethod
    def row(parent):
        bar = ttk.Frame(parent)
        bar.pack(fill="x", pady=6)
        return bar

    @staticmethod
    def box(parent, height):
        box = ScrolledText(parent, height=height, width=40, wrap="word", relief="flat",
                           font=("TkDefaultFont", 10), padx=9, pady=6, state="disabled")
        box.pack(fill="both", expand=True, pady=3)
        return box

    @staticmethod
    def label(parent, title):
        ttk.Label(parent, text=title, wraplength=620, foreground="#465b72").pack(anchor="w", pady=3)

    def button(self, parent, text, action, side="left", mode="repo", primary=False):
        b = ttk.Button(parent, text=text, command=action, style="Action.TButton" if primary else "TButton")
        b.pack(side=side, padx=3)
        self.controls.append((mode, b))
        return b

    def enable(self):
        s = self.state
        clean = s and s.clean
        can = {"reload": True, "close": True, "init": s is None and not (self.root / ".git").exists(),
               "repo": s, "clean": clean, "switch": clean and self.current.get(),
               "commit": s and (s.changes or s.merging), "abort": s and s.merging,
               "connect": s and (not s.origin or s.origin.startswith("https://")),
               "register": s and not s.origin, "fetch": s and s.origin and not s.merging,
               "push": clean and s.origin, "preview": clean and self.target.get(),
               "listen": self.plan and (self.plan[1]["left"]["tracks"] or self.plan[1]["right"]["tracks"]),
               "merge": self.plan and self.plan[1]["state"] == "ready"}
        for mode, control in self.controls:
            control.configure(state="normal" if not self.busy and can[mode] else "disabled")
        self.other.configure(state="readonly" if not self.busy and clean else "disabled")
        self.local.configure(state="readonly" if not self.busy and clean else "disabled")
        self.entry.configure(state="normal" if not self.busy and can["commit"] else "disabled")

    def run(self, action, done):
        if self.busy:
            return
        self.busy = True
        self.enable()
        self.notice.set("処理中です。完了までこの画面を開いたままにしてください。")
        self.progress.start(12)
        future = self.app.pool.submit(action)
        def finish():
            if not future.done():
                self.window.after(80, finish)
                return
            self.progress.stop()
            self.busy = False
            try:
                done(future.result())
            except Exception as exc:
                self.state = self.plan = None
                self.notice.set("処理が止まりました。「更新」で現在の状態を確認してください。")
                messagebox.showerror("Git で共有", str(exc), parent=self.window)
            finally:
                self.enable()
        self.window.after(80, finish)

    def refresh(self, action=None, note="", next_page=None):
        def load():
            result = action() if action else None
            state = team.status(self.root) if (self.root / ".git").exists() else None
            names = {k: v["props"].get("name", "") for k, v in documents(self.root)[1].items()}
            author = team.text(self.root, "var", "GIT_AUTHOR_IDENT", allowed=(0, 1, 128)) if state else ""
            return state, names, result, author.rsplit(" ", 2)[0]
        def done(data):
            self.state, self.names, result, author = data
            self.author_label.set(("この PC のコミット作者    " + (author or "未設定")) if self.state else "")
            self.reset_plan()
            s = self.state
            if not s:
                self.heading.set("この曲の Git 管理を始める")
                self.remote.set("Git の開始後に設定できます。")
                show(self.files, "「Git を開始」で曲専用のリポジトリを作ります。")
                self.notice.set("初期化はこの PC 内だけで行います。")
                return
            status = "統合の確定待ち" if s.merging else ("変更あり" if s.changes else "変更なし")
            self.heading.set(f"{s.branch}    /    {s.head[:9] or '初回コミット前'}    /    {status}")
            self.show_account()
            self.remote.set(s.origin or "未登録。非公開の Git LFS 対応リポジトリを用意してください。")
            show(self.files, changes_text(s, self.names))
            show(self.history, "\n".join(s.log) or "まだコミットがありません。")
            local = [r[11:] for r, _ in s.refs if r.startswith("refs/heads/") and r[11:] != s.branch]
            self.options = {("ローカル  " + r[11:] if r.startswith("refs/heads/") else r[13:]): r
                            for r, _ in s.refs if r != "refs/heads/" + s.branch}
            self.local.configure(values=local)
            self.current.set(local[0] if local else "")
            self.other.configure(values=list(self.options))
            self.target.set(next(iter(self.options), ""))
            if next_page is not None:
                self.tabs.select(next_page)
            if result == "staged":
                self.subject.set("パートを統合 " + s.merging[:9])
                self.notice.set("統合結果を確認し、コミットで確定してください。")
            elif result == "updated":
                self.notice.set("選択した版に更新しました。新しい作業用コピーを作成できます。")
            else:
                self.notice.set(note or ("変更をコミットしてください。" if s.changes else "最新の状態を表示しました。"))
            if not s.changes and not s.merging:
                self.subject.set("")
        self.run(load, done)

    def reset_plan(self, event=None):
        self.plan = None
        self.compare_btn.configure(text="比較・試聴")
        show(self.review, "取り込む相手を選んで「競合を確認」を押してください。")
        self.enable()

    def ask(self, question):
        value = simpledialog.askstring("Git で共有", question, parent=self.window)
        return value.strip() if value else ""

    def confirm(self, prompt):
        return messagebox.askyesno("Git で共有", prompt, parent=self.window, default="no")

    def init(self):
        if self.confirm(f"{self.root}\n\nこの曲に Git と Git LFS を設定しますか？"):
            self.refresh(lambda: team.initialize(self.root), "作者情報を確認して初回コミットを作ってください。")

    def author(self):
        name = self.ask("この曲で使う作者名")
        email = name and self.ask("コミット履歴に残るメールアドレス")
        if email:
            self.refresh(lambda: team.set_identity(self.root, self.state, name, email), "曲ごとの作者を設定しました。")

    def commit(self):
        s, msg = self.state, self.subject.get().strip()
        if not msg:
            self.notice.set("コミットの説明を入力してください。")
            self.entry.focus_set()
        elif self.confirm(f"{s.branch} に表示中の曲の変更をコミットしますか？\n{self.author_label.get()}\n\n{msg}"):
            self.refresh(lambda: team.commit(self.root, s, msg), "この PC に記録しました。共有するにはプッシュしてください。")

    def switch(self):
        branch = self.current.get()
        self.refresh(lambda: team.switch(self.root, self.state, branch), "ブランチを切り替えました。新しい作業用コピーを作ってください。")

    def create(self):
        branch = self.ask("新しいブランチ名  例  edit/bass")
        if branch:
            self.refresh(lambda: team.switch(self.root, self.state, branch, create=True), "新しいブランチに切り替えました。")

    def show_account(self):
        account = forgejo.lookup(self.state.origin) if self.state else None
        self.account.set("保存済みアカウント    " + account.user + "  /  " + account.host if account else "")

    def connect(self):
        state = self.state
        def done():
            self.connection = None
            self.show_account()
        def register(url):
            self.refresh(lambda: team.set_origin(self.root, state, url), "共有先を登録しました。まだ送信していません。")
        try:
            self.connection = ConnectionWindow(self.window, self.app.pool, origin=state.origin,
                                               accept=None if state.origin else register,
                                               register=True, on_close=done)
        except Invalid as exc:
            messagebox.showerror("Forgejo", str(exc), parent=self.window)

    def register(self):
        address = self.ask("共有先の HTTPS・SSH URL またはローカルの絶対パス\nパスワードやトークンは入力しないでください。")
        if address:
            self.refresh(lambda: team.set_origin(self.root, self.state, address), "共有先を登録しました。まだ送信していません。")

    def fetch(self):
        self.refresh(lambda: team.fetch(self.root, self.state), "共有版を取得しました。統合する相手を選んでください。", self.branches)

    def push(self):
        s = self.state
        self.show_account()
        if self.confirm(f"次の共有先へ履歴と音声素材を送信しますか？\n\n{s.origin}\n{self.account.get()}\n{s.branch}  →  origin/{s.branch}\n{s.head}\n\n送信後は共有先のメンバーがデータを取得できます。"):
            self.refresh(lambda: team.push(self.root, s), "現在のブランチを送信しました。")

    def preview(self):
        ref = self.options[self.target.get()]
        def done(report):
            self.plan = (ref, report)
            self.notice.set("事前判定が完了しました。曲は変更していません。")
            if resolution.selectable(report):
                self.notice.set("「競合を解決」で各トラックを試聴して採用する版を選択してください。")
                self.compare_btn.configure(text="競合を解決")
            show(self.review, plan_text(report, self.names))
        self.run(lambda: team.preview(self.root, self.state, ref), done)

    def compare(self):
        ref, report = self.plan
        state = self.state
        if self.options.get(self.target.get()) != ref:
            self.reset_plan()
            return
        labels = {"base": "共通の編集前  ·  " + report["base"][:8],
                  "left": "現在  ·  " + state.branch, "right": "相手  ·  " + self.target.get()}
        def submit(choices):
            self.refresh(lambda: resolution.stage(self.root, state, ref, report, choices), next_page=self.save)
        def done(result):
            self.notice.set("選択内容の反映後、コミットで確定できます。" if resolution.selectable(report)
                            else "比較が完了しました。曲は変更していません。")
            self.review_window = Review(self.window, self.app.pool, self.root, result, labels,
                                        conflicts=resolution.selectable(report), submit=submit)
        self.run(lambda: load_review(self.root, report), done)

    def merge(self):
        ref, report = self.plan
        s = self.state
        if ref != self.options.get(self.target.get()):
            self.reset_plan()
            return
        if self.confirm(f"{self.target.get()}  →  {s.branch}\n\n表示中の判定に従って統合しますか？"):
            self.refresh(lambda: team.integrate(self.root, s, ref, report), next_page=self.save)

    def cancel_merge(self):
        if self.confirm("未確定の統合だけを取り消し、統合前の状態に戻しますか？"):
            self.refresh(lambda: team.abort(self.root, self.state), "統合を取り消しました。")

    def close(self):
        if not self.busy and self.connection is None:
            self.window.grab_release()
            self.window.destroy()
            self.app.git_window = None
            self.app.load(self.root)
