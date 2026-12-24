# -*- coding: utf-8 -*-
"""
WinJunkCleaner 终极版
=====================================================================
功能：
  A. 一键清空所有垃圾：扫描全部白名单类别 -> 汇总确认 -> 直接清理。
     保留硬性路径黑名单（SafetyGuard）、占用跳过、日志与释放汇总。
     四类高危项（回收站/休眠/还原点/WinSxS）不参与一键清理，需用标准版单独处理。

  B. 系统重装前置向导（先备份，再引导）：
     1) 备份个人数据（桌面/文档/下载/图片/音乐/视频/OneDrive）到自选目录；
     2) 导出已安装程序清单、导出网卡驱动、创建系统还原点；
     3) 校验备份（文件数/体积/清单），全部通过后才允许打开官方重置入口；
     4) 点击后打开 Windows 设置 -> 恢复 -> 重置此电脑，由用户亲自确认。

     本工具【绝不】自动执行 diskpart clean / format / systemreset / 删除系统分区。
     真正的重装动作始终由 Windows 官方界面完成，避免误操作造成不可逆损失。

依赖：pip install customtkinter（或使用随附 EXE）
打包：pyinstaller -F -w -n WinJunkCleanerUltimate windows_junk_cleaner_ultimate.py
"""

import os
import sys
import ctypes
import queue
import threading
import subprocess
from datetime import datetime

import tkinter as tk
from tkinter import ttk, messagebox, filedialog

try:
    import customtkinter as ctk
    HAS_CTK = True
except Exception:
    HAS_CTK = False

    class _NoCtk:
        CTk = object

    ctk = _NoCtk()

import windows_junk_cleaner as base

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class UltimateApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("WinJunkCleaner 终极版 — 一键清理 / 系统重装前置向导")
        self.geometry("1180x820")
        self.minsize(1020, 700)

        self.q = queue.Queue()
        self.busy = False
        self.pending_items = []
        self.backup_ok = False
        self.last_backup_root = ""
        self.is_admin = False
        try:
            self.is_admin = ctypes.windll.shell32.IsUserAnAdmin() != 0
        except Exception:
            pass

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        self.build_ui()
        self.after(120, self.pump)

    # ---------------------------------------------------------------- UI
    def build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        head = ctk.CTkFrame(self, corner_radius=14)
        head.grid(row=0, column=0, padx=14, pady=(12, 8), sticky="ew")
        ctk.CTkLabel(head, text="WinJunkCleaner 终极版",
                     font=ctk.CTkFont(size=23, weight="bold")).pack(anchor="w", padx=18, pady=(12, 2))
        ctk.CTkLabel(head,
                     text="一键清空垃圾（安全白名单 + 硬性黑名单）  |  系统重装前置向导（先备份、后验证、再官方重置）",
                     font=ctk.CTkFont(size=12)).pack(anchor="w", padx=18, pady=(0, 6))
        ctk.CTkLabel(head,
                     text=("权限：管理员" if self.is_admin
                           else "权限：普通用户（还原点导出等步骤可能受限，建议管理员运行）"),
                     text_color=("#4ade80" if self.is_admin else "#facc15"),
                     font=ctk.CTkFont(size=11)).pack(anchor="w", padx=18, pady=(0, 12))

        # 上半区：一键清理
        top = ctk.CTkFrame(self, corner_radius=14)
        top.grid(row=1, column=0, padx=14, pady=8, sticky="ew")
        ctk.CTkLabel(top, text="① 一键清空所有垃圾",
                     font=ctk.CTkFont(size=16, weight="bold")).grid(
                         row=0, column=0, sticky="w", padx=16, pady=(12, 4))
        ctk.CTkLabel(top,
                     text="涵盖：TEMP 残留 / *-updater / WinGet / uv·pip·npm 缓存 / Windows\\Temp / "
                          "日志·WER / 缩略图·着色器 / Edge 缓存。\n"
                          "不含高危项（回收站、休眠文件、还原点、WinSxS）——请用标准版单独处理。",
                     font=ctk.CTkFont(size=11), justify="left").grid(
                         row=1, column=0, sticky="w", padx=16, pady=(0, 10))
        ctk.CTkButton(top, text="一键扫描并清理", height=44, fg_color="#dc2626",
                      hover_color="#b91c1c", command=self.one_click_clean)\
            .grid(row=0, column=1, rowspan=2, padx=(10, 16), pady=10, sticky="ns")
        self.clean_stat = ctk.CTkLabel(top, text="尚未执行", font=ctk.CTkFont(size=12))
        self.clean_stat.grid(row=2, column=0, columnspan=2, sticky="w", padx=16, pady=(0, 10))

        # 中部：日志
        mid = ctk.CTkFrame(self, corner_radius=14)
        mid.grid(row=2, column=0, padx=14, pady=8, sticky="nsew")
        mid.grid_columnconfigure(0, weight=1)
        mid.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(mid, text="执行日志", font=ctk.CTkFont(size=13, weight="bold"))\
            .grid(row=0, column=0, sticky="w", padx=14, pady=(8, 2))
        self.progress = ctk.CTkProgressBar(mid)
        self.progress.set(0)
        self.progress.grid(row=0, column=0, sticky="e", padx=14, pady=(8, 2))
        self.logbox = ctk.CTkTextbox(mid, height=170, wrap="none",
                                     font=ctk.CTkFont(size=11))
        self.logbox.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 10))
        for tag, col in (("info", "#9ca3af"), ("warn", "#facc15"),
                         ("error", "#f87171"), ("success", "#4ade80"),
                         ("preview", "#60a5fa")):
            self.logbox.tag_config(tag, foreground=col)
        self.logbox.configure(state="disabled")

        # 下部：备份与重置
        bot = ctk.CTkFrame(self, corner_radius=14)
        bot.grid(row=3, column=0, padx=14, pady=(0, 12), sticky="ew")
        ctk.CTkLabel(bot, text="② 系统重装前置向导（先备份 → 再验证 → 最后官方重置）",
                     font=ctk.CTkFont(size=16, weight="bold"))\
            .grid(row=0, column=0, columnspan=3, sticky="w", padx=16, pady=(12, 4))
        warn = ("安全边界：本工具不会自动重装系统，也不会执行 diskpart / format / 删除系统分区。"
                "它只做完整备份与校验，然后带你进入 Windows 官方『重置此电脑』界面，由你亲自点确认。")
        ctk.CTkLabel(bot, text=warn, text_color="#facc15", font=ctk.CTkFont(size=11),
                     wraplength=900, justify="left").grid(
                         row=1, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 8))

        ctk.CTkLabel(bot, text="备份目标目录：").grid(row=2, column=0, sticky="w", padx=16)
        self.backup_entry = ctk.CTkEntry(bot, width=520,
                                         placeholder_text="选择一个空间充足的非系统盘目录，例如 D:\\Backup")
        self.backup_entry.grid(row=2, column=1, sticky="w", padx=6)
        ctk.CTkButton(bot, text="浏览...", width=80, command=self.pick_backup_dir)\
            .grid(row=2, column=2, sticky="w", padx=6)

        ctk.CTkButton(bot, text="开始备份并校验", height=38, fg_color="#2563eb",
                      hover_color="#1d4ed8", command=self.start_backup)\
            .grid(row=3, column=0, padx=16, pady=10, sticky="w")
        self.reset_btn = ctk.CTkButton(bot, text="打开官方系统重置", height=38,
                                       fg_color="#6b7280", hover_color="#4b5563",
                                       state="disabled", command=self.open_reset)
        self.reset_btn.grid(row=3, column=1, padx=6, pady=10, sticky="w")
        self.backup_stat = ctk.CTkLabel(bot, text="备份状态：未开始", font=ctk.CTkFont(size=12))
        self.backup_stat.grid(row=4, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 12))

    # ---------------------------------------------------------------- 日志/队列
    def append_log(self, msg, level="info"):
        ts = datetime.now().strftime("%H:%M:%S")
        self.logbox.configure(state="normal")
        start = self.logbox.index("end")
        self.logbox.insert("end", "[%s] %s\n" % (ts, msg))
        self.logbox.tag_add(level, start, "end-1c")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def pump(self):
        try:
            while True:
                kind, a, b = self.q.get_nowait()
                if kind == "log":
                    self.append_log(a, b)
                elif kind == "progress":
                    self.progress.set(a / b if b else 0)
                elif kind == "confirm_clean":
                    self.ask_clean(a, b)
                elif kind == "clean_done":
                    self.on_clean_done(a)
                elif kind == "backup_done":
                    self.on_backup_done(a, b)
        except queue.Empty:
            pass
        self.after(120, self.pump)

    # ---------------------------------------------------------------- 一键清理
    def one_click_clean(self):
        if self.busy:
            messagebox.showinfo("提示", "请等待当前任务完成。")
            return
        self.busy = True
        self.progress.set(0)
        self.append_log("一键清理：开始扫描全部安全类别（不含高危项）...", "info")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        try:
            sc = base.Scanner()
            fns = {
                "temp_residue": sc.scan_temp_residue,
                "updaters": sc.scan_updaters,
                "winget": sc.scan_winget,
                "pkgcache": sc.scan_pkgcache,
                "wintemp": sc.scan_wintemp,
                "logs_wer": sc.scan_logs_wer,
                "thumb_shader": sc.scan_thumb_shader,
                "edge_cache": sc.scan_edge_cache,
            }
            items = []
            for k, fn in fns.items():
                try:
                    got = fn()
                    items += got
                    self.q.put(("log", "  %s：%d 项" % (base.CATEGORY_NAMES[k], len(got)), "info"))
                except Exception as e:
                    self.q.put(("log", "  扫描 %s 出错：%s" % (k, e), "error"))
            items = [it for it in items if it["enabled"]]
            self.pending_items = items
            total = sum(it["size"] for it in items if it["path"])
            self.q.put(("confirm_clean", items, total))
        except Exception as e:
            self.busy = False
            self.q.put(("log", "扫描异常：%s" % e, "error"))

    def ask_clean(self, items, total):
        txt = ("即将一键清理 %d 项，预计释放 %s。\n\n"
               "确认执行？（占用中/无权限的对象会自动跳过并记录）"
               % (len(items), base.fmt_size(total)))
        if not messagebox.askyesno("一键清理确认", txt):
            self.busy = False
            self.append_log("已取消一键清理。", "warn")
            return
        self.append_log("用户确认，开始清理 %d 项..." % len(items), "info")
        cleaner = base.Cleaner(
            log=lambda m, l: self.q.put(("log", m, l)),
            progress=lambda d, t: self.q.put(("progress", d, t)),
            preview=False)
        threading.Thread(target=self._clean_worker, args=(cleaner, items), daemon=True).start()

    def _clean_worker(self, cleaner, items):
        cleaner.run(items)
        self.q.put(("clean_done", cleaner))

    def on_clean_done(self, cleaner):
        self.busy = False
        freed = cleaner.freed
        self.clean_stat.configure(
            text="上次清理：释放 %s · 成功 %d 项 · 跳过/失败 %d 项"
                 % (base.fmt_size(freed), cleaner.done_count - cleaner.failed, cleaner.failed))
        self.append_log("一键清理完成：共释放 %s，成功 %d 项，跳过/失败 %d 项。"
                        % (base.fmt_size(freed), cleaner.done_count - cleaner.failed,
                           cleaner.failed), "success")

    # ---------------------------------------------------------------- 备份向导
    def pick_backup_dir(self):
        d = filedialog.askdirectory(title="选择备份目标目录（建议非系统盘且空间充足）")
        if d:
            self.backup_entry.delete(0, "end")
            self.backup_entry.insert(0, d)

    def start_backup(self):
        if self.busy:
            messagebox.showinfo("提示", "请等待当前任务完成。")
            return
        target = self.backup_entry.get().strip()
        if not target:
            messagebox.showerror("错误", "请先选择备份目标目录。")
            return
        if not os.path.isdir(target):
            try:
                os.makedirs(target, exist_ok=True)
            except Exception as e:
                messagebox.showerror("错误", "无法创建备份目录：%s" % e)
                return
        self.busy = True
        self.backup_ok = False
        self.reset_btn.configure(state="disabled")
        self.backup_stat.configure(text="备份状态：进行中...")
        self.progress.set(0)
        self.append_log("开始系统备份前置流程，目标：%s" % target, "info")
        threading.Thread(target=self._backup_worker, args=(target,), daemon=True).start()

    def _run(self, cmd, shell=False, timeout=600):
        try:
            p = subprocess.Popen(cmd, shell=shell, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True,
                                 creationflags=0 if shell else CREATE_NO_WINDOW)
            out, _ = p.communicate(timeout=timeout)
            return p.returncode, out or ""
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
            return -999, (out or "") + "\n[超时]"
        except Exception as e:
            return -1, str(e)

    def _backup_worker(self, target):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        root = os.path.join(target, "WinJunkCleaner_Backup_%s" % stamp)
        problems = []
        try:
            os.makedirs(root, exist_ok=True)
            user = os.environ.get("USERPROFILE", "")
            folders = ["Desktop", "Documents", "Downloads", "Pictures",
                       "Music", "Videos", "OneDrive"]
            existing = [f for f in folders if os.path.isdir(os.path.join(user, f))]
            total_steps = len(existing) + 3
            step = 0

            for name in existing:
                step += 1
                src = os.path.join(user, name)
                dst = os.path.join(root, name)
                self.q.put(("log", "备份 %s -> %s" % (src, dst), "info"))
                logf = os.path.join(root, "_robocopy_%s.log" % name)
                rc, out = self._run(["robocopy", src, dst, "/E", "/COPY:DAT",
                                     "/R:1", "/W:1", "/NP", "/LOG:%s" % logf])
                if rc >= 8:
                    problems.append("%s 备份失败(rc=%d)" % (name, rc))
                    self.q.put(("log", "%s 备份失败，详见 %s" % (name, logf), "error"))
                else:
                    self.q.put(("log", "%s 备份完成" % name, "success"))
                self.q.put(("progress", step, total_steps))

            # 导出已安装程序清单
            step += 1
            progf = os.path.join(root, "_system_programs.txt")
            rc, out = self._run("winget list > \"%s\" 2>&1" % progf, shell=True, timeout=180)
            self.q.put(("log", "已导出程序清单：%s" % progf, "success"))
            self.q.put(("progress", step, total_steps))

            # 导出网卡驱动
            step += 1
            drvdir = os.path.join(root, "_drivers")
            os.makedirs(drvdir, exist_ok=True)
            rc, out = self._run(["DISM.exe", "/Online", "/Export-Driver",
                                 "/Destination:%s" % drvdir], timeout=900)
            if rc != 0:
                problems.append("驱动导出可能不完整(rc=%s)" % rc)
                self.q.put(("log", "驱动导出返回 %s，可能部分失败：%s" % (rc, out[-200:]), "warn"))
            else:
                self.q.put(("log", "网卡驱动已导出", "success"))
            self.q.put(("progress", step, total_steps))

            # 创建系统还原点
            step += 1
            ps = ("try { Checkpoint-Computer -Description 'WinJunkCleaner pre-reset' "
                  "-RestorePointType 'MODIFY_SETTINGS' -ErrorAction Stop; "
                  "Write-Output 'RP_OK' } catch { Write-Output ('RP_FAIL=' + $_.Exception.Message) }")
            rc, out = self._run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                 "-Command", ps], timeout=300)
            if "RP_OK" in out:
                self.q.put(("log", "系统还原点已创建", "success"))
            else:
                problems.append("系统还原点未创建（可能权限不足或系统保护关闭）")
                self.q.put(("log", "系统还原点未创建：%s" % out.strip()[-200:], "warn"))
            self.q.put(("progress", step, total_steps))

            # 校验：文件数与体积
            files = 0
            size = 0
            for dp, _, fs in os.walk(root):
                for f in fs:
                    try:
                        size += os.path.getsize(os.path.join(dp, f))
                        files += 1
                    except OSError:
                        pass
            manifest = os.path.join(root, "_MANIFEST.txt")
            with open(manifest, "w", encoding="utf-8") as fh:
                fh.write("Backup time: %s\n" % datetime.now().isoformat())
                fh.write("Root: %s\nFiles: %d\nSize bytes: %d\n" % (root, files, size))
                fh.write("Problems: %s\n" % ("; ".join(problems) if problems else "none"))
                fh.write("\nFolders:\n")
                for name in existing:
                    fh.write("  %s\n" % name)

            ok = (files > 0 and not any("失败" in p for p in problems))
            self.q.put(("backup_done", {"root": root, "files": files, "size": size,
                                        "problems": problems, "ok": ok}, None))
        except Exception as e:
            self.q.put(("log", "备份异常：%s" % e, "error"))
            self.q.put(("backup_done", {"root": root, "files": 0, "size": 0,
                                        "problems": [str(e)], "ok": False}, None))

    def on_backup_done(self, info, _):
        self.busy = False
        self.last_backup_root = info["root"]
        self.backup_ok = info["ok"]
        if info["ok"]:
            self.backup_stat.configure(
                text="备份状态：校验通过 · %d 个文件 · %s · %s"
                     % (info["files"], base.fmt_size(info["size"]), info["root"]),
                text_color="#4ade80")
            self.reset_btn.configure(state="normal", fg_color="#dc2626",
                                     hover_color="#b91c1c")
            self.append_log("备份校验通过，已解锁『打开官方系统重置』按钮。", "success")
        else:
            self.backup_stat.configure(
                text="备份状态：存在问题，未解锁重置 · %s" % "; ".join(info["problems"]),
                text_color="#f87171")
            self.append_log("备份未通过校验，重置入口保持锁定。请检查后重试。", "error")

    def open_reset(self):
        if not self.backup_ok:
            messagebox.showerror("未解锁", "请先完成备份并通过校验。")
            return
        guide = ("下一步由 Windows 官方界面完成：\n\n"
                 "1. 刚打开的『恢复』页面中，点击『重置此电脑』；\n"
                 "2. 选择『保留我的文件』或『删除所有内容』；\n"
                 "3. 选择『本地重新安装』或『云下载』；\n"
                 "4. 确认前请再次核对备份目录：\n   %s\n\n"
                 "本工具不会替你点击重置确认按钮。" % self.last_backup_root)
        try:
            os.startfile("ms-settings:recovery")
        except Exception:
            subprocess.Popen(["cmd", "/c", "start", "ms-settings:recovery"])
        messagebox.showinfo("系统重置指引", guide)


def main():
    if not HAS_CTK:
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror("缺少依赖",
                             "需要 customtkinter：\n    pip install customtkinter\n然后重新运行。")
        return
    app = UltimateApp()
    app.mainloop()


if __name__ == "__main__":
    main()
