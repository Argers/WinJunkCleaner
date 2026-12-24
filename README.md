# WinJunkCleaner Pro — Windows 安全垃圾清理工具

一个用 Python + customtkinter 编写的 Windows 系统垃圾清理程序，带美化 GUI，提供**白名单式扫描 + 硬性路径黑名单**双重安全校验，所有删除前都会验证目标不在受保护目录中。

## 下载

前往 [Releases](../../releases) 页面下载打包好的单文件 EXE，双击即可运行，无需安装 Python：

| 文件 | 说明 |
|---|---|
| `WinJunkCleanerPro.exe` | **Pro 全能版**（推荐）：垃圾清理 + 临时目录重定向 + 每周自动清理 + 系统重置向导 |
| `WinJunkCleaner.exe` | 标准版：勾选列表 + 预览模式 + 逐项确认 + 全盘扫描 |
| `WinJunkCleanerUltimate.exe` | 终极版：一键清空所有垃圾 + 系统重装前置向导 |

> 建议**右键 → 以管理员身份运行**，否则计划任务创建、还原点、DISM 等高危操作会受权限限制。

## 功能概览

### 垃圾清理

按范围扫描并清理：

- `%TEMP%` 中的构建/解包残留：`lib_merge`、`workbuddy-update-x64`、`rea-ghidra-*`、`jadx-temp-*`、`poc_build`、`fsc_tmp`、APK 残留等
- `*-updater` 更新包残留
- WinGet 下载缓存
- uv / pip / npm 包缓存（**仅通过各自官方命令** `uv cache clean`、`pip cache purge`、`npm cache clean --force` 清理，不影响已安装环境）
- `C:\Windows\Temp`（占用中的文件自动跳过）
- 系统日志、WER 错误报告、转储文件
- 缩略图 / 着色器缓存
- Edge 的 Cache / Code Cache / GPUCache / ShaderCache（**绝不触碰书签、密码、历史**）
- **全盘扫描**：按签名与深度限制发现其它可清理垃圾

交互能力：预览模式（只记录不删除）、逐项确认、带复选框的结果列表、执行日志、释放空间汇总；遇到被占用或无权限对象时跳过并记录原因。

### 高危操作（需单独二次确认，不参与一键清理）

- 清空回收站
- 通过 `powercfg /h off` 关闭休眠（删除 `hiberfil.sys`）
- 删除最旧的系统还原点（保留最新一个）
- 仅通过 DISM 清理 WinSxS（**禁止手删**）

### 临时目录重定向（Pro 版）

- 一键把用户级 `TEMP` / `TMP` 改到自定义目录（默认 `D:\Temp`）
- 系统级 `C:\Windows\TEMP` 保持不动
- 自动记录原值，支持一键回滚
- 提示生效范围：新程序立即生效，已运行程序需重启

### 每周自动清理（Pro 版）

- 通过 Windows 计划任务每周运行，删除临时目录中超过指定天数的文件
- 静默参数 `--scheduled-clean` 无窗口运行，结果写入日志
- 可自定义目录、保留天数、是否含系统临时目录、运行日与时间

### 系统重置向导（Pro 版 / 终极版）

- 先备份个人数据（桌面/文档/下载等）与程序清单、驱动，校验通过后解锁官方「重置此电脑」入口
- **不会自动格式化或删除系统分区**，真正的重置始终走 Windows 官方界面

## 安全边界（硬性禁止）

程序在删除前会二次拦截以下路径，绝不手工删除或改动：

- `C:\Windows\Installer`
- `C:\ProgramData\Package Cache`
- `C:\Windows\WinSxS`（仅允许 DISM）
- AppData 中的软件数据（豆包等）
- 桌面 / 文档 / 下载 / 图片 / 音乐 / 视频等个人目录
- 盘符根目录

## 从源码运行 / 打包

```bash
pip install customtkinter pillow
python windows_junk_cleaner_pro.py
```

打包 EXE（需要带 tkinter 的 Python 环境，例如 python.org 官方安装版）：

```bash
pip install pyinstaller
pyinstaller -F -w -n WinJunkCleanerPro windows_junk_cleaner_pro.py
```

## 源码结构

| 文件 | 说明 |
|---|---|
| `windows_junk_cleaner.py` | 基础模块：`SafetyGuard` 安全护栏、`Scanner` 扫描器、`Cleaner` 清理器 + 标准版界面 |
| `windows_junk_cleaner_pro.py` | Pro 全能版界面（复用基础模块），四个标签页 |
| `windows_junk_cleaner_ultimate.py` | 终极版界面（复用基础模块） |

## 许可

仅供个人学习与系统维护使用。
