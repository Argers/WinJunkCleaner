# -*- coding: utf-8 -*-
"""
WinJunkCleaner - Windows 安全垃圾清理工具（GUI / 可打包 EXE）

功能：
  1. 按范围安全扫描：TEMP 构建/解包残留、*-updater、WinGet 缓存、uv/pip/npm 缓存、
     Windows\\Temp、系统日志/WER/转储、缩略图/着色器缓存、Edge 缓存。
  2. 全盘垃圾扫描（按签名 + 深度限制 + 硬性黑名单，绝不进入受保护目录）。
  3. 所有结果以带复选框的列表呈现，用户逐项勾选，支持全选/全不选。
  4. 预览模式（只记录不删除）、逐项确认、执行日志、释放空间汇总。
  5. 占用中/无权限对象自动跳过并记录。
  6. 四类高危操作必须单独二次确认：清空回收站、powercfg /h off、
     删除最旧还原点(保留最新)、DISM 清理 WinSxS。

硬性禁止（ SafetyGuard 会拒绝一切指向这些位置的删除）：
  C:\\Windows\\Installer、ProgramData\\Package Cache、AppData 中的软件数据(如豆包)、
  桌面/文档/下载/图片/音乐/视频/OneDrive、任何盘符根目录。
  WinSxS 只能通过 DISM 命令处理，绝不手工删除。

依赖与运行：
  pip install customtkinter
  python windows_junk_cleaner.py

打包 EXE：
  pyinstaller -F -w -n WinJunkCleaner windows_junk_cleaner.py

建议以管理员身份运行（休眠/还原点/DISM/其他用户回收站需要管理员）。
"""

import os
import sys
import re
import glob
import shutil
import ctypes
import queue
import threading
import subprocess
from datetime import datetime

import tkinter as tk
from tkinter import ttk, messagebox

try:
    import customtkinter as ctk
    HAS_CTK = True
except Exception:
    HAS_CTK = False

    class _NoCtk:
        # 仅用于在缺少依赖时让类定义可解析；main() 会给出明确安装提示。
        CTk = object

    ctk = _NoCtk()

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def python_exe():
    """返回可安全用于 `-m pip ...` 的 Python 解释器路径。

    源码运行时 sys.executable 就是 python.exe，直接返回。
    PyInstaller 打包后 sys.executable 指向本 EXE 自身；若继续用它执行
    `-m pip`，等于再次拉起本程序窗口（用户会看到"又弹出一遍 exe"）。
    因此打包环境下改为从系统 PATH 查找真正的 python.exe / py 启动器；
    找不到则返回 None，调用方应禁用对应功能，绝不把 EXE 自身当 Python 用。
    """
    if not getattr(sys, "frozen", False):
        return sys.executable
    self_path = os.path.normcase(os.path.abspath(sys.executable))
    for name in ("python.exe", "python", "py.exe", "py"):
        p = shutil.which(name)
        if not p:
            continue
        try:
            if os.path.normcase(os.path.abspath(p)) == self_path:
                continue
        except Exception:
            pass
        return p
    return None


CATEGORY_NAMES = {
    "temp_residue": "TEMP 构建/解包残留",
    "updaters": "更新包残留(*-updater)",
    "winget": "WinGet 下载缓存",
    "pkgcache": "uv/pip/npm 包缓存",
    "wintemp": "Windows\\Temp",
    "logs_wer": "日志 / WER / 转储",
    "thumb_shader": "缩略图 / 着色器缓存",
    "edge_cache": "Edge 缓存",
    "full_disk": "全盘扫描发现",
    "danger": "高危项目(需二次确认)",
}

SCAN_KEYS = [
    "temp_residue", "updaters", "winget", "pkgcache",
    "wintemp", "logs_wer", "thumb_shader", "edge_cache",
]

DANGER_CMD = {
    "recyclebin": "PowerShell: Clear-RecycleBin -Force",
    "hibernate": "powercfg /h off",
    "restorepoint": "PowerShell: Remove-ComputerRestorePoint（删最旧、留最新）",
    "dism": "DISM /Online /Cleanup-Image /StartComponentCleanup",
}


# ---------------------------------------------------------------- 通用工具

def fmt_size(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%d B" % int(n) if unit == "B" else "%.2f %s" % (n, unit)
        n /= 1024.0


def get_size(path):
    """统计文件或目录大小；遇到占用/权限问题静默跳过。"""
    total = 0
    try:
        if os.path.isfile(path):
            return os.path.getsize(path)
        for root, dirs, files in os.walk(path, topdown=True, onerror=lambda e: None):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
            for f in files:
                fp = os.path.join(root, f)
                try:
                    total += os.path.getsize(fp)
                except OSError:
                    pass
    except Exception:
        pass
    return total


def fixed_drives():
    drives = []
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        d = letter + ":\\"
        if os.path.isdir(d):
            drives.append(d)
    return drives


# ---------------------------------------------------------------- 安全护栏

class SafetyGuard:
    """一切删除操作的最硬性防线：命中受保护区域一律拒绝。"""

    def __init__(self):
        self.protected = []

        def add(p):
            if p and os.path.isabs(p):
                self.protected.append(os.path.normcase(os.path.normpath(p)))

        windir = os.environ.get("WINDIR", r"C:\Windows")
        progdata = os.environ.get("ProgramData", r"C:\ProgramData")
        user = os.environ.get("USERPROFILE", "")

        add(os.path.join(windir, "Installer"))
        add(os.path.join(windir, "WinSxS"))
        add(os.path.join(progdata, "Package Cache"))
        for name in ("Desktop", "Documents", "Downloads", "Pictures",
                     "Music", "Videos", "OneDrive", "Contacts", "Favorites"):
            add(os.path.join(user, name))

        # AppData 中明确禁止的软件数据目录名（豆包等）
        self.software_names = {"doubao", "bytedance", "字节", "豆包"}

    def is_protected(self, path):
        try:
            norm = os.path.normcase(os.path.normpath(os.path.abspath(path)))
        except Exception:
            return True
        _, tail = os.path.splitdrive(norm)
        if tail in ("", os.sep):          # 盘符根目录
            return True
        for root in self.protected:
            if norm == root or norm.startswith(root + os.sep):
                return True
        low = norm.lower()
        if "appdata" in low:
            for part in [p for p in norm.split(os.sep) if p]:
                pl = part.lower()
                if pl in self.software_names or pl.startswith("doubao"):
                    return True
        return False

    def allow(self, path):
        if not path:
            return False
        if self.is_protected(path):
            return False
        return True


# ---------------------------------------------------------------- 扫描器

class Scanner:
    def __init__(self):
        self.guard = SafetyGuard()
        self.TEMP = os.environ.get("TEMP") or os.environ.get("TMP") or ""
        self.LOCAL = os.environ.get("LOCALAPPDATA") or ""
        self.APPDATA = os.environ.get("APPDATA") or ""
        self.WINDIR = os.environ.get("WINDIR") or r"C:\Windows"
        self.PROGDATA = os.environ.get("ProgramData") or r"C:\ProgramData"
        self.USER = os.environ.get("USERPROFILE") or ""
        self._counter = 0

    def _new(self, key, name, path, kind, op=None, danger=False, note=""):
        self._counter += 1
        final_path = None
        if path:
            final_path = os.path.abspath(path)
            if not self.guard.allow(final_path):
                final_path = None
        return {
            "id": "it%d" % self._counter,
            "key": key,
            "category": CATEGORY_NAMES.get(key, key),
            "name": name,
            "path": final_path,
            "kind": kind,
            "size": get_size(final_path) if final_path else 0,
            "op": op,
            "danger": danger,
            "note": note,
            "enabled": True,
        }

    # ---- 1. TEMP 中的构建/解包残留 ----
    def scan_temp_residue(self):
        items = []
        t = self.TEMP
        if not t or not os.path.isdir(t):
            return items
        exact = ["lib_merge", "workbuddy-update-x64", "poc_build", "fsc_tmp"]
        for name in exact:
            p = os.path.join(t, name)
            if os.path.exists(p):
                items.append(self._new("temp_residue", name, p,
                                       "dir" if os.path.isdir(p) else "file",
                                       note="TEMP 构建/解包残留"))
        for pattern, label in (("rea-ghidra-*", "Ghidra 解压残留"),
                               ("jadx-temp-*", "jadx 临时目录")):
            for p in glob.glob(os.path.join(t, pattern)):
                items.append(self._new("temp_residue", os.path.basename(p), p,
                                       "dir" if os.path.isdir(p) else "file",
                                       note=label))
        for p in glob.glob(os.path.join(t, "*.apk")):
            items.append(self._new("temp_residue", os.path.basename(p), p,
                                   "file", note="TEMP 中的 APK 安装包"))
        return items

    # ---- 2. *-updater 更新包残留 ----
    def scan_updaters(self):
        items = []
        t = self.TEMP
        if not t or not os.path.isdir(t):
            return items
        for p in glob.glob(os.path.join(t, "*-updater")):
            items.append(self._new("updaters", os.path.basename(p), p,
                                   "dir" if os.path.isdir(p) else "file",
                                   note="更新包残留"))
        return items

    # ---- 3. WinGet 下载缓存 ----
    def scan_winget(self):
        items = []
        p = os.path.join(self.LOCAL, "Microsoft", "WinGet", "Packages")
        if os.path.isdir(p):
            items.append(self._new("winget", "WinGet 下载缓存", p, "dir",
                                   note="仅删除缓存的安装包，不影响已安装程序"))
        return items

    # ---- 4. uv / pip / npm 缓存（只用官方命令清理） ----
    def _probe_dir(self, cmd, shell=False):
        try:
            out = subprocess.check_output(cmd, shell=shell, stderr=subprocess.STDOUT,
                                          text=True, timeout=25,
                                          creationflags=CREATE_NO_WINDOW if not shell else 0)
            for line in reversed([l.strip() for l in out.splitlines() if l.strip()]):
                if os.path.isdir(line):
                    return line
        except Exception:
            pass
        return None

    def scan_pkgcache(self):
        items = []

        uv = shutil.which("uv")
        d = self._probe_dir([uv, "cache", "dir"]) if uv else None
        it = self._new("pkgcache", "uv 缓存", d, "op", op="uv",
                       note="通过 uv cache clean 清理，不影响已安装依赖")
        if not uv:
            it["enabled"] = False
            it["note"] += "（未检测到 uv 命令，已禁用）"
        items.append(it)

        py = python_exe()
        if py:
            d = self._probe_dir([py, "-m", "pip", "cache", "dir"])
            it = self._new("pkgcache", "pip 缓存", d, "op", op="pip",
                           note="通过 pip cache purge 清理")
        else:
            it = self._new("pkgcache", "pip 缓存", None, "op", op="pip",
                           note="打包环境未找到系统 python，已禁用（不影响已安装环境）")
            it["enabled"] = False
        items.append(it)

        npm = shutil.which("npm")
        d = self._probe_dir('"%s" config get cache' % npm, shell=True) if npm else None
        it = self._new("pkgcache", "npm 缓存", d, "op", op="npm",
                       note="通过 npm cache clean --force 清理")
        if not npm:
            it["enabled"] = False
            it["note"] += "（未检测到 npm 命令，已禁用）"
        items.append(it)
        return items

    # ---- 5. Windows\\Temp（占用中文件清理时自动跳过） ----
    def scan_wintemp(self):
        items = []
        p = os.path.join(self.WINDIR, "Temp")
        if not os.path.isdir(p):
            return items
        try:
            entries = os.listdir(p)
        except OSError:
            return items
        for e in entries[:300]:
            fp = os.path.join(p, e)
            if os.path.isfile(fp) or os.path.isdir(fp):
                items.append(self._new("wintemp", e, fp,
                                       "dir" if os.path.isdir(fp) else "file",
                                       note="占用中的文件会自动跳过"))
        return items

    # ---- 6. 系统日志 / WER / 崩溃转储 ----
    def scan_logs_wer(self):
        items = []
        wer = os.path.join(self.LOCAL, "Microsoft", "Windows", "WER")
        for sub in ("ReportQueue", "ReportArchive"):
            base = os.path.join(wer, sub)
            if os.path.isdir(base):
                try:
                    names = os.listdir(base)[:200]
                except OSError:
                    names = []
                for e in names:
                    fp = os.path.join(base, e)
                    if os.path.isfile(fp) or os.path.isdir(fp):
                        items.append(self._new("logs_wer", "WER/%s: %s" % (sub, e), fp,
                                               "dir" if os.path.isdir(fp) else "file"))
        cbs = os.path.join(self.WINDIR, "Logs", "CBS")
        if os.path.isdir(cbs):
            for pat in ("*.log", "*.cab"):
                for fp in glob.glob(os.path.join(cbs, pat))[:100]:
                    items.append(self._new("logs_wer", os.path.basename(fp), fp, "file",
                                           note="占用中的日志会跳过"))
        md = os.path.join(self.WINDIR, "Minidump")
        if os.path.isdir(md):
            for fp in glob.glob(os.path.join(md, "*.dmp")):
                items.append(self._new("logs_wer", "崩溃转储: " + os.path.basename(fp),
                                       fp, "file"))
        mem = os.path.join(self.WINDIR, "MEMORY.DMP")
        if os.path.isfile(mem):
            items.append(self._new("logs_wer", "内存转储 MEMORY.DMP", mem, "file"))
        return items

    # ---- 7. 缩略图 / 着色器缓存 ----
    def scan_thumb_shader(self):
        items = []
        ex = os.path.join(self.LOCAL, "Microsoft", "Windows", "Explorer")
        for fp in glob.glob(os.path.join(ex, "thumbcache_*.db")):
            items.append(self._new("thumb_shader", os.path.basename(fp), fp, "file",
                                   note="缩略图缓存"))
        shader_dirs = [
            os.path.join(self.LOCAL, "D3DSCache"),
            os.path.join(self.LOCAL, "Microsoft", "D3DSCache"),
            os.path.join(self.LOCAL, "NVIDIA", "DXCache"),
            os.path.join(self.LOCAL, "NVIDIA", "GLCache"),
            os.path.join(self.LOCAL, "AMD", "DxCache"),
            os.path.join(self.LOCAL, "AMD", "GLCache"),
        ]
        for d in shader_dirs:
            if os.path.isdir(d):
                items.append(self._new("thumb_shader", "着色器缓存: " + os.path.basename(d),
                                       d, "dir"))
        return items

    # ---- 8. Edge 缓存（严格白名单：只取 Cache 类目录） ----
    def scan_edge_cache(self):
        items = []
        base = os.path.join(self.LOCAL, "Microsoft", "Edge", "User Data")
        if not os.path.isdir(base):
            return items
        allowed = {"Cache", "Code Cache", "GPUCache", "ShaderCache"}
        try:
            profiles = os.listdir(base)
        except OSError:
            return items
        for prof in profiles:
            pp = os.path.join(base, prof)
            if not os.path.isdir(pp):
                continue
            for name in allowed:
                d = os.path.join(pp, name)
                if os.path.isdir(d):
                    items.append(self._new("edge_cache", "%s/%s" % (prof, name), d, "dir",
                                           note="仅缓存；不触碰书签/密码/历史"))
        return items

    # ---- 9. 全盘垃圾扫描（按签名，受保护目录完全跳过） ----
    def _walk_allow(self, p):
        if self.guard.is_protected(p):
            return False
        low = p.lower()
        if os.path.islink(p):
            return False
        if "$recycle.bin" in low or "system volume information" in low:
            return False
        wd = (self.WINDIR + os.sep).lower()
        wt = os.path.join(self.WINDIR, "Temp").lower()
        if low.startswith(wd) and not low.startswith(wt):
            return False
        return True

    def scan_full_disk(self, max_items=400):
        items = []
        dir_names = {"temp", "tmp", "__pycache__", ".cache", "dxcache",
                     "d3dscache", "glcache"}
        file_ext = {".tmp", ".dmp", ".old", ".etl"}
        file_names = {"thumbs.db", ".ds_store"}
        for drive in fixed_drives():
            count = 0
            for root, dirs, files in os.walk(drive, topdown=True,
                                             onerror=lambda e: None):
                dirs[:] = [d for d in dirs if self._walk_allow(os.path.join(root, d))]
                depth = root[len(drive):].count(os.sep)
                if depth > 6:
                    dirs[:] = []
                for d in list(dirs):
                    if count >= max_items:
                        break
                    fp = os.path.join(root, d)
                    if d.lower() in dir_names:
                        items.append(self._new("full_disk", fp, fp, "dir",
                                               note="全盘扫描: 疑似缓存/临时目录"))
                        dirs.remove(d)
                        count += 1
                for f in files:
                    if count >= max_items:
                        break
                    fl = f.lower()
                    if fl in file_names or os.path.splitext(fl)[1] in file_ext:
                        fp = os.path.join(root, f)
                        items.append(self._new("full_disk", f, fp, "file",
                                               note="全盘扫描: 疑似临时/转储文件"))
                        count += 1
                if count >= max_items:
                    break
        seen = set()
        out = []
        for it in items:
            key = it["path"].lower() if it["path"] else it["id"]
            if key in seen:
                continue
            seen.add(key)
            out.append(it)
        return out

    # ---- 10. 高危操作项 ----
    def scan_danger_ops(self):
        specs = [
            ("recyclebin", "清空回收站",
             "永久清空所有本地磁盘回收站，不可恢复"),
            ("hibernate", "关闭休眠文件 hiberfil.sys",
             "执行 powercfg /h off，会同时关闭快速启动"),
            ("restorepoint", "删除最旧的系统还原点",
             "保留最新一个，仅删除最旧的一个（需管理员/系统保护开启）"),
            ("dism", "DISM 清理 WinSxS 组件存储",
             "执行 StartComponentCleanup，是唯一允许的 WinSxS 清理方式"),
        ]
        items = []
        for key, name, note in specs:
            it = self._new("danger", name, None, "op", op=key, danger=True, note=note)
            items.append(it)
        return items


# ---------------------------------------------------------------- 清理器

class Cleaner:
    def __init__(self, log, progress, preview=False, per_item=False):
        self.log = log
        self.progress = progress
        self.preview = preview
        self.per_item = per_item
        self.guard = SafetyGuard()
        self.freed = 0
        self.failed = 0
        self.done_count = 0
        self.success_ids = []
        self._stop = False

    def run(self, items):
        total = len(items)
        for it in items:
            if self._stop:
                self.log("用户请求停止，已终止后续清理。", "warn")
                break
            try:
                if it.get("op"):
                    self._run_op(it)
                else:
                    self._delete_path(it)
            except Exception as e:
                self.failed += 1
                self.log("异常跳过: %s -> %s" % (it["name"], e), "error")
            self.done_count += 1
            self.progress(self.done_count, total)

    def _mark(self, it):
        if it.get("id"):
            self.success_ids.append(it["id"])

    def _delete_path(self, it):
        p = it.get("path")
        if not p or not os.path.exists(p):
            self.log("跳过（对象已不存在）: %s" % it["name"], "warn")
            return
        if not self.guard.allow(p):
            self.log("拒绝删除（命中受保护路径）: %s" % p, "error")
            return
        size = it.get("size") or get_size(p)
        if self.preview:
            self.log("[预览] 将删除: %s (%s) -> %s" % (it["name"], fmt_size(size), p),
                     "preview")
            return
        try:
            if os.path.isfile(p) or os.path.islink(p):
                os.remove(p)
            elif os.path.isdir(p):
                shutil.rmtree(p)
            else:
                self.log("跳过（类型未知）: %s" % p, "warn")
                return
            self.freed += size
            self._mark(it)
            self.log("已删除: %s  释放 %s  [%s]" % (it["name"], fmt_size(size), p),
                     "success")
        except PermissionError as e:
            self.failed += 1
            self.log("跳过（占用/权限不足）: %s -> %s" % (p, e), "warn")
        except OSError as e:
            self.failed += 1
            self.log("跳过（占用/错误）: %s -> %s" % (p, e), "warn")

    def _exec(self, cmd, shell=False, timeout=180):
        p = subprocess.Popen(cmd, shell=shell, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True,
                             creationflags=0 if shell else CREATE_NO_WINDOW)
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
            return -999, (out or "") + "\n[命令超时，已终止]"
        return p.returncode, out or ""

    def _run_op(self, it):
        op = it["op"]
        if op in ("uv", "pip", "npm"):
            self._clean_pkg(it, op)
        elif op == "recyclebin":
            self._do_recyclebin(it)
        elif op == "hibernate":
            self._do_hibernate(it)
        elif op == "restorepoint":
            self._do_restorepoint(it)
        elif op == "dism":
            self._do_dism(it)

    def _clean_pkg(self, it, op):
        size = it.get("size") or 0
        if self.preview:
            self.log("[预览] 将执行 %s 官方缓存清理命令（预计 %s）" %
                     (op, fmt_size(size)), "preview")
            return
        try:
            if op == "uv":
                cmd, shell = [shutil.which("uv"), "cache", "clean"], False
            elif op == "pip":
                py = python_exe()
                if not py:
                    self.failed += 1
                    self.log("pip 缓存清理跳过：打包环境未找到系统 python。", "warn")
                    return
                cmd, shell = [py, "-m", "pip", "cache", "purge"], False
            else:
                cmd, shell = '"%s" cache clean --force' % shutil.which("npm"), True
            rc, out = self._exec(cmd, shell=shell, timeout=300)
            if rc == 0:
                self.freed += size
                self._mark(it)
                self.log("已通过官方命令清理 %s 缓存，释放约 %s" %
                         (op, fmt_size(size)), "success")
            else:
                self.failed += 1
                self.log("%s 缓存清理失败(rc=%s): %s" % (op, rc, out[-300:]), "error")
        except Exception as e:
            self.failed += 1
            self.log("%s 缓存清理异常: %s" % (op, e), "error")

    def _do_recyclebin(self, it):
        if self.preview:
            self.log("[预览] 将清空回收站", "preview")
            return
        before = 0
        for d in fixed_drives():
            before += get_size(os.path.join(d, "$RECYCLE.BIN"))
        rc, out = self._exec(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                              "-Command", "Clear-RecycleBin -Force -ErrorAction SilentlyContinue"],
                             timeout=180)
        if rc == 0:
            self.freed += before
            self._mark(it)
            self.log("回收站已清空，释放约 %s" % fmt_size(before), "success")
        else:
            self.failed += 1
            self.log("清空回收站失败: %s" % out[-300:], "error")

    def _do_hibernate(self, it):
        if self.preview:
            self.log("[预览] 将执行 powercfg /h off", "preview")
            return
        size = 0
        sysdrv = os.environ.get("SystemDrive", "C:")
        hiber = os.path.join(sysdrv + os.sep, "hiberfil.sys")
        try:
            size = os.path.getsize(hiber)
        except OSError:
            pass
        rc, out = self._exec(["powercfg", "/h", "off"], timeout=180)
        if rc == 0:
            self.freed += size
            self._mark(it)
            self.log("已关闭休眠，hiberfil.sys 释放约 %s（同时关闭快速启动）" %
                     fmt_size(size), "success")
        else:
            self.failed += 1
            self.log("关闭休眠失败（请检查管理员权限）: %s" % out[-300:], "error")

    def _do_restorepoint(self, it):
        if self.preview:
            self.log("[预览] 将删除最旧的系统还原点（保留最新一个）", "preview")
            return
        ps = (
            "$ErrorActionPreference='SilentlyContinue';"
            "try {"
            " $p = Get-ComputerRestorePoint | Sort-Object SequenceNumber;"
            " if ($p.Count -gt 1) { $o=$p[0];"
            "   Remove-ComputerRestorePoint -RestorePoint $o.SequenceNumber -ErrorAction Stop;"
            "   Write-Output ('REMOVED=' + $o.SequenceNumber) }"
            " elseif ($p.Count -eq 1) { Write-Output 'KEEP_ONLY_ONE' }"
            " else { Write-Output 'NO_POINTS' }"
            "} catch { Write-Output ('ERROR=' + $_.Exception.Message) }"
        )
        rc, out = self._exec(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                              "-Command", ps], timeout=240)
        o = out.strip()
        if "REMOVED=" in o:
            self._mark(it)
            self.log("已删除最旧还原点，保留最新一个。%s" % o, "success")
        elif "KEEP_ONLY_ONE" in o:
            self._mark(it)
            self.log("仅存在一个还原点，按要求保留，未做任何删除。", "info")
        elif "NO_POINTS" in o:
            self._mark(it)
            self.log("未发现系统还原点，无需处理。", "info")
        else:
            self.failed += 1
            self.log("删除还原点失败（可能需管理员或系统保护未开启）: %s" % o[-300:],
                     "error")

    def _do_dism(self, it):
        if self.preview:
            self.log("[预览] 将执行 DISM /StartComponentCleanup（WinSxS）", "preview")
            return
        self.log("DISM 组件清理开始，可能需要数分钟，请勿关闭程序。", "info")
        rc, out = self._exec(["DISM.exe", "/Online", "/Cleanup-Image",
                              "/StartComponentCleanup"], timeout=900)
        if rc == 0:
            self._mark(it)
            self.log("DISM WinSxS 组件清理完成。", "success")
        else:
            self.failed += 1
            self.log("DISM 清理失败(rc=%s): %s" % (rc, out[-500:]), "error")


# ---------------------------------------------------------------- GUI

class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("WinJunkCleaner — Windows 安全垃圾清理工具")
        self.geometry("1200x800")
        self.minsize(1000, 660)

        self.items = []
        self.iid_map = {}
        self.check = {}
        self.scanning = False
        self.cleaning = False
        self.freed_total = 0
        self.current_cleaner = None
        self.q = queue.Queue()
        self.is_admin = False
        try:
            self.is_admin = ctypes.windll.shell32.IsUserAnAdmin() != 0
        except Exception:
            pass

        self.scope_vars = {k: ctk.BooleanVar(value=True) for k in SCAN_KEYS}
        self.preview_var = ctk.BooleanVar(value=True)   # 默认预览，安全第一
        self.peritem_var = ctk.BooleanVar(value=False)

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        self.build_ui()
        self.after(100, self.pump)

    # ---------- 构建界面 ----------
    def build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # 顶部标题
        head = ctk.CTkFrame(self, corner_radius=14)
        head.grid(row=0, column=0, padx=14, pady=(12, 8), sticky="ew")
        ctk.CTkLabel(head, text="Windows 安全垃圾清理",
                     font=ctk.CTkFont(size=22, weight="bold")).pack(anchor="w", padx=18, pady=(12, 2))
        ctk.CTkLabel(head,
                     text="白名单扫描 + 硬性路径黑名单 · 预览/逐项确认/日志/汇总 · 高危操作单独二次确认",
                     font=ctk.CTkFont(size=12)).pack(anchor="w", padx=18, pady=(0, 8))
        ctk.CTkLabel(head,
                     text=("权限状态：管理员（可执行全部操作）" if self.is_admin
                           else "权限状态：普通用户（高危操作可能失败，建议以管理员身份运行）"),
                     text_color=("#4ade80" if self.is_admin else "#facc15"),
                     font=ctk.CTkFont(size=12)).pack(anchor="w", padx=18, pady=(0, 12))
        seg = ctk.CTkSegmentedButton(head, values=["深色", "浅色"],
                                     command=lambda v: ctk.set_appearance_mode(
                                         "dark" if v == "深色" else "light"))
        seg.set("深色")
        seg.place(relx=0.92, rely=0.30)

        # 扫描范围 + 控制
        ctrl = ctk.CTkFrame(self, corner_radius=14)
        ctrl.grid(row=1, column=0, padx=14, pady=8, sticky="ew")
        ctk.CTkLabel(ctrl, text="扫描范围", font=ctk.CTkFont(size=14, weight="bold"))\
            .grid(row=0, column=0, sticky="w", padx=14, pady=(10, 2))
        for i, k in enumerate(SCAN_KEYS):
            ctk.CTkCheckBox(ctrl, text=CATEGORY_NAMES[k], variable=self.scope_vars[k])\
                .grid(row=1 + i // 4, column=i % 4, sticky="w", padx=14, pady=3)

        btns = ctk.CTkFrame(ctrl, fg_color="transparent")
        btns.grid(row=0, column=4, rowspan=3, sticky="e", padx=14, pady=8)
        ctk.CTkButton(btns, text="开始扫描", width=110, command=self.do_scan)\
            .grid(row=0, column=0, padx=4, pady=4)
        ctk.CTkButton(btns, text="全盘扫描", width=110, command=self.do_full_scan)\
            .grid(row=0, column=1, padx=4, pady=4)
        ctk.CTkButton(btns, text="全选", width=70, command=lambda: self.select_all(True))\
            .grid(row=1, column=0, padx=4, pady=4)
        ctk.CTkButton(btns, text="全不选", width=70, command=lambda: self.select_all(False))\
            .grid(row=1, column=1, padx=4, pady=4)
        ctk.CTkSwitch(btns, text="预览模式(不删除)", variable=self.preview_var)\
            .grid(row=2, column=0, columnspan=2, sticky="w", padx=4, pady=4)
        ctk.CTkSwitch(btns, text="逐项确认", variable=self.peritem_var)\
            .grid(row=3, column=0, columnspan=2, sticky="w", padx=4, pady=4)

        # 主区域：列表 + 操作面板
        main = ctk.CTkFrame(self, corner_radius=14)
        main.grid(row=2, column=0, padx=14, pady=8, sticky="nsew")
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(main, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(10, 4), pady=10)
        left.grid_rowconfigure(0, weight=1)
        left.grid_columnconfigure(0, weight=1)
        self._build_tree(left)

        right = ctk.CTkFrame(main, width=250)
        right.grid(row=0, column=1, sticky="ns", padx=(4, 10), pady=10)
        ctk.CTkLabel(right, text="执行操作", font=ctk.CTkFont(size=15, weight="bold"))\
            .pack(anchor="w", padx=14, pady=(14, 6))
        ctk.CTkButton(right, text="清理选中项", height=42, fg_color="#dc2626",
                      hover_color="#b91c1c", command=self.do_clean)\
            .pack(fill="x", padx=14, pady=6)
        ctk.CTkButton(right, text="停止", fg_color="#6b7280", hover_color="#4b5563",
                      command=self.do_stop).pack(fill="x", padx=14, pady=4)
        ctk.CTkButton(right, text="打开所在位置",
                      command=self.open_location).pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(right, text="说明：", font=ctk.CTkFont(weight="bold"))\
            .pack(anchor="w", padx=14, pady=(16, 2))
        note = ("· 勾选即表示该项确认保留/清理。\n"
                "· 红色行 = 高危项，必须二次确认。\n"
                "· 默认开启预览模式，请先预览再执行。\n"
                "· 占用中或无权限的对象会自动跳过。\n"
                "· WinSxS 仅通过 DISM 处理，禁止手删。")
        ctk.CTkLabel(right, text=note, justify="left", anchor="w",
                     font=ctk.CTkFont(size=11)).pack(anchor="w", padx=14, pady=2)
        self.summary_label = ctk.CTkLabel(right, text="统计：—", wraplength=220,
                                          justify="left", font=ctk.CTkFont(size=12))
        self.summary_label.pack(anchor="w", padx=14, pady=(16, 6))
        self.progress_bar = ctk.CTkProgressBar(right)
        self.progress_bar.set(0)
        self.progress_bar.pack(fill="x", padx=14, pady=(6, 14))

        # 日志
        logf = ctk.CTkFrame(self, corner_radius=14)
        logf.grid(row=3, column=0, padx=14, pady=(0, 8), sticky="ew")
        ctk.CTkLabel(logf, text="执行日志", font=ctk.CTkFont(size=13, weight="bold"))\
            .pack(anchor="w", padx=14, pady=(8, 2))
        self.logbox = ctk.CTkTextbox(logf, height=150, wrap="none", font=ctk.CTkFont(size=11))
        self.logbox.pack(fill="x", padx=12, pady=(0, 10))
        for tag, col in (("info", "#9ca3af"), ("warn", "#facc15"),
                         ("error", "#f87171"), ("success", "#4ade80"),
                         ("preview", "#60a5fa")):
            self.logbox.tag_config(tag, foreground=col)
        self.logbox.configure(state="disabled")
        self.append_log("程序就绪。请勾选扫描范围并点击【开始扫描】。默认预览模式，不会产生任何更改。", "info")

    def _build_tree(self, parent):
        style = ttk.Style()
        style.theme_use("default")
        style.configure("Treeview", background="#242424", foreground="#e5e7eb",
                        fieldbackground="#242424", rowheight=26, borderwidth=0)
        style.configure("Treeview.Heading", background="#1f6aa5", foreground="white",
                        font=("Segoe UI", 10, "bold"))
        style.map("Treeview", background=[("selected", "#3a7ebf")])

        cols = ("sel", "category", "name", "path", "size", "status")
        self.tree = ttk.Treeview(parent, columns=cols, show="headings", selectmode="browse")
        widths = {"sel": 46, "category": 165, "name": 220,
                  "path": 470, "size": 90, "status": 250}
        heads = {"sel": "选", "category": "类别", "name": "名称", "path": "路径",
                 "size": "大小", "status": "状态 / 说明"}
        for c in cols:
            self.tree.heading(c, text=heads[c])
            self.tree.column(c, width=widths[c], anchor="center" if c in ("sel", "size") else "w",
                             stretch=(c == "path"))
        self.tree.tag_configure("danger", foreground="#f87171")
        self.tree.tag_configure("disabled", foreground="#6b7280")
        vs = ttk.Scrollbar(parent, orient="vertical", command=self.tree.yview)
        hs = ttk.Scrollbar(parent, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<Button-1>", self.on_tree_click)

    # ---------- 列表交互 ----------
    def on_tree_click(self, event):
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        if self.tree.identify_column(event.x) != "#1":
            return
        iid = self.tree.identify_row(event.y)
        if not iid or iid not in self.iid_map:
            return
        it = self.iid_map[iid]
        if not it["enabled"]:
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
            tags = ()
            if it["danger"]:
                tags = ("danger",)
            elif not it["enabled"]:
                tags = ("disabled",)
            self.tree.insert("", "end", iid=iid, tags=tags, values=(
                "☐", it["category"], it["name"], it["path"] or "",
                fmt_size(it["size"]) if it["path"] else "—", it["note"]))
        self.update_summary()

    def update_summary(self):
        sel = [it for iid, it in self.iid_map.items() if self.check.get(iid)]
        sel_size = sum(it["size"] for it in sel if it["path"])
        danger_n = sum(1 for it in sel if it["danger"])
        self.summary_label.configure(
            text=("发现 %d 项\n已勾选 %d 项\n选中大小 ≈ %s\n累计释放 %s\n高危项 %d（需二次确认）"
                  % (len(self.iid_map), len(sel), fmt_size(sel_size),
                     fmt_size(self.freed_total), danger_n)))

    # ---------- 日志 / 队列 ----------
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
                    self.scanning = False
                    self.append_log("扫描完成，共发现 %d 项。请逐项勾选后执行。" % len(a), "success")
                elif kind == "progress":
                    self.progress_bar.set(a / b if b else 0)
                elif kind == "clean_done":
                    self.on_clean_done(a, b)
        except queue.Empty:
            pass
        self.after(100, self.pump)

    # ---------- 扫描 ----------
    def do_scan(self, full=False):
        if self.scanning or self.cleaning:
            messagebox.showinfo("提示", "请等待当前任务完成。")
            return
        keys = [k for k in SCAN_KEYS if self.scope_vars[k].get()]
        self.scanning = True
        self.append_log("开始全盘扫描..." if full else "开始按范围扫描...", "info")
        threading.Thread(target=self._scan_worker, args=(full, keys), daemon=True).start()

    def do_full_scan(self):
        self.do_scan(full=True)

    def _scan_worker(self, full, keys):
        try:
            sc = Scanner()
            results = []
            if full:
                self.q.put(("log", "全盘扫描中，可能需要几分钟，请勿关闭程序。", "info"))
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
            self.scanning = False
            self.q.put(("log", "扫描异常: %s" % e, "error"))

    # ---------- 清理 ----------
    def ask_danger(self, it):
        result = {"ok": False}
        dlg = ctk.CTkToplevel(self)
        dlg.title("高危操作 · 二次确认")
        dlg.geometry("540x330")
        dlg.transient(self)
        dlg.grab_set()
        ctk.CTkLabel(dlg, text="高危操作确认",
                     font=ctk.CTkFont(size=18, weight="bold"), text_color="#f87171")\
            .pack(anchor="w", padx=20, pady=(18, 4))
        ctk.CTkLabel(dlg, text="项目：" + it["name"],
                     font=ctk.CTkFont(size=14, weight="bold")).pack(anchor="w", padx=20, pady=4)
        ctk.CTkLabel(dlg, text="影响：" + it["note"], wraplength=500,
                     justify="left").pack(anchor="w", padx=20, pady=4)
        ctk.CTkLabel(dlg, text="命令：" + DANGER_CMD.get(it["op"], ""), wraplength=500,
                     justify="left", font=ctk.CTkFont(size=11)).pack(anchor="w", padx=20, pady=4)
        if not self.is_admin:
            ctk.CTkLabel(dlg, text="警告：当前非管理员权限，该操作很可能失败。",
                         text_color="#facc15").pack(anchor="w", padx=20, pady=4)
        var = ctk.BooleanVar(value=False)
        Btn = ctk.CTkButton(dlg, text="确认执行", state="disabled", fg_color="#dc2626",
                           hover_color="#b91c1c",
                           command=lambda: (result.update(ok=True), dlg.destroy()))
        ctk.CTkCheckBox(dlg, text="我已了解上述影响并确认执行", variable=var,
                        command=lambda: Btn.configure(state="normal" if var.get() else "disabled"))\
            .pack(anchor="w", padx=20, pady=(14, 10))
        Btn.pack(side="left", padx=(20, 8), pady=16)
        ctk.CTkButton(dlg, text="取消", command=dlg.destroy)\
            .pack(side="left", padx=8, pady=16)
        self.wait_window(dlg)
        return result["ok"]

    def do_clean(self):
        if self.scanning or self.cleaning:
            messagebox.showinfo("提示", "请等待当前任务完成。")
            return
        selected = [it for iid, it in self.iid_map.items() if self.check.get(iid)]
        if not selected:
            messagebox.showinfo("提示", "请先勾选要处理的项目。")
            return
        per_item = self.peritem_var.get()
        preview = self.preview_var.get()
        final = []
        for it in selected:
            if it["danger"]:
                if not self.ask_danger(it):
                    continue
            elif per_item:
                q = ("确认处理以下项目？\n\n%s\n%s\n大小：%s" %
                     (it["name"], it["path"] or "(命令操作)", fmt_size(it["size"])))
                if not messagebox.askyesno("逐项确认", q):
                    continue
            final.append(it)
        if not final:
            self.append_log("未确认任何项目，已取消清理。", "warn")
            return
        if preview:
            self.append_log("【预览模式】以下操作只记录、不执行任何删除。", "preview")
        self.cleaning = True
        cleaner = Cleaner(
            log=lambda m, l: self.q.put(("log", m, l)),
            progress=lambda d, t: self.q.put(("progress", d, t)),
            preview=preview, per_item=per_item)
        self.current_cleaner = cleaner
        threading.Thread(target=self._clean_worker, args=(cleaner, final), daemon=True).start()

    def _clean_worker(self, cleaner, final):
        cleaner.run(final)
        self.q.put(("clean_done", cleaner, final))

    def on_clean_done(self, cleaner, final):
        self.cleaning = False
        self.current_cleaner = None
        self.freed_total += cleaner.freed
        if cleaner.preview:
            self.append_log("【预览完成】预计可释放 %s，共 %d 项，异常/跳过 %d 项，未做任何更改。"
                            % (fmt_size(cleaner.freed), cleaner.done_count, cleaner.failed),
                            "success")
        else:
            for iid, it in list(self.iid_map.items()):
                if it["id"] in cleaner.success_ids:
                    self.tree.delete(iid)
                    self.iid_map.pop(iid, None)
                    self.check.pop(iid, None)
            self.append_log("清理完成：释放 %s，成功 %d 项，跳过/失败 %d 项。"
                            % (fmt_size(cleaner.freed),
                               cleaner.done_count - cleaner.failed, cleaner.failed),
                            "success")
        self.update_summary()

    def do_stop(self):
        if self.current_cleaner:
            self.current_cleaner._stop = True
            self.append_log("已发出停止请求，将在当前项完成后停止。", "warn")

    def open_location(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在列表中选择一行。")
            return
        it = self.iid_map.get(sel[0])
        if not it or not it["path"] or not os.path.exists(it["path"]):
            messagebox.showinfo("提示", "该项没有可打开的本地路径。")
            return
        try:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(it["path"])])
        except Exception as e:
            self.append_log("打开位置失败: %s" % e, "error")


def main():
    if not HAS_CTK:
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(
            "缺少依赖",
            "本程序需要 customtkinter 才能显示美化界面。\n\n请先运行：\n    pip install customtkinter\n\n然后重新运行本脚本。")
        return
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
