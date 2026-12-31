"""Desktop for Waveform performance editing and Git collaboration."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import team
from .git_window import GitWindow
from .connection_window import ConnectionWindow
from .review_window import Review

from .changes import import_track
from .history import git
from .native import Invalid, require
from .workspace import pack, split, verify

INK = "#17243b"
TEXT = "#465b72"
PAPER = "#f2f5fa"
ACCENT = "#16655b"


def open_directory(folder):
    if os.name == "nt":
        os.startfile(folder)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])


def review_text(plan):
    d = plan["delta"]
    lines = [f"{plan['track']}   {d['name']}     " + ("変更あり" if plan["changed"] else "変更なし")]
    lines.append(f"音声クリップ  {d['before']['audio']} → {d['after']['audio']}      "
                 f"MIDIノート  {d['before']['notes']} → {d['after']['notes']}")
    lines.append(f"クリップの追加 {len(d['added'])} 件   削除 {len(d['removed'])} 件   "
                 f"変更 {len(d['modified'])} 件")
    if d["moves"]:
        m = d["moves"][0]
        lines.append(f"先頭の移動  {m['from']:.4f} → {m['to']:.4f} 秒")
    if plan["ignored_settings"]:
        lines.append("ミキサーやプラグインの設定は元のまま維持します。")
    if plan["clears_performance"]:
        lines.append("演奏が空になるため、この画面では反映できません。")
    return "\n".join(lines)


def check_index(folder):
    if (folder / ".git").exists():
        require(not git(folder, "ls-files", "-u"), "未解決の Git 競合があります。")


class App:
    def __init__(self, window):
        self.window = window
        window.title("Waveform Git")
        window.geometry("830x720")
        window.minsize(750, 670)
        window.configure(bg=PAPER)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.busy = False
        self.folder = self.delivery = self.pending = self.git_window = self.audition = None
        window.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(window)
        style.theme_use("clam")
        style.configure("TButton", font=("TkDefaultFont", 10), padding=(13, 8), borderwidth=0,
                        background="#e3eaf3", foreground=INK)
        style.map("TButton", background=[("active", "#d2dfed")], foreground=[("disabled", "#8794a4")])
        style.configure("Action.TButton", background=ACCENT, foreground="white")
        style.map("Action.TButton", background=[("disabled", "#d8e3e5"), ("active", "#0f5148")],
                  foreground=[("disabled", "#708087")])
        style.configure("Treeview", rowheight=27, borderwidth=0, foreground=INK, background="white",
                        fieldbackground="white")
        style.configure("Treeview.Heading", foreground=TEXT, background="#edf2f7", borderwidth=0,
                        padding=5)
        style.map("Treeview", background=[("selected", "#c8e9e1")], foreground=[("selected", "#103f37")])
        self.buttons = []
        self.title = tk.StringVar(value="Waveform 14  /  ネイティブ Edit")
        self.status = tk.StringVar(value="新しい曲は「Edit を分割」から始めます。")
        self.detail = tk.StringVar(value="トラックを選び、作業用コピーから保存済みの Edit を指定してください。")
        top = tk.Frame(window, bg=INK, padx=22, pady=14)
        top.pack(fill="x")
        tk.Label(top, text="Waveform Git", bg=INK, fg="white",
                 font=("Segoe UI", 19, "bold")).pack(side="left")
        self.connection = None
        self.share = self.add(top, "Git で共有", self.open_git, True, "right")
        self.connect_button = self.add(top, "Forgejo に接続", self.connect, False, "right")
        tk.Label(top, textvariable=self.title, bg=INK, fg="#bdcedd").pack(side="right", padx=14)
        controls = tk.Frame(window, bg=PAPER, padx=22, pady=12)
        controls.pack(fill="x")
        self.add(controls, "Edit を分割", self.create)
        self.add(controls, "曲フォルダを開く", self.choose)
        self.add(controls, "共有先から複製", self.clone_song)
        self.browse = self.add(controls, "保存場所", self.browse_folder)
        self.export = self.add(controls, "作業用コピーを作る", self.checkout, True, "right")
        panel = tk.Frame(window, bg="white", padx=14, pady=12)
        panel.pack(fill="both", expand=True, padx=22)
        self.stats = tk.Label(panel, bg="white", fg=TEXT, anchor="w")
        self.stats.pack(fill="x", pady=(0, 8))
        table = tk.Frame(panel, bg="white")
        table.pack(fill="both", expand=True)
        self.rows = ttk.Treeview(table, show="headings", selectmode="browse", height=7,
                                 columns=("key", "name", "audio", "midi", "notes", "plugins"))
        for col, title, width in zip(self.rows["columns"],
                ("キー", "トラック", "音声", "MIDI", "ノート", "プラグイン"), (83, 250, 65, 65, 80, 100)):
            self.rows.heading(col, text=title, anchor="w")
            self.rows.column(col, width=width, stretch=col == "name", anchor="w")
        bar = ttk.Scrollbar(table, command=self.rows.yview)
        self.rows.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.rows.pack(side="left", fill="both", expand=True)
        self.rows.bind("<<TreeviewSelect>>", self.invalidate)
        bottom = tk.Frame(window, bg="white", padx=14, pady=10)
        bottom.pack(fill="x", padx=22, pady=(10, 0))
        actions = tk.Frame(bottom, bg="white")
        actions.pack(fill="x")
        tk.Label(actions, text="担当パートの演奏を取り込む", bg="white", fg=INK,
                 font=("TkDefaultFont", 11, "bold")).pack(side="left")
        self.apply = self.add(actions, "反映する", self.apply_plan, True, "right")
        self.listen = self.add(actions, "前後を試聴", self.listen_edit, False, "right")
        self.preview = self.add(actions, "Edit を選んで比較", self.compare, False, "right")
        tk.Label(bottom, textvariable=self.detail, height=6, bg="white", fg=TEXT, anchor="nw",
                 justify="left", wraplength=660).pack(fill="x", pady=(8, 0))
        tk.Label(window, textvariable=self.status, fg=ACCENT, bg=PAPER, height=2, anchor="w",
                 wraplength=690, justify="left").pack(fill="x", padx=22, pady=7)
        self.enable()

    def add(self, parent, text, callback, primary=False, side="left"):
        btn = ttk.Button(parent, text=text, command=callback, style="Action.TButton" if primary else "TButton")
        btn.pack(side=side, padx=(0, 7))
        self.buttons.append(btn)
        return btn

    def close(self):
        if not self.busy and self.git_window is None and self.connection is None:
            self.pool.shutdown(wait=False)
            self.window.destroy()

    def enable(self):
        for b in self.buttons:
            b.configure(state="disabled" if self.busy else "normal")
        if not self.busy:
            for b, ok in ((self.export, self.folder), (self.browse, self.folder), (self.share, self.folder),
                          (self.preview, self.rows.selection()), (self.apply, self.pending),
                          (self.listen, self.audition)):
                b.configure(state="normal" if ok else "disabled")

    def invalidate(self, _=None):
        self.pending = self.audition = None
        self.detail.set("ミキサーとプラグインの設定は維持します。Git のコミットや送信は行いません。")
        self.enable()

    def run(self, task, done):
        if self.busy:
            return
        self.busy = True
        self.enable()
        self.status.set("処理中です。完了までお待ちください…")
        future = self.pool.submit(task)

        def finish():
            if not future.done():
                self.window.after(70, finish)
                return
            self.busy = False
            try:
                done(future.result())
            except Exception as exc:
                self.status.set("処理を停止しました。")
                messagebox.showerror("Waveform Git", str(exc), parent=self.window)
            finally:
                self.enable()
        self.window.after(70, finish)

    def show_song(self, folder, report):
        self.invalidate()
        self.folder = folder
        self.delivery = None
        self.title.set(folder.name)
        self.rows.delete(*self.rows.get_children())
        for row in report["tracks"]:
            info = dict(row)
            if row.get("midi_check"):
                info["name"] += "  [MIDI音源を確認]"
            self.rows.insert("", "end", iid=row["key"], values=[info[c] for c in self.rows["columns"]])
        self.stats.configure(text=f"{len(report['tracks'])} トラック     {report['objects']} 素材     "
                                  f"{report['version']}")
        self.status.set(f"検証済み   {folder}")

    def load(self, folder):
        def task():
            check_index(folder)
            return verify(folder)
        self.run(task, lambda report: self.show_song(folder, report))

    def open_git(self):
        self.invalidate()
        self.git_window = GitWindow(self)

    def connect(self):
        try:
            self.connection = ConnectionWindow(self.window, self.pool, accept=self.clone_song,
                                               on_close=lambda: setattr(self, "connection", None))
        except Invalid as exc:
            messagebox.showerror("Forgejo", str(exc), parent=self.window)

    def clone_song(self, address=None):
        if address is None:
            address = simpledialog.askstring("共有先から複製", "信頼する共有先の HTTPS・SSH URL または絶対パス\nパスワードやトークンは入力しないでください。", parent=self.window)
        if not address:
            return
        parent = filedialog.askdirectory(title="曲フォルダを作成する場所を選択")
        if not parent:
            return
        name = simpledialog.askstring("曲の保存場所", "新しい曲フォルダ名", parent=self.window)
        if not name:
            return
        name = name.strip()
        if not name or name in (".", "..") or any(c in name for c in '/\\:*?"<>|'):
            messagebox.showerror("曲の保存場所", "フォルダ名を確認してください。", parent=self.window)
            return
        dest = Path(parent) / name
        def task():
            team.clone(address.strip(), dest)
            return verify(dest)
        self.run(task, lambda report: self.show_song(dest, report))

    def choose(self):
        selected = filedialog.askdirectory(title="edit.json が入った曲フォルダを選択")
        if selected:
            self.load(Path(selected))

    def edit_path(self):
        return filedialog.askopenfilename(title="保存済みの Edit を選択",
            initialdir=str(self.delivery or self.folder or Path.home()),
            filetypes=[("Waveform Edit", "*.tracktionedit")])

    def create(self):
        path = self.edit_path()
        if not path:
            return
        parent = filedialog.askdirectory(title="新しい曲フォルダの保存先を選択")
        if parent:
            folder = Path(parent) / (Path(path).stem + "-git")
            self.run(lambda: split(Path(path), folder), lambda report: self.show_song(folder, report))

    def browse_folder(self):
        open_directory(self.delivery or self.folder)

    def checkout(self):
        root = self.folder
        folder = root / "work" / datetime.now().strftime("edit-%Y%m%d-%H%M%S-%f")
        def task():
            check_index(root)
            return pack(root, folder)
        def done(report):
            self.invalidate()
            self.delivery = folder
            self.status.set("Waveform の Projects で作業フォルダを開き、Session を編集して Save edit で保存してください。")
            open_directory(folder)
        self.run(task, done)

    def compare(self):
        key, = self.rows.selection()
        path = self.edit_path()
        if not path:
            return
        self.invalidate()
        root = self.folder
        audio = {}
        args = (root, Path(path), key, Path(path).with_name("base.json"))
        def task():
            check_index(root)
            return import_track(*args, audition=audio)
        def done(plan):
            if self.rows.selection() != (key,):
                self.status.set("選択が変わりました。もう一度比較してください。")
                return
            self.detail.set(review_text(plan))
            self.audition = key, audio
            if plan["changed"] and not plan["clears_performance"]:
                self.pending = (args, plan)
            self.status.set("比較が完了しました。まだ反映していません。")
        self.run(task, done)

    def listen_edit(self):
        key, audio = self.audition
        versions = {"base": (audio["shared"], {key: audio["before"]}),
                    "right": (audio["shared"], {key: audio["after"]})}
        self.review_window = Review(self.window, self.pool, self.folder, ([key], versions, {}),
                                    {"base": "取り込み前", "right": "取り込み後の候補"},
                                    sources={"right": audio["sources"]})

    def apply_plan(self):
        args, plan = self.pending
        self.pending = None
        def task():
            check_index(args[0])
            import_track(*args, apply=True, expected=plan)
            return verify(args[0])
        def done(report):
            self.show_song(args[0], report)
            self.status.set(f"{plan['track']} を反映しました。「Git で共有」で確認してコミットできます。")
        self.run(task, done)


def main():
    window = tk.Tk()
    App(window)
    window.mainloop()


if __name__ == "__main__":
    main()
