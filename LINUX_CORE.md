# Linux / WSL 无头核心（Linux Core）

在 Linux 或 WSL（Windows Subsystem for Linux）里只跑共享核心
（`app/config.py`、`app/core.py`、`app/secure_store.py` 等），不带 Windows GUI。
本分支在既有 CLI 入口之外补充核心兼容性与 POSIX 启动器，不改 Windows 行为。

## 前提

- Python 3.10+（核心只依赖标准库；实际解析/下载需要 `yt-dlp`，见 `requirements.txt`）
- ffmpeg / ffprobe：装在系统 PATH 里即可，例如 Debian/Ubuntu：
  ```bash
  sudo apt install ffmpeg
  ```
  Windows 仍优先使用程序目录自带的 `ffmpeg.exe`；Linux/WSL 没有自带目录时会自动
  从 PATH 找系统 `ffmpeg` / `ffprobe`（`app.config.find_executable` /
  `ffmpeg_path()` / `ffprobe_path()`）。弹幕版视频、音视频合并都走这个解析，不再写死 `.exe`。
- Node.js（或 Deno / Bun）：YouTube 解析校验需要一个 JS 运行时，系统 PATH 里的
  `node` / `deno` / `bun` 会被自动发现（`app.core._find_js_runtimes`），无需额外配置。

## 数据目录：LINKDL_DATA_DIR

默认数据目录仍是 `%APPDATA%\VideoDownloader`（设置、历史、登录信息、运行时等）。
设置环境变量可覆盖核心的 `DATA` 目录：

```bash
export LINKDL_DATA_DIR="$HOME/.local/share/link-downloader"
```

未设置或为空时行为不变。覆盖后，配置、历史数据库、cookies、日志等都落到该目录。

## 凭据加密与明文 opt-in（重要）

- Windows：DPAPI（只有当前 Windows 用户能解密），行为不变。
- Android：Keystore 后端（`secure_store.set_backend()`），行为不变。
- Linux/WSL：没有可用的系统加密后端。**默认拒绝**写入和读取明文凭据
  （`secure_store.protect()` / `unprotect()` 会抛 `OSError`，`read()` 返回 `None`），
  不会静默落明文。

确需明文（例如纯开发/一次性测试环境）时，必须显式开启：

```bash
export LINKDL_ALLOW_PLAINTEXT_CREDENTIALS=1
```

风险：开启后，B站登录、网站 Cookie 等凭据以明文形式保存在数据目录里，
任何能读到该目录的进程或用户都能直接当作账号使用。开启时文件会收紧为
仅属主读写（文件 `0o600`、目录 `0o700`），但这只是权限收紧，**不等于加密**。
不要在多人共用的机器或长期运行环境里开启。

## Deno 自动下载仍然是 Windows-only

`runtime_update.supported()` 仍只在 Windows 上为真：Linux/WSL 不会自动下载
Windows 版 Deno，也不会尝试下载 Linux 版。YouTube 需要 JS 运行时请自己安装
系统 Node.js / Deno / Bun 并放进 PATH；没有时解析可能缺清晰度或失败，
其余功能不受影响。

## POSIX 启动器：./link-downloader

仓库根目录有一个 POSIX `sh` 启动器 `link-downloader`（可执行文件），
等价于 `.venv-headless/bin/python -m app.cli`，参数原样转发，
调用方的工作目录保持不变（所以 `--output-dir ./Downloads` 仍相对调用方解析）：

```bash
./link-downloader parse "https://example.com/video"
./link-downloader parse "https://example.com/video" --json
./link-downloader download "https://example.com/v" --output-dir ./Downloads
```

- 默认解释器：仓库里的 `.venv-headless/bin/python`（按 `HEADLESS.md` 的
  Setup 用 uv 建好并装 `requirements-headless.txt`）。
- 覆盖解释器：`LINKDL_PYTHON=/path/to/python ./link-downloader ...`。
- 解释器缺失或不可执行时，启动器往 stderr 打印明确提示并以 127 退出，
  不会静默失败。
- 启动器把仓库根目录加到 `PYTHONPATH`（已有值保留在后面），
  因此从任何目录调用、路径含空格/Unicode 都没问题。
- 局限：这是**源码检出**专用的启动器，不是安装包/可执行程序——它需要
  旁边的仓库文件和一个现成的 Python 环境才可用；没有 Windows 版，
  不要把它当作已打包的 `LinkDownloader.exe` 的替代品。Windows 仍用
  exe 的 `--cli` 或直接调 venv Python（见 `HEADLESS.md`）。

## 离线测试

```bash
python -m unittest tests.test_linux_core -v
python -m unittest tests.test_posix_launcher -v
python tools/test_core_offline.py
```

测试只用标准库、临时目录和替身，不联网、不使用真实账号或真实凭据。
