#!/usr/bin/env python3
"""去气口 · 桌面版

拖入音/视频文件，自动检测句间气口并剪掉，音画同步收紧。
底层用 ffmpeg + silencedetect，核心思路来自开源项目 remove-breath-gaps (MIT)。
"""
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from tkinterdnd2 import DND_FILES, TkinterDnD

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine  # noqa: E402


APP_TITLE = "去气口 · 口播气口自动剪辑"
BG = "#1e2229"
FG = "#e6e9ef"
ACCENT = "#4a9eff"
CARD = "#272c35"
MUTED = "#8b94a6"


class App(TkinterDnD.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("720x600")
        self.minsize(640, 520)
        self.configure(bg=BG)
        self.src = None
        self.plan_data = None
        self.q = queue.Queue()
        self.vars = {
            "threshold": tk.StringVar(value="-26"),
            "min_gap": tk.StringVar(value="0.20"),
            "tail": tk.StringVar(value="0.08"),
            "pre": tk.StringVar(value="0.15"),
        }

        self._build_style()
        self._build_ui()
        self.after(100, self._poll)

    # ---------- 外观 ----------
    def _build_style(self):
        s = ttk.Style(self)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure(".", background=BG, foreground=FG,
                    fieldbackground="#1a1d23", borderwidth=0)
        s.configure("TFrame", background=BG)
        s.configure("Card.TFrame", background=CARD)
        s.configure("TLabel", background=BG, foreground=FG,
                    font=("Microsoft YaHei UI", 10))
        s.configure("Muted.TLabel", background=BG, foreground=MUTED,
                    font=("Microsoft YaHei UI", 9))
        s.configure("Card.TLabel", background=CARD, foreground=FG,
                    font=("Microsoft YaHei UI", 10))
        s.configure("Title.TLabel", background=BG, foreground=FG,
                    font=("Microsoft YaHei UI", 16, "bold"))
        s.configure("Sub.TLabel", background=BG, foreground=MUTED,
                    font=("Microsoft YaHei UI", 9))
        s.configure("TButton", background="#333945", foreground=FG,
                    font=("Microsoft YaHei UI", 10), padding=(12, 7),
                    borderwidth=0)
        s.map("TButton", background=[("active", "#414a5b")])
        s.configure("Go.TButton", background=ACCENT, foreground="#0d1117",
                    font=("Microsoft YaHei UI", 11, "bold"), padding=(18, 10))
        s.map("Go.TButton", background=[("active", "#66b0ff")])
        s.configure("TEntry", fieldbackground="#1a1d23", foreground=FG,
                    insertcolor=FG, font=("Consolas", 11))
        s.configure("TProgressbar", background=ACCENT, troughcolor="#1a1d23",
                    borderwidth=0)

    # ---------- 界面 ----------
    def _build_ui(self):
        # 网格布局：报告区吸收多余高度，底部按钮永远有完整高度
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky="ew", padx=24, pady=(20, 6))
        ttk.Label(head, text="去气口", style="Title.TLabel").pack(anchor="w")
        ttk.Label(head, style="Sub.TLabel",
                  text="口播录音/视频的句间气口、换气声自动剪掉，音画同步收紧"
                  ).pack(anchor="w", pady=(2, 0))

        # 文件区
        fbox = ttk.Frame(self)
        fbox.grid(row=1, column=0, sticky="ew", padx=24, pady=10)
        self.file_lbl = ttk.Label(fbox, text="还没有选文件", style="Muted.TLabel")
        self.file_lbl.pack(side="left")
        ttk.Button(fbox, text="选择文件…", command=self.choose).pack(side="right")

        # 参数区
        pbox = ttk.Frame(self, style="Card.TFrame")
        pbox.grid(row=2, column=0, sticky="ew", padx=24, pady=8)
        ttk.Label(pbox, text="松紧调节", style="Card.TLabel").pack(
            anchor="w", padx=16, pady=(12, 6))

        grid = ttk.Frame(pbox, style="Card.TFrame")
        grid.pack(fill="x", padx=16, pady=(0, 12))
        grid.columnconfigure(1, weight=1)

        rows = [
            ("threshold", "灵敏度阈值", "-26",
             "背景噪大调 -22，录音很干净调 -30"),
            ("min_gap", "最小气口", "0.20",
             "短于此秒数的停顿不动，0.15 更紧凑 / 0.30 只剪大气口"),
            ("tail", "句尾保留", "0.08",
             "上一句说完后留一小截"),
            ("pre", "句首缓冲", "0.15",
             "下一句开口前留缓冲，切到字就加大到 0.20"),
        ]
        for i, (key, name, _, hint) in enumerate(rows):
            ttk.Label(grid, text=name, style="Card.TLabel").grid(
                row=i, column=0, sticky="w", pady=4)
            ttk.Entry(grid, textvariable=self.vars[key], width=8).grid(
                row=i, column=1, sticky="w", padx=10, pady=4)
            ttk.Label(grid, text=hint, style="Muted.TLabel").grid(
                row=i, column=2, sticky="w", padx=6)

        # 报告区
        self.report = tk.Text(self, height=9, bg="#1a1d23", fg=FG,
                              insertbackground=FG, relief="flat", wrap="word",
                              font=("Microsoft YaHei UI", 10),
                              padx=12, pady=10, state="disabled")
        self.report.grid(row=3, column=0, sticky="nsew", padx=24, pady=10)

        self.bar = ttk.Progressbar(self, length=400, mode="indeterminate")
        self.bar.grid(row=4, column=0, sticky="ew", padx=24, pady=(0, 4))

        self.status = ttk.Label(self, text="拖一个文件进来，或点「选择文件…」",
                                 style="Muted.TLabel")
        self.status.grid(row=5, column=0, sticky="ew", padx=24, pady=(0, 12))

        # 按钮
        btns = ttk.Frame(self)
        btns.grid(row=6, column=0, sticky="ew", padx=24, pady=(0, 20))
        self.analyze_btn = ttk.Button(btns, text="1 · 先分析",
                                      command=self.do_analyze)
        self.analyze_btn.pack(side="left")
        self.go_btn = ttk.Button(btns, text="2 · 开始剪", style="Go.TButton",
                                 command=self.do_render, state="disabled")
        self.go_btn.pack(side="right")

        # 拖拽
        self.drop_target_register(DND_FILES)
        self.dnd_bind("<<Drop>>", self._on_drop)

    # ---------- 拖放 ----------
    def _on_drop(self, event):
        try:
            for p in self.tk.splitlist(event.data):
                p = p.strip().strip('"')
                if os.path.isfile(p):
                    self.set_file(p)
                    return
        except Exception:
            pass

    # ---------- 文件选择 ----------
    def choose(self):
        p = filedialog.askopenfilename(
            title="选择要剪的音频或视频",
            filetypes=[("音视频文件", "*.mp3 *.wav *.m4a *.aac *.flac *.ogg "
                                     "*.mp4 *.mov *.mkv *.avi *.m4v *.flv"),
                       ("所有文件", "*.*")])
        if p:
            self.set_file(p)

    def set_file(self, path):
        self.src = path
        name = os.path.basename(path)
        size = os.path.getsize(path) / 1024 / 1024
        self.file_lbl.configure(text=f"{name}  ({size:.1f} MB)",
                                style="TLabel", foreground=ACCENT)
        self.status.configure(text="点「先分析」看看能剪掉多少")
        self.plan_data = None
        self.go_btn.configure(state="disabled")
        self.write(f"已载入：{name}\n点「先分析」检测气口分布。\n")

    # ---------- 读参数 ----------
    def _params(self):
        p = {}
        for k in self.vars:
            try:
                p[k] = float(self.vars[k].get().strip())
            except ValueError:
                raise engine.EngineError(f"参数 {k} 填的不是数字")
        return p

    def write(self, text):
        self.report.configure(state="normal")
        self.report.delete("1.0", "end")
        self.report.insert("1.0", text)
        self.report.configure(state="disabled")

    def append(self, text):
        self.report.configure(state="normal")
        self.report.insert("end", text)
        self.report.see("end")
        self.report.configure(state="disabled")

    # ---------- 分析 ----------
    def do_analyze(self):
        if not self.src:
            messagebox.showinfo("先选文件", "请先选择或拖入一个音频/视频文件。")
            return
        try:
            p = self._params()
        except engine.EngineError as e:
            messagebox.showerror("参数不对", str(e))
            return

        self.analyze_btn.configure(state="disabled")
        self.go_btn.configure(state="disabled")
        self.status.configure(text="正在分析…")
        self.bar.start(12)
        threading.Thread(target=self._analyze_worker, args=(p,),
                         daemon=True).start()

    def _analyze_worker(self, p):
        try:
            d = engine.plan(self.src, p["threshold"], p["min_gap"],
                            p["tail"], p["pre"])
            self.q.put(("ok", d))
        except Exception as e:
            self.q.put(("err", str(e)))

    # ---------- 渲染 ----------
    def do_render(self):
        if not self.plan_data:
            return
        src = self.src
        stem, ext = os.path.splitext(src)
        out = f"{stem}_去气口{ext}"
        self.bar.start(12)
        self.status.configure(text="正在剪辑，请稍候…")
        self.go_btn.configure(state="disabled")
        threading.Thread(target=self._render_worker, args=(out,),
                         daemon=True).start()

    def _render_worker(self, out):
        try:
            engine.render(self.src, out, self.plan_data)
            self.q.put(("done", out))
        except Exception as e:
            self.q.put(("err", str(e)))

    # ---------- 消息循环 ----------
    def _poll(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "ok":
                    d = payload
                    self.plan_data = d
                    self.bar.stop()
                    self.analyze_btn.configure(state="normal")
                    self.go_btn.configure(state="normal")
                    pct = (d["removed"] / d["total"] * 100) if d["total"] else 0
                    kind_txt = "视频（音画同步剪）" if d["info"]["has_video"] else "音频"
                    self.write(
                        f"检测到气口 {d['gap_count']} 处，其中 {d['cut_count']} 处可剪\n"
                        f"原长 {d['total']:.1f} 秒 → 剪后 {d['new_total']:.1f} 秒\n"
                        f"共剪掉 {d['removed']:.1f} 秒（收紧 {pct:.0f}%）\n"
                        f"类型：{kind_txt}\n\n"
                        "听感不满意就调上面的参数重新分析：\n"
                        "· 下句开头被切到字 → 句首缓冲调到 0.20\n"
                        "· 还是太拖 → 最小气口调到 0.15\n"
                        "· 太赶像机器人 → 句尾保留 0.12、最小气口 0.30\n"
                        "· 呼吸声还在 → 阈值调到 -22\n")
                    self.status.configure(text="分析完成，点「开始剪」出片")
                elif kind == "done":
                    out = payload
                    self.bar.stop()
                    self.go_btn.configure(state="normal")
                    self.status.configure(text=f"完成：{os.path.basename(out)}")
                    self.append(f"\n完成，已保存到：\n{out}")
                    try:
                        os.startfile(os.path.dirname(out))
                    except Exception:
                        pass
                elif kind == "err":
                    self.bar.stop()
                    self.analyze_btn.configure(state="normal")
                    self.go_btn.configure(state="normal")
                    self.status.configure(text="出错了")
                    messagebox.showerror("出错了", payload)
        except queue.Empty:
            pass
        self.after(100, self._poll)


def root_split(data):
    """把拖进来的路径字符串拆成路径列表（兼容旧调用）。"""
    if isinstance(data, bytes):
        data = data.decode("utf-8", "ignore")
    return [p.strip().strip('"') for p in data.strip().strip("{}").split("}") if p.strip()]


if __name__ == "__main__":
    App().mainloop()
