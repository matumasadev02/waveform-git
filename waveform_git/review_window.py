"""Compare imported or committed performances on the same timeline in Tk."""
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

from .changes import delta
from .listen import Player, render_preview, suggest
from .native import require
from . import resolution
from .workspace import summary


def load_review(root, report):
    tracks = sorted(set(report["left"]["tracks"]) | set(report["right"]["tracks"]))
    versions = resolution.versions(root, report)
    logs = {}
    for side, field in resolution.SIDES.items():
        for key in tracks:
            if key in versions[side][1]:
                logs[side, key] = resolution.history(root, report[field], key)
    return tracks, versions, logs


def details(base, track):
    if not track:
        return "トラックなし"
    stats = summary(track)
    msg = f"音声 {stats['audio']}   MIDIノート {stats['notes']}"
    if not base:
        return msg + "   新規"
    if track == base:
        return msg + "   変更なし"
    diff = delta(base, track)
    msg += f"   変更 {len(diff['modified'])}   追加 {len(diff['added'])}   削除 {len(diff['removed'])}"
    if diff["settings_changed"]:
        msg += "   設定差あり"
    if diff["moves"]:
        m = diff["moves"][0]
        if m["from"] is not None and m["to"] is not None:
            msg += f"\n先頭の移動   {m['from']:.3f} → {m['to']:.3f} 秒"
    return msg


def byline(row):
    sha, name, email, date, subject = row
    return f"{name} <{email}>   {date.replace('T', ' ')}   {sha}\n{subject}"


class Review:
    def __init__(self, parent, pool, root, data, labels, *, conflicts=(), submit=None, sources=None):
        self.parent, self.pool, self.root = parent, pool, root
        self.keys, self.versions, self.logs = data
        self.labels, self.conflicts, self.submit = labels, conflicts, submit
        self.sources = sources or {}
        self.keys.sort(key=lambda k: (k not in conflicts, k))
        self.picks, self.cache, self.bounces, self.wav_buttons = {}, {}, {}, {}
        self.player = Player()
        self.temp = TemporaryDirectory(prefix="wg-listen-")
        self.active = self.rendering = None
        self.ticket = 0
        self.timer = None
        self.key = None
        w = self.window = tk.Toplevel(parent)
        w.title("Waveform Git  /  " + ("競合の解決" if conflicts else "演奏の比較"))
        w.geometry("954x728")
        w.minsize(820, 660)
        w.transient(parent)
        w.protocol("WM_DELETE_WINDOW", self.close)
        w.grab_set()
        self.selection = tk.StringVar()
        self.mark = tk.StringVar()
        self.start = tk.StringVar()
        self.length = tk.StringVar(value="8")
        self.message = tk.StringVar()
        self.count = tk.StringVar()
        head = tk.Frame(w, bg="#17243b", padx=17, pady=11)
        head.pack(fill="x")
        title = "トラックごとに採用する版を選択" if conflicts else "編集前後の演奏を比較"
        tk.Label(head, text=title, bg="#17243b", fg="white", font=("TkDefaultFont", 13, "bold")).pack(side="left")
        tk.Label(head, textvariable=self.count, bg="#17243b", fg="#bdcedd").pack(side="right")
        foot = ttk.Frame(w, padding=(16, 8))
        foot.pack(side="bottom", fill="x")
        self.apply = ttk.Button(foot, text="選択を反映", style="Action.TButton", command=self.confirm)
        if conflicts:
            self.apply.pack(side="right", padx=5)
        ttk.Button(foot, text="閉じる", command=self.close).pack(side="right")
        ttk.Label(foot, textvariable=self.message, wraplength=510, foreground="#16655b").pack(side="left")
        explanation = "単独トラックの簡易試聴です。音声は WAV 素材、MIDI は一定テンポの確認音です。エフェクトやミキサーは省略します。"
        explanation += "\n「WAV 指定」で、その版の曲頭から書き出した音声に切り替えられます。指定はこの画面内だけで有効です。"
        if self.logs:
            explanation += "\n表示する作者はトラックの Git 履歴に基づきます。採用は設定を含むトラック全体に適用します。"
        ttk.Label(w, text=explanation, wraplength=760, foreground="#465b72").pack(side="bottom", fill="x", padx=17, pady=4)
        bar = ttk.Frame(w, padding=(16, 10, 16, 2))
        bar.pack(fill="x")
        self.combo = ttk.Combobox(bar, textvariable=self.selection, state="readonly")
        self.combo.pack(side="left", fill="x", expand=True)
        self.combo.bind("<<ComboboxSelected>>", self.change_track)
        if conflicts:
            ttk.Button(bar, text="次の未選択", command=self.next_track).pack(side="left", padx=5)
        time = ttk.Frame(w, padding=(16, 6))
        time.pack(fill="x")
        ttk.Label(time, text="開始（秒）").pack(side="left")
        ttk.Entry(time, textvariable=self.start, width=10).pack(side="left", padx=6)
        ttk.Label(time, text="長さ（秒）").pack(side="left")
        ttk.Combobox(time, textvariable=self.length, values=(3, 5, 8, 10, 15), width=4,
                     state="readonly").pack(side="left", padx=6)
        ttk.Button(time, text="変更箇所へ", command=self.focus_change).pack(side="left")
        ttk.Button(time, text="停止", command=self.stop).pack(side="right")
        self.cards = {}
        for side, label in labels.items():
            row = tk.Frame(w, bg="white", highlightthickness=1, highlightbackground="#d6dfec", padx=12, pady=5)
            row.pack(fill="both", expand=True, padx=16, pady=4)
            buttons = ttk.Frame(row)
            buttons.pack(side="right", padx=4)
            play = ttk.Button(buttons, text="▶ 試聴", command=lambda s=side: self.play(s))
            play.grid(row=0, column=0, sticky="ew")
            wav_button = ttk.Button(buttons, text="WAV 指定", command=lambda s=side: self.use_wav(s))
            wav_button.grid(row=1, column=0, sticky="ew")
            self.wav_buttons[side] = wav_button
            if self.logs:
                ttk.Button(buttons, text="履歴", command=lambda s=side: self.history(s)).grid(row=1, column=1, sticky="ew")
            pick = ttk.Radiobutton(buttons, text="採用", variable=self.mark, value=side, command=self.choose)
            if conflicts:
                pick.grid(row=0, column=1, padx=6)
            tk.Label(row, text=label, anchor="w", bg="white", fg="#17243b", font=("TkDefaultFont", 11, "bold")).pack(fill="x")
            info = tk.Label(row, bg="white", fg="#213957", justify="left", anchor="w")
            info.pack(fill="x")
            author = tk.Label(row, bg="white", fg="#526884", justify="left", anchor="w")
            author.pack(fill="x")
            self.cards[side] = (row, info, author, play, pick)
        self.change_track()
        self.start.trace_add("write", lambda *_: self.stop())
        self.length.trace_add("write", lambda *_: self.stop())

    def track_name(self, key):
        return next((ts[key]["props"].get("name") or key for _, ts in self.versions.values() if key in ts), key)

    def mark_rows(self):
        titles = []
        for k in self.keys:
            badge = ""
            if k in self.conflicts:
                badge = "採用済  " + self.labels[self.picks[k]] if k in self.picks else "未選択"
            titles.append(f"{k}   {self.track_name(k)}    {badge}")
        self.combo.configure(values=titles)
        self.combo.current(self.keys.index(self.key))
        self.count.set(f"選択済み  {len(self.picks)} / {len(self.conflicts)}" if self.conflicts
                       else f"比較対象  {len(self.keys)} トラック")
        self.apply.configure(state="normal" if self.conflicts and len(self.picks) == len(self.conflicts)
                             and self.rendering is None else "disabled")
        for side, (row, _, _, _, pick) in self.cards.items():
            pick.configure(state="normal" if self.key in self.conflicts else "disabled")
            row.configure(highlightbackground="#16655b" if self.mark.get() == side else "#d6dfec")

    def change_track(self, event=None):
        self.stop()
        self.key = self.keys[max(0, self.combo.current())]
        self.mark.set(self.picks.get(self.key, ""))
        self.mark_rows()
        self.focus_change()
        original = self.versions["base"][1].get(self.key)
        for side, (_, info, author, play, _) in self.cards.items():
            t = self.versions[side][1].get(self.key)
            records = self.logs.get((side, self.key), [])
            author.configure(text=byline(records[0]) if records else "")
            bounce = self.bounces.get((self.key, side))
            self.wav_buttons[side].configure(text="WAV 解除" if bounce else "WAV 指定")
            info.configure(text=("指定 WAV  " + bounce.name if bounce else details(original, t)))
            play.configure(state="normal" if bounce or t and (summary(t)["audio"] or summary(t)["notes"]) else "disabled")
        if self.conflicts and self.key not in self.conflicts:
            self.message.set("このトラックは競合していないため、自動で統合されます。")

    def use_wav(self, side):
        self.stop()
        key = self.key, side
        if key in self.bounces:
            del self.bounces[key]
        else:
            path = filedialog.askopenfilename(parent=self.window, title=self.labels[side] + " の曲頭からの WAV",
                                              filetypes=[("WAV", "*.wav")])
            if not path:
                return
            self.bounces[key] = Path(path)
        start = self.start.get()
        self.change_track()
        self.start.set(start)
        self.message.set("この版は指定 WAV を試聴します。" if key in self.bounces else "素材の試聴に戻しました。")

    def next_track(self):
        todo = [k for k in self.conflicts if k not in self.picks]
        if todo:
            self.combo.current(self.keys.index(todo[0]))
            self.change_track()

    def choose(self):
        if self.key in self.conflicts:
            self.picks[self.key] = self.mark.get()
            self.mark_rows()

    def history(self, side):
        lines = [byline(row) for row in self.logs.get((side, self.key), [])]
        messagebox.showinfo("このトラックの履歴（直近3件）", "\n\n".join(lines) or "履歴なし", parent=self.window)

    def focus_change(self):
        self.stop()
        variants = [(s, t.get(self.key)) for s, t in self.versions.values()]
        self.start.set(f"{suggest(variants):.3f}")
        self.message.set("各版を同じ位置から試聴できます。")

    def stop(self):
        self.ticket += 1
        if self.timer is not None:
            self.window.after_cancel(self.timer)
            self.timer = None
        self.player.stop()
        self.active = None
        self.message.set("停止しました。")
        for _, _, _, play, _ in self.cards.values():
            play.configure(text="▶ 試聴")

    def play(self, side):
        again = self.active == side
        self.stop()
        if again:
            return
        try:
            start, seconds = float(self.start.get()), int(self.length.get())
            require(0 <= start < 86400 and 0 < seconds <= 15, "開始位置は 0〜86399 秒で指定してください。")
        except ValueError:
            self.message.set("開始位置を秒数で指定してください。")
            return
        self.active = side
        ticket = self.ticket
        bounce = self.bounces.get((self.key, side))
        key = self.key, side, start, seconds, bounce
        self.message.set("試聴用の音声を準備しています…")
        self.cards[side][3].configure(text="■ 停止")
        shared, tracks = self.versions[side]
        def start_player(path, audible):
            self.player.play(path)
            self.message.set(f"{self.labels[side]}   {start:.3f} 〜 {start+seconds:.3f} 秒" if audible
                             else "この区間は無音です。必要に応じて開始位置を変更してください。")
            self.timer = self.window.after(seconds*1000, self.stop)
        def finish():
            if not future.done():
                self.window.after(60, finish)
                return
            if self.rendering is future:
                self.rendering = None
                self.mark_rows()
            if ticket != self.ticket:
                return
            try:
                self.cache[key] = path, future.result()
                start_player(*self.cache[key])
            except Exception as exc:
                self.stop()
                self.message.set(str(exc)[:145])
        if bounce is None and key in self.cache:
            try:
                start_player(*self.cache[key])
            except Exception as exc:
                self.stop()
                self.message.set(str(exc)[:145])
            return
        path = Path(self.temp.name) / (uuid4().hex + ".wav")
        future = self.rendering = self.pool.submit(render_preview, self.root, shared, tracks.get(self.key),
                                                    start, seconds, path, self.sources.get(side), bounce)
        self.mark_rows()
        self.window.after(60, finish)

    def confirm(self):
        self.stop()
        if self.rendering or not self.submit or set(self.picks) != set(self.conflicts):
            return
        changes = "\n".join(f"{k}  {self.track_name(k)}  →  {self.labels[self.picks[k]]}" for k in self.conflicts)
        if messagebox.askyesno("選択内容を確認", changes + "\n\n競合のない変更も含めて反映しますか？\n確定は次の画面でコミットします。",
                               parent=self.window, default="no"):
            self.close()
            self.submit(dict(self.picks))

    def close(self):
        self.stop()
        if self.rendering:
            self.message.set("試聴ファイルの準備が終わり次第、閉じます。")
            if not getattr(self, "closing", False):
                self.closing = True
                def wait_close():
                    if self.rendering:
                        self.window.after(80, wait_close)
                    else:
                        self.close()
                self.window.after(80, wait_close)
            return
        self.window.grab_release()
        self.window.destroy()
        if isinstance(self.parent, tk.Toplevel):
            self.parent.grab_set()
        self.temp.cleanup()
