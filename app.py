# -*- coding: utf-8 -*-
"""
视频拆分 / 合并 小工具（Tkinter 界面）

- 拆分：把视频按「固定时长(秒)」或「段数」无损切成多个短视频。
- 合并：把多个视频按列表顺序无损拼成一个完整视频。
全部使用 ffmpeg 流复制，不重新编码。
"""

import os
import threading
import queue
import traceback

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import ffmpeg_utils as fu

# 拖拽支持（tkinterdnd2）。装不上时自动降级为只用按钮选择。
try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    _DND = True
except Exception:
    _DND = False


def _expand_paths(paths, into_videos=True):
    """把拖入/选中的混合路径展开成视频文件列表（文件夹自动展开）。"""
    result = []
    for p in paths:
        p = p.strip()
        if not p:
            continue
        if os.path.isdir(p):
            result.extend(fu.find_videos(p))
        elif os.path.isfile(p) and (not into_videos or fu.is_video(p)):
            result.append(p)
    # 去重保序
    seen, uniq = set(), []
    for p in result:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


class DropList(ttk.Frame):
    """一个带拖拽提示的列表区：上方拖拽提示 + 下方文件列表。"""

    def __init__(self, master, hint, on_change=None):
        super().__init__(master)
        self.on_change = on_change
        self.paths = []

        self.drop = tk.Label(
            self, text=hint, height=3, relief="ridge", bd=2,
            bg="#f3f4f6", fg="#374151", cursor="hand2", justify="center",
        )
        self.drop.pack(fill="x", padx=2, pady=(2, 4))

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(body, selectmode="extended", activestyle="none")
        sb = ttk.Scrollbar(body, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        if _DND:
            for w in (self.drop, self.listbox):
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", self._on_drop)

    def _on_drop(self, event):
        paths = self.winfo_toplevel().tk.splitlist(event.data)
        self.add(_expand_paths(paths))

    def add(self, paths):
        for p in paths:
            if p not in self.paths:
                self.paths.append(p)
                self.listbox.insert("end", os.path.basename(p))
        if self.on_change:
            self.on_change()

    def remove_selected(self):
        for i in reversed(self.listbox.curselection()):
            del self.paths[i]
            self.listbox.delete(i)
        if self.on_change:
            self.on_change()

    def clear(self):
        self.paths.clear()
        self.listbox.delete(0, "end")
        if self.on_change:
            self.on_change()

    def move(self, delta):
        sel = list(self.listbox.curselection())
        if not sel:
            return
        if delta < 0 and sel[0] == 0:
            return
        if delta > 0 and sel[-1] == len(self.paths) - 1:
            return
        order = sel if delta < 0 else list(reversed(sel))
        for i in order:
            j = i + delta
            self.paths[i], self.paths[j] = self.paths[j], self.paths[i]
            t = self.listbox.get(i)
            self.listbox.delete(i)
            self.listbox.insert(j, t)
        self.listbox.selection_clear(0, "end")
        for i in sel:
            self.listbox.selection_set(i + delta)
        if self.on_change:
            self.on_change()


class App:
    def __init__(self, root):
        self.root = root
        root.title("视频拆分 / 合并工具")
        root.geometry("680x560")
        root.minsize(560, 480)

        self.q = queue.Queue()
        self.busy = False

        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True, padx=8, pady=8)
        self._build_split_tab(nb)
        self._build_merge_tab(nb)

        # 共用日志区
        logf = ttk.LabelFrame(root, text="日志")
        logf.pack(fill="both", expand=False, padx=8, pady=(0, 6))
        self.log = tk.Text(logf, height=8, state="disabled", wrap="word")
        ls = ttk.Scrollbar(logf, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=ls.set)
        self.log.pack(side="left", fill="both", expand=True)
        ls.pack(side="right", fill="y")

        self.progress = ttk.Progressbar(root, mode="determinate", maximum=1000)
        self.progress.pack(fill="x", padx=8, pady=(0, 8))

        self.root.after(100, self._drain_queue)

    # ---------- 拆分页 ----------
    def _build_split_tab(self, nb):
        tab = ttk.Frame(nb)
        nb.add(tab, text="  拆分  ")

        hint = "把视频文件或文件夹拖到这里" if _DND else "（拖拽不可用，请用下方按钮选择）"
        self.split_list = DropList(tab, hint)
        self.split_list.pack(fill="both", expand=True, padx=4, pady=4)

        btns = ttk.Frame(tab)
        btns.pack(fill="x", padx=4)
        ttk.Button(btns, text="选择文件", command=self._pick_split_files).pack(side="left")
        ttk.Button(btns, text="选择文件夹", command=self._pick_split_folder).pack(side="left", padx=4)
        ttk.Button(btns, text="移除所选", command=self.split_list.remove_selected).pack(side="left")
        ttk.Button(btns, text="清空", command=self.split_list.clear).pack(side="left", padx=4)

        opt = ttk.Frame(tab)
        opt.pack(fill="x", padx=4, pady=8)
        self.mode = tk.StringVar(value="duration")
        ttk.Radiobutton(opt, text="按固定时长", variable=self.mode,
                        value="duration", command=self._sync_mode).pack(side="left")
        ttk.Radiobutton(opt, text="按段数", variable=self.mode,
                        value="count", command=self._sync_mode).pack(side="left", padx=(8, 16))
        self.value = tk.StringVar(value="30")
        ttk.Entry(opt, textvariable=self.value, width=8).pack(side="left")
        self.unit = ttk.Label(opt, text="秒/段")
        self.unit.pack(side="left", padx=6)

        self.split_btn = ttk.Button(tab, text="开始拆分", command=self._start_split)
        self.split_btn.pack(pady=4)

    def _sync_mode(self):
        self.unit.config(text="秒/段" if self.mode.get() == "duration" else "段")

    def _pick_split_files(self):
        files = filedialog.askopenfilenames(title="选择视频文件")
        if files:
            self.split_list.add(_expand_paths(files))

    def _pick_split_folder(self):
        folder = filedialog.askdirectory(title="选择文件夹（批量处理里面所有视频）")
        if folder:
            vids = fu.find_videos(folder)
            if not vids:
                messagebox.showinfo("提示", "该文件夹里没有找到视频文件。")
            self.split_list.add(vids)

    # ---------- 合并页 ----------
    def _build_merge_tab(self, nb):
        tab = ttk.Frame(nb)
        nb.add(tab, text="  合并  ")

        hint = "把要合并的视频拖到这里（按列表从上到下的顺序拼接）" if _DND \
            else "（拖拽不可用，请用下方按钮选择）"
        self.merge_list = DropList(tab, hint)
        self.merge_list.pack(fill="both", expand=True, padx=4, pady=4)

        btns = ttk.Frame(tab)
        btns.pack(fill="x", padx=4)
        ttk.Button(btns, text="选择文件", command=self._pick_merge_files).pack(side="left")
        ttk.Button(btns, text="选择文件夹", command=self._pick_merge_folder).pack(side="left", padx=4)
        ttk.Button(btns, text="↑ 上移", command=lambda: self.merge_list.move(-1)).pack(side="left")
        ttk.Button(btns, text="↓ 下移", command=lambda: self.merge_list.move(1)).pack(side="left", padx=4)
        ttk.Button(btns, text="移除所选", command=self.merge_list.remove_selected).pack(side="left")
        ttk.Button(btns, text="清空", command=self.merge_list.clear).pack(side="left", padx=4)

        self.merge_btn = ttk.Button(tab, text="开始合并", command=self._start_merge)
        self.merge_btn.pack(pady=10)

    def _pick_merge_files(self):
        files = filedialog.askopenfilenames(title="选择要合并的视频")
        if files:
            self.merge_list.add(_expand_paths(files))

    def _pick_merge_folder(self):
        folder = filedialog.askdirectory(title="选择文件夹（按文件名顺序合并里面所有视频）")
        if folder:
            self.merge_list.add(fu.find_videos(folder))

    # ---------- 日志 / 进度 ----------
    def _log(self, msg):
        self.q.put(("log", msg))

    def _set_progress(self, frac):
        self.q.put(("progress", frac))

    def _drain_queue(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self.log.config(state="normal")
                    self.log.insert("end", payload + "\n")
                    self.log.see("end")
                    self.log.config(state="disabled")
                elif kind == "progress":
                    self.progress["value"] = payload * 1000
                elif kind == "done":
                    self._set_busy(False)
        except queue.Empty:
            pass
        self.root.after(100, self._drain_queue)

    def _set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.split_btn.config(state=state)
        self.merge_btn.config(state=state)

    # ---------- 拆分执行 ----------
    def _start_split(self):
        if self.busy:
            return
        files = list(self.split_list.paths)
        if not files:
            messagebox.showwarning("提示", "请先添加要拆分的视频。")
            return
        try:
            num = float(self.value.get())
        except ValueError:
            messagebox.showwarning("提示", "请输入有效的数字。")
            return
        mode = self.mode.get()
        if num <= 0:
            messagebox.showwarning("提示", "数值必须大于 0。")
            return

        self._set_busy(True)
        threading.Thread(target=self._run_split, args=(files, mode, num), daemon=True).start()

    def _run_split(self, files, mode, num):
        total = len(files)
        ok = 0
        try:
            for idx, f in enumerate(files, 1):
                name = os.path.basename(f)
                if mode == "duration":
                    self._log(f"[{idx}/{total}] 按 {num:g} 秒拆分：{name}")
                    cb = lambda fr, i=idx: self._set_progress(((i - 1) + fr) / total)
                    parts = fu.split_by_duration(f, num, progress_cb=cb)
                else:
                    self._log(f"[{idx}/{total}] 拆成 {int(num)} 段：{name}")
                    cb = lambda fr, i=idx: self._set_progress(((i - 1) + fr) / total)
                    parts = fu.split_by_count(f, int(num), progress_cb=cb)
                out_dir = os.path.dirname(parts[0]) if parts else ""
                self._log(f"      ✓ 生成 {len(parts)} 段 → {out_dir}")
                ok += 1
        except Exception as e:
            self._log(f"      ✗ 出错：{e}")
            self._log(traceback.format_exc().strip().splitlines()[-1])
        finally:
            self._set_progress(1.0)
            self._log(f"拆分完成：成功 {ok}/{total} 个文件。")
            self.q.put(("done", None))

    # ---------- 合并执行 ----------
    def _start_merge(self):
        if self.busy:
            return
        files = list(self.merge_list.paths)
        if len(files) < 2:
            messagebox.showwarning("提示", "请至少添加 2 个视频再合并。")
            return

        ext = os.path.splitext(files[0])[1] or ".mp4"
        out = filedialog.asksaveasfilename(
            title="保存合并后的视频",
            defaultextension=ext,
            initialfile="合并结果" + ext,
            initialdir=os.path.dirname(files[0]),
        )
        if not out:
            self._set_busy(False)
            return

        self._set_busy(True)
        threading.Thread(target=self._run_merge, args=(files, out), daemon=True).start()

    def _run_merge(self, files, out):
        try:
            self._log(f"按顺序合并 {len(files)} 个视频：")
            for i, f in enumerate(files, 1):
                self._log(f"   {i}. {os.path.basename(f)}")
            fu.merge(files, out, progress_cb=self._set_progress)
            self._log(f"✓ 合并完成 → {out}")
        except Exception as e:
            self._log(f"✗ 合并失败：{e}")
        finally:
            self._set_progress(1.0)
            self.q.put(("done", None))


def main():
    try:
        root = TkinterDnD.Tk() if _DND else tk.Tk()
        App(root)
        root.mainloop()
    except Exception:
        # pythonw 没有控制台，崩溃时把错误写进日志并弹窗，避免闪退看不到原因
        info = traceback.format_exc()
        try:
            log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "crash.log")
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(info)
        except Exception:
            log_path = "crash.log"
        try:
            from tkinter import messagebox as _mb
            _mb.showerror("启动失败", f"{info}\n\n详细已写入 {log_path}")
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
