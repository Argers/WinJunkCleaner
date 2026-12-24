# -*- coding: utf-8 -*-
"""
WinJunkCleaner Pro - 全能合一版
=====================================================================
把标准版 + 终极版合并为一个程序，并新增：

  A. 垃圾清理（四标签页之一）
     - 勾选列表 / 全盘扫描 / 一键清空 / 预览模式 / 逐项确认 / 高危二次确认
     - 复用 windows_junk_cleaner 的 Scanner / Cleaner / SafetyGuard

  B. 临时目录重定向（可自定义）
     - 一键把【用户级】TEMP/TMP 从 C:\\Users\\...\\AppData\\Local\\Temp 改到 D:\\Temp
     - 系统级 TEMP (C:\\Windows\\TEMP) 绝不改动
     - 一键回滚到设置前的原值（记录在回滚配置里）
     - 提示：新启动的程序立即生效，已运行的程序需重启

  C. 每周自动清理计划任务
     - 清理【用户临时目录】与【系统临时目录】中超过 N 天的文件（默认 7 天）
     - 只删文件、跳过占用、受 SafetyGuard 约束
     - 计划任务通过本 EXE 的静默参数 --scheduled-clean 执行，无需弹窗

  D. 系统重装前置向导
     - 备份个人数据 -> 导出程序/驱动 -> 创建还原点 -> 校验 -> 引导官方重置
     - 绝不自动执行 format / diskpart / systemreset

依赖：pip install customtkinter
打包：pyinstaller -F -w -n WinJunkCleanerPro windows_junk_cleaner_pro.py
"""

import os
import sys
import re
import json
import time
import shutil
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
APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False)
                                          else __file__))
DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA", APP_DIR), "WinJunkCleanerPro")
TASK_NAME = "WinJunkCleaner_WeeklyClean"
ROLLBACK_FILE = os.path.join(DATA_DIR, "env_rollback.json")
CLEAN_LOG = os.path.join(DATA_DIR, "last-clean.log")

DANGER_CMD = base.DANGER_CMD


# ================================================================ 视觉样式（统一字号/配色/间距）
# 主文字刻意调亮，深色主题下不再发灰；字号整体上调 3~5px。
TEXT_PRIMARY = "#F4F7FB"
TEXT_SECONDARY = "#CCD5E2"
TEXT_MUTED = "#A9B6C8"
ACCENT = "#5B9CF8"
ACCENT_DARK = "#3B7DD8"
SUCCESS = "#4ADE80"
WARNING = "#FBBF24"
DANGER = "#F87171"
DANGER_DARK = "#B91C1C"
CARD_BG = "#232936"
CARD_BORDER = "#3A4356"
TREE_BG = "#1B202B"
TREE_HEAD = "#2E3A4E"

FONT_TREE = ("Segoe UI", 13)
# CTkFont 必须在 Tk 根窗口创建后才能实例化，故延迟到 __init__ 中初始化。
FONT_TITLE = FONT_H2 = FONT_H3 = FONT_BODY = None
FONT_BODY_BOLD = FONT_SMALL = FONT_LOG = FONT_BTN = None


def init_fonts():
    global FONT_TITLE, FONT_H2, FONT_H3, FONT_BODY
    global FONT_BODY_BOLD, FONT_SMALL, FONT_LOG, FONT_BTN
    FONT_TITLE = ctk.CTkFont(size=32, weight="bold")
    FONT_H2 = ctk.CTkFont(size=19, weight="bold")
    FONT_H3 = ctk.CTkFont(size=16, weight="bold")
    FONT_BODY = ctk.CTkFont(size=15)
    FONT_BODY_BOLD = ctk.CTkFont(size=15, weight="bold")
    FONT_SMALL = ctk.CTkFont(size=13)
    FONT_LOG = ctk.CTkFont(size=14)
    FONT_BTN = ctk.CTkFont(size=15, weight="bold")


# ================================================================ 通用工具

def ensure_data_dir():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
    except Exception:
        pass


def run_cmd(cmd, shell=False, timeout=180):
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


def ps_quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def get_user_env(name):
    rc, out = run_cmd(["powershell", "-NoProfile", "-Command",
                       "[Environment]::GetEnvironmentVariable(%s,'User')" % ps_quote(name)])
    return out.strip() if rc == 0 else ""


def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


# ================================================================ 静默清理（计划任务调用）

def scheduled_clean(temp_dir, days, include_system, log_path):
    """静默清理：删除临时目录中超过 days 天的文件。只删文件，跳过占用。"""
    guard = base.SafetyGuard()
    lines = []
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines.append("=== 每周自动清理 %s ===" % stamp)
    lines.append("用户临时目录: %s" % temp_dir)
    lines.append("保留天数: %s" % days)
    lines.append("含系统临时目录: %s" % ("是" if include_system else "否"))

    targets = [temp_dir]
    windir = os.environ.get("WINDIR", r"C:\Windows")
    if include_system:
        targets.append(os.path.join(windir, "Temp"))

    cutoff = time.time() - float(days) * 86400
    removed = 0
    freed = 0
    skipped = 0

    for t in targets:
        if not t or not os.path.isdir(t):
            lines.append("[跳过] 目录不存在: %s" % t)
            continue
        lines.append("-- 扫描 %s" % t)
        for root, dirs, files in os.walk(t, topdown=True, onerror=lambda e: None):
            dirs[:] = [d for d in dirs
                       if not os.path.islink(os.path.join(root, d))
                       and guard.allow(os.path.join(root, d))]
            for f in files:
                fp = os.path.join(root, f)
                try:
                    if not guard.allow(fp):
                        skipped += 1
                        continue
                    st = os.stat(fp)
                    if st.st_mtime < cutoff:
                        os.remove(fp)
                        freed += st.st_size
                        removed += 1
                    else:
                        skipped += 1
                except Exception:
                    skipped += 1
        # 删除过期的空目录（自底向上，仅空且过期）
        for root, dirs, files in os.walk(t, topdown=False, onerror=lambda e: None):
            for d in dirs:
                dp = os.path.join(root, d)
                try:
                    if not os.listdir(dp) and os.path.getmtime(dp) < cutoff and guard.allow(dp):
                        os.rmdir(dp)
                except Exception:
                    pass

    lines.append("删除文件: %d 个" % removed)
    lines.append("释放空间: %s" % base.fmt_size(freed))
    lines.append("保留/跳过: %d 个" % skipped)
    lines.append("=== 完成 ===")
    text = "\n".join(lines)
    if log_path:
        try:
            ensure_data_dir()
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(text + "\n\n")
        except Exception:
            pass
    return text


def parse_scheduled_args(argv):
    temp_dir = "D:\\Temp"
    days = 7
    include_system = True
    for i, a in enumerate(argv):
        if a == "--temp-dir" and i + 1 < len(argv):
            temp_dir = argv[i + 1]
        elif a == "--days" and i + 1 < len(argv):
            try:
                days = int(argv[i + 1])
            except ValueError:
                pass
        elif a == "--include-system":
            include_system = True
        elif a == "--no-system":
            include_system = False
    return temp_dir, days, include_system


# ================================================================ 主界面

class ProApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        init_fonts()
        self.title("WinJunkCleaner Pro — 全能合一版")
        self.geometry("1500x1020")
        self.minsize(1240, 860)

        self.q = queue.Queue()
        self.busy = False
        self.items = []
        self.iid_map = {}
        self.check = {}
        self.freed_total = 0
        self.pending_items = []
        self.admin = is_admin()

        self.scope_vars = {k: ctk.BooleanVar(value=True) for k in base.SCAN_KEYS}
        self.preview_var = ctk.BooleanVar(value=True)
        self.peritem_var = ctk.BooleanVar(value=False)

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        self.build_ui()
        self.after(120, self.pump)
        self.refresh_env_display()
        self.refresh_task_status()

    # ------------------------------------------------------------ UI 框架
    def build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        head = ctk.CTkFrame(self, corner_radius=18, fg_color=CARD_BG,
                            border_width=1, border_color=CARD_BORDER)
        head.grid(row=0, column=0, padx=20, pady=(18, 12), sticky="ew")

        bar = ctk.CTkFrame(head, fg_color="transparent")
        bar.pack(fill="x", padx=26, pady=(18, 4))
        ctk.CTkLabel(bar, text="WinJunkCleaner Pro",
                     font=FONT_TITLE, text_color=TEXT_PRIMARY).pack(side="left")
        tag = ctk.CTkLabel(bar, text="  全能系统维护中心  ",
                           font=FONT_SMALL, text_color=ACCENT,
                           fg_color="#243449", corner_radius=8)
        tag.pack(side="left", padx=(18, 0), pady=(10, 0))

        ctk.CTkLabel(head,
                     text="垃圾清理   ·   临时目录重定向   ·   每周自动维护   ·   系统重装前置向导",
                     font=FONT_BODY, text_color=TEXT_SECONDARY)\
            .pack(anchor="w", padx=28, pady=(2, 8))

        badge = ctk.CTkLabel(head,
                             text=("●  管理员权限 — 全部功能可用" if self.admin
                                   else "●  普通权限 — 计划任务与系统目录清理需管理员运行"),
                             font=FONT_SMALL,
                             text_color=(SUCCESS if self.admin else WARNING))
        badge.pack(anchor="w", padx=28, pady=(0, 16))

        seg = ctk.CTkSegmentedButton(head, values=["深色", "浅色"], font=FONT_SMALL,
                                     command=lambda v: ctk.set_appearance_mode(
                                         "dark" if v == "深色" else "light"))
        seg.set("深色")
        seg.place(relx=0.93, rely=0.34)

        # 自绘标签导航栏：固定在内容区上方，左对齐，避免 CTkTabview
        # 内部固定按钮高度与自定义字体冲突导致标签栏悬浮错位。
        self._tab_names = ("垃圾清理", "临时目录设置", "每周自动清理", "系统重置向导")
        self._tab_buttons = {}
        self._tab_panels = {}

        nav = ctk.CTkFrame(self, corner_radius=16, fg_color=CARD_BG,
                           border_width=1, border_color=CARD_BORDER)
        nav.grid(row=1, column=0, padx=20, pady=(0, 10), sticky="ew")
        nav_inner = ctk.CTkFrame(nav, fg_color="transparent")
        nav_inner.pack(fill="x", padx=12, pady=8)
        for i, name in enumerate(self._tab_names):
            btn = ctk.CTkButton(
                nav_inner, text=name, font=FONT_BODY_BOLD, height=46,
                corner_radius=12, fg_color="transparent",
                text_color=TEXT_SECONDARY, hover_color=CARD_BORDER,
                command=lambda n=name: self.switch_tab(n))
            btn.pack(side="left", padx=(0, 10))
            self._tab_buttons[name] = btn

        panels = ctk.CTkFrame(self, corner_radius=16, fg_color=CARD_BG,
                              border_width=1, border_color=CARD_BORDER)
        panels.grid(row=2, column=0, padx=20, pady=(0, 20), sticky="nsew")
        panels.grid_columnconfigure(0, weight=1)
        panels.grid_rowconfigure(0, weight=1)
        for name in self._tab_names:
            panel = ctk.CTkFrame(panels, fg_color="transparent")
            self._tab_panels[name] = panel

        self.build_clean_tab(self._tab_panels["垃圾清理"])
        self.build_temp_tab(self._tab_panels["临时目录设置"])
        self.build_schedule_tab(self._tab_panels["每周自动清理"])
        self.build_reset_tab(self._tab_panels["系统重置向导"])
        self.switch_tab("垃圾清理")

    def switch_tab(self, name):
        """切换标签页：只显示选中面板，并高亮对应导航按钮。"""
        for n, panel in self._tab_panels.items():
            if n == name:
                panel.grid(row=0, column=0, sticky="nsew")
            else:
                panel.grid_forget()
        for n, btn in self._tab_buttons.items():
            if n == name:
                btn.configure(fg_color=ACCENT, text_color="#FFFFFF")
            else:
                btn.configure(fg_color="transparent", text_color=TEXT_SECONDARY)

    # ------------------------------------------------------------ Tab1 垃圾清理
    def build_clean_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(2, weight=1)

        top = ctk.CTkFrame(tab, corner_radius=16, fg_color=CARD_BG,
                           border_width=1, border_color=CARD_BORDER)
        top.grid(row=0, column=0, sticky="ew", padx=18, pady=(18, 8))
        ctk.CTkLabel(top, text="①  选择扫描范围", font=FONT_H2, text_color=TEXT_PRIMARY)\
            .grid(row=0, column=0, columnspan=4, sticky="w", padx=18, pady=(14, 4))
        for i, k in enumerate(base.SCAN_KEYS):
            ctk.CTkCheckBox(top, text=base.CATEGORY_NAMES[k], variable=self.scope_vars[k],
                            font=FONT_BODY)\
                .grid(row=1 + i // 4, column=i % 4, sticky="w", padx=18, pady=5)
        ctk.CTkSwitch(top, text="预览模式（只记录不删除）", variable=self.preview_var,
                      font=FONT_BODY)\
            .grid(row=3, column=0, columnspan=2, sticky="w", padx=18, pady=(10, 14))
        ctk.CTkSwitch(top, text="逐项确认", variable=self.peritem_var, font=FONT_BODY)\
            .grid(row=3, column=2, columnspan=2, sticky="w", padx=18, pady=(10, 14))

        btnf = ctk.CTkFrame(tab, corner_radius=16, fg_color="transparent")
        btnf.grid(row=1, column=0, sticky="ew", padx=18, pady=6)
        for i in range(6):
            btnf.grid_columnconfigure(i, weight=1)
        for i, (t, cmd, col) in enumerate([
            ("扫描", self.do_scan, ACCENT),
            ("全盘扫描", self.do_full_scan, ACCENT_DARK),
            ("全选", lambda: self.select_all(True), "#3B4557"),
            ("全不选", lambda: self.select_all(False), "#3B4557"),
            ("清理选中项", self.do_clean, DANGER_DARK),
            ("一键清空垃圾", self.one_click_clean, "#DC2626"),
        ]):
            ctk.CTkButton(btnf, text=t, font=FONT_BTN, height=46, fg_color=col,
                          command=cmd).grid(row=0, column=i, padx=5, pady=4, sticky="ew")

        mid = ctk.CTkFrame(tab, corner_radius=16, fg_color=CARD_BG,
                           border_width=1, border_color=CARD_BORDER)
        mid.grid(row=2, column=0, sticky="nsew", padx=18, pady=8)
        mid.grid_columnconfigure(0, weight=1)
        mid.grid_rowconfigure(0, weight=1)
        self._build_tree(mid)

        bot = ctk.CTkFrame(tab, corner_radius=16, fg_color=CARD_BG,
                           border_width=1, border_color=CARD_BORDER)
        bot.grid(row=3, column=0, sticky="ew", padx=18, pady=(8, 18))
        ctk.CTkLabel(bot, text="②  高危操作（需单独二次确认，不参与一键清理）",
                     font=FONT_H2, text_color=DANGER)\
            .pack(anchor="w", padx=18, pady=(14, 6))
        hb = ctk.CTkFrame(bot, fg_color="transparent")
        hb.pack(fill="x", padx=18)
        danger_defs = [
            ("清空回收站", "recyclebin"), ("关闭休眠 hiberfil.sys", "hibernate"),
            ("删除最旧还原点", "restorepoint"), ("DISM 清理 WinSxS", "dism"),
        ]
        for label, op in danger_defs:
            ctk.CTkButton(hb, text=label, font=FONT_BODY, width=180, height=38,
                          fg_color="#7F1D1D", hover_color="#991B1B",
                          command=lambda o=op: self.run_danger(o))\
                .pack(side="left", padx=5, pady=4)

        self.clean_stat = ctk.CTkLabel(bot, text="统计：—", font=FONT_BODY_BOLD,
                                       text_color=ACCENT)
        self.clean_stat.pack(anchor="w", padx=18, pady=(12, 6))
        self.logbox = ctk.CTkTextbox(bot, height=120, wrap="none", font=FONT_LOG)
        self.logbox.pack(fill="x", padx=18, pady=(0, 16))
        for tag, col in (("info", TEXT_SECONDARY), ("warn", WARNING),
                         ("error", DANGER), ("success", SUCCESS),
                         ("preview", "#7DB3FB")):
            self.logbox.tag_config(tag, foreground=col)
        self.logbox.configure(state="disabled")
        self.append_log("就绪。默认开启预览模式，可先扫描查看，再决定是否清理。", "info")

    def _build_tree(self, parent):
        style = ttk.Style()
        style.theme_use("default")
        style.configure("Treeview", background=TREE_BG, foreground=TEXT_PRIMARY,
                        fieldbackground=TREE_BG, rowheight=34, borderwidth=0,
                        font=FONT_TREE)
        style.configure("Treeview.Heading", background=TREE_HEAD, foreground="#FFFFFF",
                        font=("Segoe UI", 13, "bold"), padding=(6, 5))
        style.map("Treeview", background=[("selected", "#36639E")])
        cols = ("sel", "category", "name", "path", "size", "status")
        self.tree = ttk.Treeview(parent, columns=cols, show="headings", selectmode="browse")
        widths = {"sel": 54, "category": 180, "name": 230,
                  "path": 470, "size": 105, "status": 250}
        heads = {"sel": "选", "category": "类别", "name": "名称", "path": "路径",
                 "size": "大小", "status": "状态 / 说明"}
        for c in cols:
            self.tree.heading(c, text=heads[c])
            self.tree.column(c, width=widths[c],
                             anchor="center" if c in ("sel", "size") else "w",
                             stretch=(c == "path"))
        self.tree.tag_configure("danger", foreground=DANGER)
        self.tree.tag_configure("disabled", foreground=TEXT_MUTED)
        vs = ttk.Scrollbar(parent, orient="vertical", command=self.tree.yview)
        hs = ttk.Scrollbar(parent, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<Button-1>", self.on_tree_click)

    # ------------------------------------------------------------ Tab2 临时目录
    def build_temp_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(tab, text="用户级 TEMP / TMP 重定向",
                     font=FONT_H2, text_color=TEXT_PRIMARY)\
            .pack(anchor="w", padx=22, pady=(20, 6))
        note = ("只修改【当前用户】的 TEMP / TMP 环境变量，不动系统级 C:\\Windows\\TEMP。\n"
                "新启动的程序会立即使用新目录；已运行的程序（含豆包、浏览器、开发工具）需重启后才生效。\n"
                "C 盘原目录会保留，只是不再作为新程序的临时目录。")
        ctk.CTkLabel(tab, text=note, justify="left", font=FONT_BODY,
                     text_color=TEXT_SECONDARY)\
            .pack(anchor="w", padx=22, pady=(0, 14))

        info = ctk.CTkFrame(tab, corner_radius=16, fg_color=CARD_BG,
                            border_width=1, border_color=CARD_BORDER)
        info.pack(fill="x", padx=22, pady=8)
        ctk.CTkLabel(info, text="当前用户环境变量", font=FONT_H3, text_color=TEXT_PRIMARY)\
            .pack(anchor="w", padx=18, pady=(14, 6))
        self.env_temp_label = ctk.CTkLabel(info, text="TEMP：读取中...",
                                           font=FONT_BODY, text_color=TEXT_SECONDARY,
                                           anchor="w")
        self.env_temp_label.pack(anchor="w", padx=18, pady=3)
        self.env_tmp_label = ctk.CTkLabel(info, text="TMP：读取中...",
                                          font=FONT_BODY, text_color=TEXT_SECONDARY)
        self.env_tmp_label.pack(anchor="w", padx=18, pady=3)
        ctk.CTkButton(info, text="刷新", width=90, height=34, font=FONT_SMALL,
                      command=self.refresh_env_display)\
            .pack(anchor="e", padx=18, pady=(2, 14))

        setf = ctk.CTkFrame(tab, corner_radius=16, fg_color=CARD_BG,
                            border_width=1, border_color=CARD_BORDER)
        setf.pack(fill="x", padx=22, pady=10)
        ctk.CTkLabel(setf, text="新临时目录（可自定义，需以盘符开头）",
                     font=FONT_H3, text_color=TEXT_PRIMARY)\
            .pack(anchor="w", padx=18, pady=(14, 8))
        row = ctk.CTkFrame(setf, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=2)
        self.temp_entry = ctk.CTkEntry(row, width=520, height=42, font=FONT_BODY,
                                       placeholder_text="例如 D:\\Temp")
        self.temp_entry.insert(0, "D:\\Temp")
        self.temp_entry.pack(side="left", padx=(0, 10))
        ctk.CTkButton(row, text="浏览...", width=100, height=42, font=FONT_BODY,
                      command=self.pick_temp_dir).pack(side="left")
        ctk.CTkButton(setf, text="一键设置 TEMP / TMP", height=46, font=FONT_BTN,
                      fg_color=ACCENT, command=self.apply_temp_redirect)\
            .pack(fill="x", padx=18, pady=(12, 6))
        self.env_stat = ctk.CTkLabel(setf, text="", font=FONT_BODY,
                                     text_color=TEXT_SECONDARY)
        self.env_stat.pack(anchor="w", padx=18, pady=(2, 14))

        backf = ctk.CTkFrame(tab, corner_radius=16, fg_color=CARD_BG,
                             border_width=1, border_color=CARD_BORDER)
        backf.pack(fill="x", padx=22, pady=(8, 20))
        ctk.CTkLabel(backf, text="回滚到原路径", font=FONT_H3, text_color=TEXT_PRIMARY)\
            .pack(anchor="w", padx=18, pady=(14, 6))
        ctk.CTkLabel(backf, text="恢复为设置前的原值（自动记录）；若无记录则恢复为默认的 %LOCALAPPDATA%\\Temp。",
                     font=FONT_BODY, text_color=TEXT_SECONDARY)\
            .pack(anchor="w", padx=18, pady=2)
        ctk.CTkButton(backf, text="一键回滚", height=44, font=FONT_BTN,
                      fg_color=DANGER_DARK, command=self.rollback_temp)\
            .pack(fill="x", padx=18, pady=(10, 16))

    def pick_temp_dir(self):
        d = filedialog.askdirectory(title="选择新的临时目录")
        if d:
            self.temp_entry.delete(0, "end")
            self.temp_entry.insert(0, d)

    def refresh_env_display(self):
        t = get_user_env("TEMP") or "(未设置)"
        p = get_user_env("TMP") or "(未设置)"
        self.env_temp_label.configure(text="TEMP：" + t)
        self.env_tmp_label.configure(text="TMP：" + p)

    def apply_temp_redirect(self):
        newdir = self.temp_entry.get().strip().rstrip("\\")
        if not newdir or not re.match(r"^[A-Za-z]:\\", newdir):
            messagebox.showerror("路径无效", "请输入绝对路径，例如 D:\\Temp")
            return
        if newdir.lower().startswith("c:\\windows"):
            messagebox.showerror("禁止", "不能把用户临时目录指向 C:\\Windows 下。")
            return
        if self.busy:
            messagebox.showinfo("提示", "请等待当前任务完成。")
            return
        try:
            os.makedirs(newdir, exist_ok=True)
        except Exception as e:
            messagebox.showerror("无法创建目录", str(e))
            return
        old_t = get_user_env("TEMP")
        old_p = get_user_env("TMP")
        ensure_data_dir()
        with open(ROLLBACK_FILE, "w", encoding="utf-8") as fh:
            json.dump({"temp": old_t, "tmp": old_p, "new": newdir,
                       "time": datetime.now().isoformat()}, fh, ensure_ascii=False, indent=2)
        ps = ("[Environment]::SetEnvironmentVariable('TEMP',%s,'User');"
              "[Environment]::SetEnvironmentVariable('TMP',%s,'User');"
              "Write-Output 'ENV_OK'" % (ps_quote(newdir), ps_quote(newdir)))
        rc, out = run_cmd(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                           "-Command", ps], timeout=60)
        if "ENV_OK" in out:
            self.env_stat.configure(text="已设置：TEMP/TMP → %s（回滚原值已记录）" % newdir,
                                    text_color="#4ade80")
            self.refresh_env_display()
            self.append_log("用户 TEMP/TMP 已重定向到 %s；新程序立即生效，已运行程序需重启。" % newdir,
                            "success")
            messagebox.showinfo("完成",
                                "已将用户 TEMP/TMP 设置为：%s\n\n"
                                "· 新启动的程序立即生效\n"
                                "· 已运行的程序（豆包/浏览器/开发工具）需重启后生效\n"
                                "· 系统级 C:\\Windows\\TEMP 未改动\n"
                                "· 原值已记录，可随时点【一键回滚】" % newdir)
        else:
            self.env_stat.configure(text="设置失败：" + out.strip()[-200:], text_color="#f87171")
            self.append_log("设置 TEMP/TMP 失败：" + out.strip()[-200:], "error")

    def rollback_temp(self):
        old_t = old_p = ""
        recorded_new = ""
        if os.path.isfile(ROLLBACK_FILE):
            try:
                with open(ROLLBACK_FILE, "r", encoding="utf-8") as fh:
                    d = json.load(fh)
                old_t = d.get("temp", "")
                old_p = d.get("tmp", "")
                recorded_new = d.get("new", "")
            except Exception:
                pass
        # 若没有有效原值（为空，或原值就等于设置后的新值），回退到用户指定的
        # 默认 C 盘路径，确保与需求中给出的回滚命令一致。
        default_old = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Temp")
        if not old_t or old_t.lower() == recorded_new.lower():
            old_t = old_p = default_old
        if not old_p:
            old_p = old_t
        if not messagebox.askyesno("回滚确认",
                                   "将用户 TEMP/TMP 恢复为：\n%s\n\n确认回滚？" % old_t):
            return
        ps = ("[Environment]::SetEnvironmentVariable('TEMP',%s,'User');"
              "[Environment]::SetEnvironmentVariable('TMP',%s,'User');"
              "Write-Output 'ENV_OK'" % (ps_quote(old_t), ps_quote(old_p)))
        rc, out = run_cmd(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                           "-Command", ps], timeout=60)
        if "ENV_OK" in out:
            self.env_stat.configure(text="已回滚：TEMP/TMP → %s" % old_t, text_color="#4ade80")
            self.refresh_env_display()
            self.append_log("用户 TEMP/TMP 已回滚到 %s；已运行的程序需重启生效。" % old_t, "success")
            messagebox.showinfo("完成", "已回滚到：%s\n已运行的程序需重启后生效。" % old_t)
        else:
            self.append_log("回滚失败：" + out.strip()[-200:], "error")
            messagebox.showerror("失败", out.strip()[-300:])

    # ------------------------------------------------------------ Tab3 计划任务
    def build_schedule_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(tab, text="每周自动清理计划任务",
                     font=FONT_H2, text_color=TEXT_PRIMARY)\
            .pack(anchor="w", padx=22, pady=(20, 6))
        note = ("任务每周自动运行一次，删除临时目录中超过指定天数的文件（只删文件、跳过占用）。\n"
                "任务通过本程序 EXE 的静默参数执行，运行时不弹窗；结果写入日志，可在下方查看。\n"
                "创建 / 删除任务需要管理员权限。")
        ctk.CTkLabel(tab, text=note, justify="left", font=FONT_BODY,
                     text_color=TEXT_SECONDARY)\
            .pack(anchor="w", padx=22, pady=(0, 14))

        f = ctk.CTkFrame(tab, corner_radius=16, fg_color=CARD_BG,
                         border_width=1, border_color=CARD_BORDER)
        f.pack(fill="x", padx=22, pady=8)
        lbl = lambda r, t: ctk.CTkLabel(f, text=t, font=FONT_BODY,
                                        text_color=TEXT_SECONDARY).grid(
                                            row=r, column=0, sticky="w", padx=18, pady=9)
        lbl(0, "用户临时目录：")
        self.sched_temp = ctk.CTkEntry(f, width=470, height=40, font=FONT_BODY)
        self.sched_temp.insert(0, "D:\\Temp")
        self.sched_temp.grid(row=0, column=1, sticky="w", padx=8, pady=9)
        lbl(1, "保留天数（天）：")
        self.sched_days = ctk.CTkEntry(f, width=120, height=40, font=FONT_BODY)
        self.sched_days.insert(0, "7")
        self.sched_days.grid(row=1, column=1, sticky="w", padx=8, pady=9)
        self.sched_system = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(f, text="同时清理系统临时目录 C:\\Windows\\Temp 中的旧文件",
                        variable=self.sched_system, font=FONT_BODY)\
            .grid(row=2, column=1, sticky="w", padx=8, pady=9)
        lbl(3, "运行日：")
        self.sched_day = ctk.CTkOptionMenu(f, values=["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"],
                                           font=FONT_BODY, width=140, height=38)
        self.sched_day.set("SUN")
        self.sched_day.grid(row=3, column=1, sticky="w", padx=8, pady=9)
        lbl(4, "运行时间（24h）：")
        self.sched_time = ctk.CTkEntry(f, width=120, height=40, font=FONT_BODY)
        self.sched_time.insert(0, "03:00")
        self.sched_time.grid(row=4, column=1, sticky="w", padx=8, pady=9)

        bf = ctk.CTkFrame(f, fg_color="transparent")
        bf.grid(row=5, column=0, columnspan=2, sticky="ew", padx=18, pady=(10, 16))
        for i, (t, cmd, col) in enumerate([
            ("创建 / 更新任务", self.create_task, ACCENT),
            ("删除任务", self.delete_task, DANGER_DARK),
            ("立即执行一次", self.run_once, "#3B4557"),
            ("刷新状态", self.refresh_task_status, "#3B4557"),
        ]):
            ctk.CTkButton(bf, text=t, font=FONT_BODY, height=40, fg_color=col,
                          command=cmd).pack(side="left", padx=5)

        self.task_stat = ctk.CTkLabel(tab, text="任务状态：查询中...", font=FONT_BODY_BOLD,
                                      text_color=TEXT_SECONDARY)
        self.task_stat.pack(anchor="w", padx=22, pady=8)
        self.task_log = ctk.CTkTextbox(tab, height=190, wrap="none", font=FONT_LOG)
        self.task_log.pack(fill="both", padx=22, pady=(2, 18))

    def refresh_task_status(self):
        rc, out = run_cmd(["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "LIST"], timeout=30)
        if rc == 0 and out.strip():
            self.task_stat.configure(text="任务状态：已创建（%s）" % TASK_NAME, text_color="#4ade80")
        else:
            self.task_stat.configure(text="任务状态：未创建", text_color="#9ca3af")

    def create_task(self):
        if not self.admin:
            messagebox.showwarning("需要管理员", "创建计划任务需要管理员权限，请以管理员身份重启本程序。")
            return
        temp_dir = self.sched_temp.get().strip().rstrip("\\")
        days = self.sched_days.get().strip()
        day = self.sched_day.get()
        tm = self.sched_time.get().strip()
        try:
            int(days)
        except ValueError:
            messagebox.showerror("错误", "保留天数必须是整数。")
            return
        if not re.match(r"^\d{1,2}:\d{2}$", tm):
            messagebox.showerror("错误", "时间格式应为 HH:MM，例如 03:00。")
            return
        if not temp_dir:
            messagebox.showerror("错误", "请填写用户临时目录。")
            return
        exe = sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
        sysflag = "--include-system" if self.sched_system.get() else "--no-system"
        tr = '"%s" --scheduled-clean --temp-dir "%s" --days %s %s' % (exe, temp_dir, days, sysflag)
        cmd = ["schtasks", "/Create", "/TN", TASK_NAME, "/TR", tr,
               "/SC", "WEEKLY", "/D", day, "/ST", tm, "/RL", "HIGHEST", "/F"]
        rc, out = run_cmd(cmd, timeout=60)
        if rc == 0:
            self.task_stat.configure(text="任务状态：已创建（每周 %s %s）" % (day, tm),
                                     text_color="#4ade80")
            self.task_log.configure(state="normal")
            self.task_log.insert("end", "任务创建成功：\n命令行：%s\n" % tr)
            self.task_log.see("end")
            self.task_log.configure(state="disabled")
            self.append_log("每周清理任务已创建：每周 %s %s，临时目录 %s，保留 %s 天。" %
                            (day, tm, temp_dir, days), "success")
            messagebox.showinfo("成功", "每周清理任务已创建：\n每周 %s %s\n目录：%s\n保留：%s 天" %
                                (day, tm, temp_dir, days))
        else:
            messagebox.showerror("失败", out.strip()[-500:])

    def delete_task(self):
        rc, out = run_cmd(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], timeout=60)
        if rc == 0:
            self.refresh_task_status()
            self.append_log("每周清理任务已删除。", "warn")
        else:
            messagebox.showerror("失败", out.strip()[-400:])

    def run_once(self):
        temp_dir = self.sched_temp.get().strip().rstrip("\\")
        days = self.sched_days.get().strip()
        try:
            days = int(days)
        except ValueError:
            days = 7
        text = scheduled_clean(temp_dir, days, self.sched_system.get(), CLEAN_LOG)
        self.task_log.configure(state="normal")
        self.task_log.delete("1.0", "end")
        self.task_log.insert("end", text)
        self.task_log.configure(state="disabled")
        self.append_log("已手动执行一次临时目录清理。", "info")

    # ------------------------------------------------------------ Tab4 系统重置
    def build_reset_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(tab, text="系统重装前置向导（先备份 → 再验证 → 官方重置）",
                     font=FONT_H2, text_color=TEXT_PRIMARY)\
            .pack(anchor="w", padx=22, pady=(20, 6))
        warn = ("安全边界：本工具不会自动重装系统，也不会执行 diskpart / format / 删除系统分区。"
                "它只做完整备份与校验，然后带你进入 Windows 官方『重置此电脑』界面，由你亲自确认。")
        ctk.CTkLabel(tab, text=warn, text_color=WARNING, font=FONT_BODY,
                     wraplength=1100, justify="left")\
            .pack(anchor="w", padx=22, pady=(0, 14))

        f = ctk.CTkFrame(tab, corner_radius=16, fg_color=CARD_BG,
                         border_width=1, border_color=CARD_BORDER)
        f.pack(fill="x", padx=22, pady=8)
        ctk.CTkLabel(f, text="备份目标目录", font=FONT_H3, text_color=TEXT_PRIMARY)\
            .grid(row=0, column=0, columnspan=3, sticky="w", padx=18, pady=(14, 8))
        ctk.CTkLabel(f, text="选择空间充足的非系统盘目录：", font=FONT_BODY,
                     text_color=TEXT_SECONDARY).grid(row=1, column=0, sticky="w", padx=18, pady=8)
        self.backup_entry = ctk.CTkEntry(f, width=520, height=42, font=FONT_BODY,
                                         placeholder_text="例如 D:\\Backup")
        self.backup_entry.grid(row=1, column=1, sticky="w", padx=8, pady=8)
        ctk.CTkButton(f, text="浏览...", width=100, height=42, font=FONT_BODY,
                      command=self.pick_backup_dir).grid(row=1, column=2, sticky="w", padx=8, pady=8)

        ctk.CTkButton(f, text="开始备份并校验", font=FONT_BTN, height=46,
                      fg_color=ACCENT, command=self.start_backup)\
            .grid(row=2, column=0, padx=18, pady=(12, 18), sticky="w")
        self.reset_btn = ctk.CTkButton(f, text="打开官方系统重置", font=FONT_BTN,
                                       height=46, fg_color="#3B4557",
                                       state="disabled", command=self.open_reset)
        self.reset_btn.grid(row=2, column=1, padx=8, pady=(12, 18), sticky="w")

        tips = ctk.CTkLabel(tab,
                            text="备份内容：桌面 / 文档 / 下载 / 图片 / 音乐 / 视频 / OneDrive，"
                                 "以及已安装程序清单、网卡驱动、系统还原点。\n"
                                 "只有校验通过后，右侧重置按钮才会解锁。",
                            font=FONT_BODY, text_color=TEXT_SECONDARY,
                            justify="left")
        tips.pack(anchor="w", padx=22, pady=(6, 10))
        self.backup_stat = ctk.CTkLabel(tab, text="备份状态：未开始", font=FONT_BODY_BOLD,
                                        text_color=TEXT_SECONDARY)
        self.backup_stat.pack(anchor="w", padx=22, pady=(4, 20))

    def pick_backup_dir(self):
        d = filedialog.askdirectory(title="选择备份目标目录")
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
        try:
            os.makedirs(target, exist_ok=True)
        except Exception as e:
            messagebox.showerror("错误", "无法创建备份目录：%s" % e)
            return
        self.busy = True
        self.backup_ok = False
        self.reset_btn.configure(state="disabled")
        self.backup_stat.configure(text="备份状态：进行中...")
        threading.Thread(target=self._backup_worker, args=(target,), daemon=True).start()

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
            for name in existing:
                src = os.path.join(user, name)
                dst = os.path.join(root, name)
                self.q.put(("log", "备份 %s" % name, "info"))
                logf = os.path.join(root, "_robocopy_%s.log" % name)
                rc, out = run_cmd(["robocopy", src, dst, "/E", "/COPY:DAT",
                                   "/R:1", "/W:1", "/NP", "/LOG:%s" % logf], timeout=900)
                if rc >= 8:
                    problems.append("%s 备份失败(rc=%d)" % (name, rc))
                    self.q.put(("log", "%s 备份失败" % name, "error"))
            progf = os.path.join(root, "_system_programs.txt")
            run_cmd("winget list > \"%s\" 2>&1" % progf, shell=True, timeout=180)
            drvdir = os.path.join(root, "_drivers")
            os.makedirs(drvdir, exist_ok=True)
            rc, out = run_cmd(["DISM.exe", "/Online", "/Export-Driver",
                               "/Destination:%s" % drvdir], timeout=900)
            if rc != 0:
                problems.append("驱动导出可能不完整")
            ps = ("try { Checkpoint-Computer -Description 'WJC pre-reset' "
                  "-RestorePointType 'MODIFY_SETTINGS' -ErrorAction Stop; "
                  "Write-Output 'RP_OK' } catch { Write-Output ('RP_FAIL=' + $_.Exception.Message) }")
            rc, out = run_cmd(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                               "-Command", ps], timeout=300)
            if "RP_OK" not in out:
                problems.append("系统还原点未创建")
            files = 0
            size = 0
            for dp, _, fs in os.walk(root):
                for fn in fs:
                    try:
                        size += os.path.getsize(os.path.join(dp, fn))
                        files += 1
                    except OSError:
                        pass
            with open(os.path.join(root, "_MANIFEST.txt"), "w", encoding="utf-8") as fh:
                fh.write("Backup: %s\nFiles: %d\nSize: %d\nProblems: %s\n" %
                         (datetime.now().isoformat(), files, size, "; ".join(problems) or "none"))
            ok = files > 0 and not any("失败" in p for p in problems)
            self.q.put(("backup_done", {"root": root, "files": files,
                                        "size": size, "problems": problems, "ok": ok}, None))
        except Exception as e:
            self.q.put(("backup_done", {"root": root, "files": 0, "size": 0,
                                        "problems": [str(e)], "ok": False}, None))

    def on_backup_done(self, info, _):
        self.busy = False
        self.last_backup_root = info["root"]
        self.backup_ok = info["ok"]
        if info["ok"]:
            self.backup_stat.configure(
                text="备份状态：校验通过 · %d 文件 · %s · %s" %
                     (info["files"], base.fmt_size(info["size"]), info["root"]),
                text_color="#4ade80")
            self.reset_btn.configure(state="normal", fg_color="#dc2626", hover_color="#b91c1c")
            self.append_log("备份校验通过，已解锁官方重置入口。", "success")
        else:
            self.backup_stat.configure(
                text="备份状态：存在问题，未解锁 · %s" % "; ".join(info["problems"]),
                text_color="#f87171")
            self.append_log("备份未通过校验，重置入口保持锁定。", "error")

    def open_reset(self):
        if not getattr(self, "backup_ok", False):
            messagebox.showerror("未解锁", "请先完成备份并通过校验。")
            return
        guide = ("下一步由 Windows 官方界面完成：\n\n"
                 "1. 刚打开的『恢复』页面点击『重置此电脑』；\n"
                 "2. 选择『保留我的文件』或『删除所有内容』；\n"
                 "3. 选择『本地重新安装』或『云下载』；\n"
                 "4. 确认前再次核对备份目录：\n   %s\n\n"
                 "本工具不会替你点击重置确认按钮。" % self.last_backup_root)
        try:
            os.startfile("ms-settings:recovery")
        except Exception:
            subprocess.Popen(["cmd", "/c", "start", "ms-settings:recovery"])
        messagebox.showinfo("系统重置指引", guide)

    # ------------------------------------------------------------ 垃圾清理逻辑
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
                elif kind == "result":
                    self.render_items(a)
                    self.busy = False
                    self.append_log("扫描完成，共 %d 项。" % len(a), "success")
                elif kind == "confirm_clean":
                    self.ask_clean(a, b)
                elif kind == "clean_done":
                    self.on_clean_done(a)
                elif kind == "backup_done":
                    self.on_backup_done(a, b)
        except queue.Empty:
            pass
        self.after(120, self.pump)

    def on_tree_click(self, event):
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        if self.tree.identify_column(event.x) != "#1":
            return
        iid = self.tree.identify_row(event.y)
        if not iid or iid not in self.iid_map or not self.iid_map[iid]["enabled"]:
            return
        self.check[iid] = not self.check.get(iid, False)
        vals = list(self.tree.item(iid, "values"))
        vals[0] = "☑" if self.check[iid] else "☐"
        self.tree.item(iid, values=vals)
        self.update_summary()

    def select_all(self, val):
        for iid, it in self.iid_map.items():
            if not it["enabled"]:
                continue
            self.check[iid] = val
            vals = list(self.tree.item(iid, "values"))
            vals[0] = "☑" if val else "☐"
            self.tree.item(iid, values=vals)
        self.update_summary()

    def render_items(self, items):
        self.items = items
        self.tree.delete(*self.tree.get_children())
        self.iid_map.clear()
        self.check.clear()
        for it in items:
            iid = it["id"]
            self.iid_map[iid] = it
            self.check[iid] = False
            tags = ("danger",) if it["danger"] else (() if it["enabled"] else ("disabled",))
            self.tree.insert("", "end", iid=iid, tags=tags, values=(
                "☐", it["category"], it["name"], it["path"] or "",
                base.fmt_size(it["size"]) if it["path"] else "—", it["note"]))
        self.update_summary()

    def update_summary(self):
        sel = [it for iid, it in self.iid_map.items() if self.check.get(iid)]
        sel_size = sum(it["size"] for it in sel if it["path"])
        self.clean_stat.configure(
            text="发现 %d 项 · 勾选 %d 项 · 选中约 %s · 累计释放 %s"
                 % (len(self.iid_map), len(sel), base.fmt_size(sel_size),
                    base.fmt_size(self.freed_total)))

    def _scan(self, full=False):
        if self.busy:
            messagebox.showinfo("提示", "请等待当前任务完成。")
            return
        self.busy = True
        keys = [k for k in base.SCAN_KEYS if self.scope_vars[k].get()]
        self.append_log("开始全盘扫描..." if full else "开始按范围扫描...", "info")
        threading.Thread(target=self._scan_worker, args=(full, keys), daemon=True).start()

    def do_scan(self):
        self._scan(False)

    def do_full_scan(self):
        self._scan(True)

    def _scan_worker(self, full, keys):
        try:
            sc = base.Scanner()
            results = []
            if full:
                self.q.put(("log", "全盘扫描中，可能需要几分钟...", "info"))
                results += sc.scan_full_disk()
            else:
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
                for k in keys:
                    try:
                        results += fns[k]()
                    except Exception as e:
                        self.q.put(("log", "扫描 %s 出错: %s" % (k, e), "error"))
            results += sc.scan_danger_ops()
            self.q.put(("result", results, None))
        except Exception as e:
            self.busy = False
            self.q.put(("log", "扫描异常: %s" % e, "error"))

    def one_click_clean(self):
        if self.busy:
            messagebox.showinfo("提示", "请等待当前任务完成。")
            return
        self.busy = True
        self.append_log("一键清理：扫描全部安全类别（不含高危项）...", "info")
        threading.Thread(target=self._oneclick_worker, daemon=True).start()

    def _oneclick_worker(self):
        try:
            sc = base.Scanner()
            fns = [sc.scan_temp_residue, sc.scan_updaters, sc.scan_winget,
                   sc.scan_pkgcache, sc.scan_wintemp, sc.scan_logs_wer,
                   sc.scan_thumb_shader, sc.scan_edge_cache]
            items = []
            for fn in fns:
                try:
                    items += fn()
                except Exception as e:
                    self.q.put(("log", "扫描出错: %s" % e, "error"))
            items = [it for it in items if it["enabled"]]
            total = sum(it["size"] for it in items if it["path"])
            self.q.put(("confirm_clean", items, total))
        except Exception as e:
            self.busy = False
            self.q.put(("log", "一键扫描异常: %s" % e, "error"))

    def ask_clean(self, items, total):
        txt = ("即将清理 %d 项，预计释放 %s。\n\n"
               "确认执行？（占用中/无权限的对象会自动跳过并记录；高危项不在此列）"
               % (len(items), base.fmt_size(total)))
        if not messagebox.askyesno("清理确认", txt):
            self.busy = False
            self.append_log("已取消清理。", "warn")
            return
        self.append_log("用户确认，开始清理 %d 项..." % len(items), "info")
        cleaner = base.Cleaner(
            log=lambda m, l: self.q.put(("log", m, l)),
            progress=lambda d, t: None,
            preview=self.preview_var.get())
        threading.Thread(target=self._clean_worker, args=(cleaner, items), daemon=True).start()

    def do_clean(self):
        if self.busy:
            messagebox.showinfo("提示", "请等待当前任务完成。")
            return
        selected = [it for iid, it in self.iid_map.items() if self.check.get(iid)]
        if not selected:
            messagebox.showinfo("提示", "请先勾选要处理的项目。")
            return
        per_item = self.peritem_var.get()
        final = []
        for it in selected:
            if it["danger"]:
                if not self.ask_danger(it):
                    continue
            elif per_item:
                q = "确认处理：\n%s\n%s\n大小：%s" % (it["name"], it["path"] or "(命令)",
                                                  base.fmt_size(it["size"]))
                if not messagebox.askyesno("逐项确认", q):
                    continue
            final.append(it)
        if not final:
            self.append_log("未确认任何项目，已取消。", "warn")
            return
        self.busy = True
        if self.preview_var.get():
            self.append_log("【预览模式】只记录、不删除。", "preview")
        cleaner = base.Cleaner(
            log=lambda m, l: self.q.put(("log", m, l)),
            progress=lambda d, t: None,
            preview=self.preview_var.get())
        threading.Thread(target=self._clean_worker, args=(cleaner, final), daemon=True).start()

    def _clean_worker(self, cleaner, items):
        cleaner.run(items)
        self.q.put(("clean_done", cleaner))

    def on_clean_done(self, cleaner):
        self.busy = False
        self.freed_total += cleaner.freed
        if cleaner.preview:
            self.append_log("【预览完成】预计释放 %s，共 %d 项，未做更改。" %
                            (base.fmt_size(cleaner.freed), cleaner.done_count), "success")
        else:
            for iid, it in list(self.iid_map.items()):
                if it["id"] in cleaner.success_ids:
                    self.tree.delete(iid)
                    self.iid_map.pop(iid, None)
                    self.check.pop(iid, None)
            self.append_log("清理完成：释放 %s，成功 %d 项，跳过/失败 %d 项。" %
                            (base.fmt_size(cleaner.freed),
                             cleaner.done_count - cleaner.failed, cleaner.failed), "success")
        self.update_summary()

    def ask_danger(self, it):
        result = {"ok": False}
        dlg = ctk.CTkToplevel(self)
        dlg.title("高危操作 · 二次确认")
        dlg.geometry("620x380")
        dlg.transient(self)
        dlg.grab_set()
        ctk.CTkLabel(dlg, text="⚠  高危操作确认", font=FONT_H2,
                     text_color=DANGER).pack(anchor="w", padx=26, pady=(22, 10))
        ctk.CTkLabel(dlg, text="项目：" + it["name"],
                     font=FONT_BODY_BOLD, text_color=TEXT_PRIMARY)\
            .pack(anchor="w", padx=26, pady=6)
        ctk.CTkLabel(dlg, text="影响：" + it["note"], wraplength=560, justify="left",
                     font=FONT_BODY, text_color=TEXT_SECONDARY)\
            .pack(anchor="w", padx=26, pady=6)
        ctk.CTkLabel(dlg, text="命令：" + DANGER_CMD.get(it["op"], ""), wraplength=560,
                     justify="left", font=FONT_SMALL, text_color=TEXT_MUTED)\
            .pack(anchor="w", padx=26, pady=6)
        var = ctk.BooleanVar(value=False)
        btn = ctk.CTkButton(dlg, text="确认执行", state="disabled", fg_color=DANGER_DARK,
                            font=FONT_BTN, height=42,
                            command=lambda: (result.update(ok=True), dlg.destroy()))
        ctk.CTkCheckBox(dlg, text="我已了解上述影响，并确认执行此操作", variable=var,
                        font=FONT_BODY,
                        command=lambda: btn.configure(state="normal" if var.get() else "disabled"))\
            .pack(anchor="w", padx=26, pady=(18, 10))
        btn.pack(side="left", padx=(26, 8), pady=20)
        ctk.CTkButton(dlg, text="取消", font=FONT_BODY, height=42,
                      command=dlg.destroy).pack(side="left", padx=8, pady=20)
        self.wait_window(dlg)
        return result["ok"]

    def run_danger(self, op):
        if self.busy:
            messagebox.showinfo("提示", "请等待当前任务完成。")
            return
        sc = base.Scanner()
        it = None
        for x in sc.scan_danger_ops():
            if x["op"] == op:
                it = x
                break
        if not it:
            return
        if not self.ask_danger(it):
            return
        if op in ("hibernate", "restorepoint", "dism", "recyclebin") and not self.admin:
            messagebox.showwarning("权限提示", "当前非管理员，该操作可能失败。")
        self.busy = True
        cleaner = base.Cleaner(
            log=lambda m, l: self.q.put(("log", m, l)),
            progress=lambda d, t: None, preview=False)
        threading.Thread(target=self._clean_worker, args=(cleaner, [it]), daemon=True).start()


def main():
    if "--scheduled-clean" in sys.argv:
        temp_dir, days, include_system = parse_scheduled_args(sys.argv)
        scheduled_clean(temp_dir, days, include_system, CLEAN_LOG)
        return
    if not HAS_CTK:
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror("缺少依赖",
                             "需要 customtkinter：\n    pip install customtkinter\n然后重新运行。")
        return
    app = ProApp()
    app.mainloop()


if __name__ == "__main__":
    main()
