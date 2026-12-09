# 地道美语翻译（桌面划词与英语学习小部件）

基于 **Python + PySide6** 打造的 Windows 轻量级中英互译与英语学习桌面工具。支持**在线云端大模型**、**本地 Ollama 大模型**与 **Argos Translate 离线机翻**三种翻译模式，并内置**本地 `spaCy` 英文句法结构可视化标注**、**AI 长难句深度拆解 & 地道习语讲解**、**单击单词/词组五栏离线词典**以及 **Kokoro-82M 纯离线美式英语朗读**。

> 项目源码仅包含应用程序代码，不包含任何私人 API Key 或第三方大模型权重文件；Clone 后可按下方指引按需装配本地模型。
> 如需查看完整目录结构、系统分层图与核心机制时序图，请阅读 **[项目架构与模块设计文档](./docs/ARCHITECTURE.md)**。

---

## 一、核心功能与模式对照

- **双路径翻译**：
  - **跨软件全局划词**：任意浏览器、文档、PDF、IDE 中拖选文本 → 鼠标右下方弹出不抢焦点的 `[ 译 | > ]` 胶囊（**松开鼠标绝不发送 `Ctrl+C`、不干扰原生选区与复制**）→ 只有真正点击 `译` 时才按需取词并出完整「原文 + 译文」流式卡片；自动排除截图工具（`Win+Shift+S` 等）与独立终端（CMD / PowerShell / Windows Terminal / WSL / Ubuntu），且 Win32 多格式剪贴板无损还原，绝不覆盖截图和复制的文件。
  - **全局快捷键主面板**：默认 `Alt + Space`（或点托盘图标）随时呼出/隐藏，支持四边四角自由缩放与双击标题栏全屏。
  - **手动方向控制 (`>`)**：两条路径均支持自动识别方向，或点 `>` 强制选择 `中译英` / `英译中`。
- **英文定向学习闭环（无论中译英或英译中，解析与朗读均自动锚定英文侧）**：
  - **彩色下划线句法结构图**：由本地 `spaCy` 毫秒级秒出，直接标注主/谓/宾/系/表/定/状/各类从句，悬停查看中文修饰说明。
  - **🧩 长难句深度拆解**：结合句法嵌套线索，由大模型提炼主干骨架、逐层剥离嵌套从句与非谓语定状语、点破语法难点（不重复翻译句意）。
  - **💡 地道习语 / 常用表达**：单独拉出欧美高频习语、动词短语与文化惯用表达，附中文释义、语境语气与 `[🔊朗读]`。
  - **单词/词组单击离线查词**：英文自动标注实线词组与虚线重点词，单击弹出可缩放的五栏结构化词典小卡（`音标`、`词性`、`释义`、`语境讲解`、`使用案例`）并支持点读发音。
  - **🔊 Kokoro-82M 纯离线美语朗读**：内置 5 款地道美语男女声与 4 档语速（`0.75x ~ 1.15x`），单词、词组、整句、长难句与习语均可离线点读。

### 三种翻译模式能力对照

| 能力 | 在线 AI（云端大模型） | 方案 B：本地 Ollama | 方案 A：离线 Argos |
| :--- | :---: | :---: | :---: |
| **中英双向互译（自动 + 手动方向）** | 支持（流式） | 支持（流式） | 支持（100% 离线） |
| **本地 `spaCy` 彩色句法结构标注** | 支持（毫秒级秒出） | 支持（毫秒级秒出） | 支持（毫秒级秒出） |
| **🧩 长难句深度拆解 & 💡 地道习语** | 支持（失效可自动降级 Ollama） | 支持（纯离线） | 不提供（纯机翻无大模型） |
| **单词/词组下划线 & 单击离线查词** | 支持 | 支持（纯离线） | 支持（本地 `spaCy` 切词） |
| **🔊 Kokoro-82M 纯离线美语朗读** | 支持 | 支持 | 支持 |

---

## 二、Clone 后的环境安装与手动装配指引

为遵守各开源模型许可协议并保持仓库轻量，第三方模型权重需由使用者自行从官方渠道下载并放入指定目录：

### 1. 创建 Python 环境并安装依赖

建议使用 Python `3.10 ~ 3.12`（以下以 Conda 为例，也可使用 `venv`）：

```powershell
git clone <你的仓库地址>
cd translation

conda create -n translation python=3.12 -y
conda activate translation
pip install -r requirements.txt
```

> 若需要启用 **方案 A（Argos 纯离线机翻）**，再额外执行：`pip install argostranslate`

### 2. 初始化配置文件（`config.json`）

程序首次启动会自动生成本地 `config.json`（已被 `.gitignore` 忽略，切勿提交到公开仓库），也可先复制模板再修改：

```powershell
copy config.example.json config.json
```

或直接启动程序后，点击主面板右上角 **⚙️ 设置** 图标在图形界面里填写 API Key、模型与语音偏好。

### 3. 安装本地英文句法模型（`spaCy` · 推荐，约 40 MB）

用于所有模式下的毫秒级彩色句法结构标注与方案 A 离线词组切分。

- **官方来源（MIT 协议）**：
  - 官方发布页：<https://github.com/explosion/spacy-models/releases>
  - HuggingFace 官方页：<https://huggingface.co/spacy/en_core_web_md>
- **安装命令**（安装进当前 Python 环境，无需手动放文件夹）：
  ```powershell
  python -m spacy download en_core_web_md
  ```
  > 若机器网络无法直连 GitHub，可从官方 HuggingFace（或国内镜像）下载对应 `en_core_web_md-*.whl` 文件后本地执行 `pip install --no-deps <文件名.whl>`。

### 4. 装配离线美语语音包（`Kokoro-82M ONNX` · 可选，约 90 MB）

用于单词、词组、句子与习语的纯离线美式英语朗读。

- **官方来源（Apache-2.0 协议）**：
  - 推理库项目：<https://github.com/thewh1teagle/kokoro-onnx>
  - ONNX 权重与声线官方仓：<https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX>
- **放置路径**：`models/tts/`（目录结构必须如下）
  ```text
  models/tts/
  ├── kokoro-v1.0.int8.onnx   # 由官方 onnx/model_quantized.onnx（或 kokoro-v1.0.onnx）重命名放入
  └── voices-v1.0.bin         # 官方 voices-v1.0.bin，或由官方 voices/*.bin 打包生成的 .npz 声线文件
  ```
- **打包精选 5 款美语声线示例**（若从 `onnx-community/Kokoro-82M-v1.0-ONNX` 分别下载了 `voices/af_heart.bin`、`af_bella.bin`、`af_nicole.bin`、`am_michael.bin`、`am_adam.bin`，可用如下脚本合并为 `models/tts/voices-v1.0.bin`）：
  ```python
  from pathlib import Path
  import numpy as np

  src_dir = Path("你下载单个声线bin的目录")
  names = ("af_heart", "af_bella", "af_nicole", "am_michael", "am_adam")
  voices = {
      name: np.fromfile(src_dir / f"{name}.bin", dtype=np.float32).reshape(-1, 1, 256)
      for name in names
  }
  with open("models/tts/voices-v1.0.bin", "wb") as f:
      np.savez(f, **voices)
  ```

### 5. 安装方案 B：本地大模型（`Ollama` · 可选）

用于纯离线地道美语翻译、长难句深度拆解、习语提取及五栏语境词典查词，并作为在线 AI 断网时的自动降级引擎。

- **官方下载**：<https://ollama.com>
- **拉取模型**（推荐 7B 译文更地道；内存紧张可选 3B）：
  ```powershell
  ollama pull qwen2.5:7b
  # 或轻量版：
  ollama pull qwen2.5:3b
  ```
- **自定义模型存放盘符（可选）**：如需将模型存放在非 C 盘，可配置系统环境变量 `OLLAMA_MODELS=D:\OllamaModels` 并重启 Ollama。在程序设置页点击模型旁的 **「刷新」** 即可自动识别本机已安装的 Ollama 模型。

### 6. 安装方案 A：纯离线神经机翻语言包（`Argos Translate` · 可选，约 160 MB）

用于低内存/纯 CPU 应急离线互译。

- **官方来源（MIT 协议）**：<https://github.com/argosopentech/argos-translate>
- **放置路径**：`models/argos/`
  ```text
  models/argos/
  ├── translate-zh_en.argosmodel
  └── translate-en_zh.argosmodel
  ```
- **自动下载命令**：已安装 `argostranslate` 后，直接运行项目自带脚本即可自动拉取官方简中 ↔ 英文语言包并放入上述目录：
  ```powershell
  python download_argos_models.py
  ```

---

## 三、启动与日常使用指南

### 1. 启动方式

- **首次命令行启动（自动生成快捷方式）**：
  ```powershell
  conda activate translation
  python main.py
  ```
  > 首次运行 `main.py` 时，程序会自动在项目根目录生成带 `app_icon.ico` 图标的无黑框快捷方式 **`地道美语翻译.lnk`**（自动绑定当前环境的 `pythonw.exe`）。
- **日常无黑框常驻启动**：
  - 之后直接双击自动生成的 **`地道美语翻译.lnk`**（可复制一份到桌面或固定到任务栏），也可双击 `启动地道美语翻译.vbs` 启动。
  - **开机自启（可选）**：`Win + R` 输入 `shell:startup`，将 `地道美语翻译.lnk` 复制一份放入即可。
- 程序启动后常驻右下角**系统托盘**，内置单实例防多开（后台运行时再次启动会自动呼出主面板）。

### 2. 日常操作速查

| 场景 | 操作方式 |
| :--- | :--- |
| **跨软件划词翻译** | 外部软件左键拖选文字 → 点右下方浮出的 **`译`**（自动方向）或点 **`>`** 强制选 **`中译英` / `英译中`**。 |
| **主面板呼出与翻译** | 按 **`Alt + Space`**（或点托盘图标）→ 输入内容 → 点 **`翻译 Translate`**（或 `Ctrl+Enter`），点 **`>`** 可指定方向。 |
| **句段结构标注 & 长难句拆解** | 点击卡片/主面板上的 **`✨ 句段解析`**（或在英文框内划选指定长句后点浮出的解析条 / 右键菜单），即可秒出彩色句法图，随后异步呈现 **🧩 长难句深度拆解** 与 **💡 地道习语**。 |
| **单词 / 词组离线查词** | 在英文内容中**单击**蓝色实线（词组）或灰蓝虚线（单词），右下角即弹出五栏结构化词典卡片。 |
| **离线美语朗读** | 点击卡片/主面板/句段抽屉的 **`🔊 朗读`**、词典弹窗词条旁的 **🔊 图标**、或长难句/习语旁的 **`[🔊朗读]`**；播放中再次点击随时停止。声线与语速可在设置页切换并试听。 |
| **模式切换与退出** | 右键托盘图标可一键切换 `在线 AI / 方案 B (Ollama) / 方案 A (Argos)`、暂停划词或 `退出程序`。 |
| **终端与截图自动避让** | 在截图工具、CMD、PowerShell、Windows Terminal、WSL/Ubuntu 内拖选文字时，程序自动静默避让；在浏览器、文档及各类 IDE 中划选松开时也绝不触发模拟 `Ctrl+C`，不影响原生选字复制，按需点击 `译` 即可翻译。 |

---

## 四、免责声明与开源许可说明

- 本仓库仅包含应用程序源代码与轻量界面资源，不附带、不分发任何第三方预训练模型权重文件（`spaCy`、`Kokoro-82M`、`Ollama/Qwen`、`Argos Translate` 均请直接从各自官方开源渠道获取并遵守其对应开源协议）。
- 详细架构设计与模块路径说明请查阅 **[docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md)**。
