# Vocalcite

**Vocalcite** 是一个轻量级跨平台本地桌面工具（PySide6 / Qt 6），作为 **MusicBrainz Picard 3.0.5** 与本地播放器 **Musicovite** 之间的人声 / 纯音乐（Vocal / Instrumental）分拣工作台。

> **核心特性 / Core Highlights**
> - **Picard 式暂存工作流**：导入、拖拽、快捷键移动与阈值归类均先在内存中暂存并标为「待保存」，仅在显式点击保存（`Ctrl+S`）时写回磁盘。
> - **零 PyTorch 重依赖**：基于 `onnxruntime` + Silero VAD v5 ONNX 模型与系统 `ffmpeg` CLI 进行本地人声占比检测，无需安装 `torch`。
> - **下游增量缓存友好**：写入标签后保留系统更新后的文件 `mtime`，确保 Musicovite 等播放器可自动识别文件变更。

---

## 支持格式与标签映射 / Supported Formats & Tag Mapping

支持以下 **6 种音频格式**（扩展名大小写不敏感），严格对齐 Picard 3.0.5 标签规范：

| 格式 | Mutagen 类 | `VOCAL_TYPE` 读写键 | `LANGUAGE` 只读键 |
| :--- | :--- | :--- | :--- |
| `.m4a` | `MP4` | `----:com.apple.iTunes:VOCAL_TYPE`（UTF-8 FreeForm） | `----:com.apple.iTunes:LANGUAGE` |
| `.flac` | `FLAC` | `VOCAL_TYPE`（Vorbis Comment） | `LANGUAGE` |
| `.ogg` | `OggVorbis` | `VOCAL_TYPE`（Vorbis Comment） | `LANGUAGE` |
| `.opus` | `OggOpus` | `VOCAL_TYPE`（Vorbis Comment） | `LANGUAGE` |
| `.mp3` | `MP3` | `TXXX:VOCAL_TYPE`（ID3 UTF-8） | `TLAN` |
| `.wav` | `WAVE` | `TXXX:VOCAL_TYPE`（RIFF ID3 chunk） | `TLAN` |

**初始分桶规则：**
1. `VOCAL_TYPE=vocal` → **Vocal**（来源：`原有标签`，未修改）
2. `VOCAL_TYPE=instrumental` → **非 Vocal**（来源：`原有标签`，未修改）
3. 无有效 `VOCAL_TYPE` 且 `LANGUAGE` 含 `zxx`：
   - 开启「自动归类 `zxx`」（默认开启）→ **非 Vocal**（来源：`语言 zxx`，标为待保存）
   - 关闭该选项 → **未定**（未修改）
4. 其余情况 → **未定**（未修改）

将已有 `VOCAL_TYPE` 标签的曲目移回 **未定** 后保存，会从文件标签中删除 `VOCAL_TYPE`（不触碰其他标签）。

---

## 运行环境要求 / Prerequisites

- **Python 3.10+**
- **系统 `ffmpeg` CLI**：需可在 `PATH` 中找到，或在应用「设置」中手动指定 `ffmpeg` 可执行文件路径（仅运行 VAD 检测时需要；导入、试听与标签保存不依赖 `ffmpeg`）
- **无需 PyTorch**（核心依赖：`PySide6`、`mutagen`、`onnxruntime`、`numpy`）

---

## 安装与运行 / Installation & Running

```bash
# 以可编辑模式安装（包含开发测试依赖 pytest）
pip install -e ".[dev]"
```

启动应用（以下任一方式）：

```bash
vocalcite
# 或
python -m vocalcite.app
```

仓库已内置 `assets/models/silero_vad.onnx`。若需重新下载 Silero VAD v5 ONNX 模型，可运行：

```bash
python scripts/download_vad_model.py --force
```

---

## 快捷键 / Keyboard Shortcuts

在任意分桶表格聚焦时可使用以下快捷键：

| 快捷键 | 功能 |
| :--- | :--- |
| `V` / `1` | 将选中曲目移至 **Vocal** 框（支持撤销） |
| `I` / `2` | 将选中曲目移至 **非 Vocal** 框（支持撤销） |
| `U` / `0` | 将选中曲目移回 **未定** 框（支持撤销） |
| `Space` | 播放 / 暂停当前曲目（未加载时播放当前选中行） |
| `Left` / `Right` | 当前播放进度后退 5 秒 / 前进 5 秒 |
| `Ctrl+S` | 保存所有待保存曲目的 `VOCAL_TYPE` 标签到磁盘 |
| `Ctrl+Z` | 撤销上一步分桶或列表操作 |
| `Ctrl+Y` | 重做已撤销的操作（Windows/macOS 亦支持 `Ctrl+Shift+Z`） |
| `Delete` | 仅从当前工作区移除选中曲目（**绝不删除磁盘文件**） |

---

## 运行测试 / Running Tests

```bash
pytest -v
```

---

## 构建独立桌面应用 / Building Standalone App

安装打包依赖后即可使用 PyInstaller 构建独立桌面应用（内置 `silero_vad.onnx` 与 `onnxruntime`）：

```bash
pip install -e ".[build]"

# 默认目录版（dist/Vocalcite/，推荐，类似 Picard 分发方式）
python scripts/build_app.py

# 单文件版（dist/Vocalcite.exe 或 dist/Vocalcite）
python scripts/build_app.py --onefile

# 可选：将系统 PATH 中的 ffmpeg 一并复制到输出目录，实现完全开箱即用
python scripts/build_app.py --bundle-ffmpeg
```
