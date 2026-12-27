# 项目架构与模块设计文档

本文档记录项目的完整目录结构、模块职责、多线程通信架构与核心交互机制，适用于二次开发与源码阅读。日常使用与模型装配请参见根目录 [README.md](../README.md)。

---

## 一、项目目录与模块结构

```text
translation/
├── main.py                              # 程序入口：Conda DLL 挂载、QLocalServer 单实例守卫、Fusion 浅色主题与启动
├── config.example.json                  # 配置文件安全模板（无密钥；运行时实际读写被忽略的 config.json）
├── requirements.txt                     # Python 依赖清单（核心依赖 + spaCy / Kokoro / Argos 可选离线能力）
├── download_argos_models.py             # 方案 A 官方简体中文 <-> 英文离线包自动下载与安装脚本
├── app_icon.ico                         # 多分辨率应用图标（供 Windows 快捷方式与窗口图标使用）
├── 启动地道美语翻译.vbs                  # Windows 无黑框静默启动脚本（自动探测本地 pythonw.exe）
├── README.md                            # 使用说明与 Clone 后模型资源装配指引
├── docs/
│   └── ARCHITECTURE.md                  # 项目架构、模块路径与核心流程图（本文件）
├── models/
│   ├── argos/                           # 方案 A：Argos 离线机翻语言包目录（*.argosmodel 由用户下载后放置）
│   │   └── README.txt
│   ├── asr/                             # 离线英文语音转写模型目录（faster-whisper 如 base.en/、small.en/）
│   │   └── README.txt
│   └── tts/                             # Kokoro-82M 离线美语语音包目录（*.onnx 与 *.bin 由用户下载后放置）
│       └── README.txt
└── app/
    ├── asr_engine.py                    # 共享离线 ASR 引擎（faster-whisper + Silero VAD ONNX + PyAudioWPatch 双路径采集）
    ├── config.py                        # AppConfig 数据结构与 config.json 原子读写（含翻译、离线、TTS 与 ASR 配置）
    ├── controller.py                    # 核心调度中心：串联 OS 钩子、托盘菜单、全部窗口（含对话窗/转写窗/截屏蒙版）、OCR/TTS/ASR 与 QThread 线程
    ├── ocr_engine.py                    # 本地轻量 RapidOCR (PP-OCRv4 ONNX) 懒加载引擎、自适应边缘补白/BGR 预处理与断行智能重组
    ├── os_monitor.py                    # pynput 全局鼠标监听、按需无损剪贴板保护、UIPI 检测、终端排除与 Windows 原生 RegisterHotKey 全局热键
    ├── offline_engine.py                # Argos 懒加载与 Stanza 纯离线补丁、词组区间对齐器、长难句/习语 JSON 解析器
    ├── syntax_parser.py                 # 基于本地 spaCy (en_core_web_md) 的英文依存树短语归并解析器、倒装拆分与离线词组提取
    ├── translator.py                    # 方向检测、防复读 Prompt、共享纯 LLM 防漏中文校对及翻译/解析/查词/纯英语对话 ChatWorker
    ├── tts_engine.py                    # Kokoro-82M ONNX 懒加载合成引擎、LRU 内存缓存与 Windows 异步音频播放管理器
    └── ui/
        ├── styles.py                    # Fusion 浅色主题、全局 QToolTip 与各窗口（含对话窗）QSS、阴影、WS_EX_NOACTIVATE、屏幕钳位
        ├── icons.py                     # 纯代码矢量图标绘制（应用、对话气泡、设置、复制、最大化/还原、朗读喇叭、停止按钮）
        ├── check_white.png              # 复选框白色对勾图标
        ├── chevron_down.png             # 下拉框箭头图标
        ├── float_button.py              # 路径 1：无焦点悬浮胶囊 [译 | >]（含 WM_MOUSEACTIVATE 拦截）与上下排版方向菜单
        ├── result_card.py               # 路径 1：完整原文+译文双框可 8 方向缩放悬浮卡片（支持英文定向解析与朗读）
        ├── main_panel.py                # 路径 2：可缩放/全屏主输入输出面板（含「音频转写」「英语对话」入口及原文麦克风语音输入）
        ├── chat_window.py               # 路径 4：独立可 8 方向缩放纯英语 AI 对话窗（双模式开场、渐变气泡、麦克风语音输入与全套解析复用）
        ├── transcription_window.py      # 路径 5：独立可 8 方向缩放连贯转写窗（视频回环/麦克风切换、句尾灰斜体初级识别→无缝拼接正文、单击查词与划选浮窗直通）
        ├── output_edit.py               # 通用可交互文本框（智能自动滚屏、可配底色词组下划线）与三段式句段解析抽屉 AnalysisDrawer
        ├── syntax_view.py               # 彩色下划线句法结构图自定义绘制画布（SyntaxDiagramCanvas）与修饰说明气泡
        ├── lookup_popup.py              # 单击下划线弹出的五栏结构化离线词典卡片（支持朗读与 8 方向缩放）
        ├── snip_overlay.py              # 主面板按需触发的全屏冻结框选截屏蒙版（供本地 RapidOCR 识图）
        └── settings_dialog.py           # 紧凑下拉式设置窗口（三引擎配置、连通性测试、Ollama 模型刷新、Kokoro 声线语速试听）
```

---

## 二、整体分层与多线程架构

所有系统钩子监听、耗时剪贴板操作、本地 NLP/TTS 推理与网络/Ollama 请求均与 Qt 主 UI 线程严格隔离，跨线程全部通过 Qt `Signal / Slot` 通信，确保界面不卡顿、不阻塞系统鼠标：

```mermaid
flowchart TB
    subgraph OS["OS 系统监听层 (独立后台线程)"]
        Mouse["GlobalMouseMonitor (pynput 鼠标监听)"]
        Hotkey["GlobalHotkeyManager (keyboard 全局快捷键)"]
        Win32["Win32 守卫 (截图/独立终端/WSL 排除 & 点击时按需无损剪贴板快照)"]
    end

    subgraph UI["Qt 主线程 (GUI 事件循环)"]
        Ctrl["AppController (核心控制器)"]
        Tray["QSystemTrayIcon (系统托盘 & 快速模式切换)"]
        FB["FloatTranslateButton (无焦点胶囊与方向菜单)"]
        RC["FloatingResultCard (完整原文+译文悬浮卡片)"]
        MP["MainInputPanel (可缩放/全屏主面板 · 含英语对话入口)"]
        CW["EnglishChatWindow (独立可缩放纯英语对话窗)"]
        Drawer["AnalysisDrawer (句法图 + 长难句拆解 + 地道习语)"]
        LP["OfflineLookupPopup (五栏词典卡片 + 单词朗读)"]
        SD["SettingsDialog (设置窗口 + 语音试听)"]
        CFG["ConfigManager (config.json)"]
    end

    subgraph Workers["QThread 异步工作线程"]
        WClip["SelectionCaptureWorker (点击译时按需无损取词)"]
        WTrans["TranslationWorker (三引擎流式翻译 / 气泡译文 / 草稿中译英)"]
        WChat["ChatWorker (纯英语多轮对话 & 防漏中文校对)"]
        WSeg["PhraseSegmentationWorker (英文词组下划线切分)"]
        WAnal["AnalysisWorker (Phase 1 本地 spaCy + Phase 2 AI 拆解)"]
        WLook["OfflineLookupWorker (单词/词组离线释义)"]
        WTTS["TTSPlayer / _TTSSynthesisWorker (Kokoro 离线朗读)"]
    end

    subgraph Engines["本地与云端后端引擎"]
        Cloud["在线 AI (OpenAI 兼容 API)"]
        Ollama["方案 B: 本地 Ollama (localhost:11434)"]
        Argos["方案 A: 本地 Argos Translate (懒加载)"]
        SpaCy["本地 spaCy (en_core_web_md 依存句法树)"]
        Kokoro["本地 Kokoro-82M ONNX (离线美语 TTS)"]
    end

    Mouse -->|"mouse_pressed / selection_drag_released"| Ctrl
    Hotkey -->|"Alt+Space"| Ctrl
    Tray -->|"点击 / 模式切换 / 设置"| Ctrl

    Ctrl --> WClip
    WClip <--> Win32
    WClip -->|"text_captured"| Ctrl
    Ctrl --> FB
    FB -->|"auto / zh_to_en / en_to_zh"| Ctrl

    Ctrl --> WTrans
    WTrans --> Cloud
    WTrans --> Ollama
    WTrans --> Argos
    WTrans -->|"流式 Token / 纯 LLM 校对"| RC
    WTrans -->|"流式 Token / 纯 LLM 校对"| MP
    WTrans -->|"气泡中文译文 / 输入框中→英"| CW

    Ctrl --> WChat
    WChat --> Cloud
    WChat --> Ollama
    WChat -->|"纯英语流式回复"| CW

    Ctrl --> WSeg
    WSeg --> SpaCy
    WSeg -->|"TextSpan 下划线 (自动锚定英文侧)"| RC
    WSeg -->|"TextSpan 下划线 (自动锚定英文侧)"| MP
    WSeg -->|"TextSpan 下划线 (对话气泡)"| CW

    Ctrl --> WAnal
    WAnal -->|"Phase 1 (~15ms 秒出)"| SpaCy
    WAnal -->|"Phase 2 (长难句+习语)"| Cloud
    WAnal -->|"Phase 2 (长难句+习语)"| Ollama
    WAnal --> Drawer

    Ctrl --> WLook
    WLook -->|"五栏词典流式释义"| LP

    Ctrl --> WTTS
    WTTS --> Kokoro
    WTTS -->|"双槽轮换 WAV 异步播放"| RC
    WTTS -->|"双槽轮换 WAV 异步播放"| MP
    WTTS -->|"双槽轮换 WAV 异步播放"| CW
    WTTS -->|"双槽轮换 WAV 异步播放"| LP

    Ctrl <--> CFG
    SD --> WTTS
```

---

## 三、核心机制流程

### 1. 零干扰按需取词与终端/截图避让时序

```mermaid
sequenceDiagram
    actor User as 用户 (任意外部软件)
    participant Mouse as GlobalMouseMonitor
    participant Ctrl as AppController
    participant Btn as FloatTranslateButton
    participant Clip as SelectionCaptureWorker
    participant Card as FloatingResultCard

    User->>Mouse: 左键按下并拖拽松开
    Mouse->>Ctrl: 发射 mouse_pressed
    Note over Ctrl: 同时检测前景窗口与鼠标指针下方窗口:<br/>若为截图工具 / CMD / PowerShell / Windows Terminal /<br/>WSL / Ubuntu / 桌面 / 任务栏 / 自家窗口(含对话窗)，立即标记跳过
    Mouse->>Ctrl: 发射 selection_drag_released (位移 >= 10px)
    alt 拖拽命中排除白名单、标题栏/滚动条或自家窗口
        Note over Ctrl: 直接忽略，绝不弹出胶囊
    else 正常外部软件划词 (含浏览器、文档、IDE)
        Note over Ctrl: 松开鼠标零按键、零剪贴板操作，绝不干扰原生选区与 Ctrl+C
        Ctrl->>Btn: 鼠标右下方弹出 [译 | >] (WS_EX_NOACTIVATE + WM_MOUSEACTIVATE 拦截)
        alt 用户仅做普通复制或点击其他区域
            Btn->>Btn: 自动隐藏，全程零副作用
        else 用户点击 "译" 或点 ">" 选 "中译英 / 英译中"
            Btn->>Ctrl: 隐藏胶囊并触发按需取词
            Ctrl->>Clip: 启动后台提取线程
            Note over Clip: 1. 检测前景进程是否受管理员权限 (UIPI) 隔离<br/>2. Win32 只读快照 (文本 + CF_DIB 图片 + 文件)<br/>3. 发送 Ctrl+VK_C 并自适应轮询剪贴板序列号 (最高 260ms)<br/>4. 读取选中文本后无损还原原剪贴板快照
            Clip-->>Ctrl: 返回选中文本 (或 UIPI 权限提示)
            Ctrl->>Card: 弹出含完整原文与译文的悬浮卡片并流式翻译
        end
    end
```

---

### 2. 独立纯英语 AI 对话窗口与能力复用流

- **入口隔离与独立生命周期**：仅 `MainInputPanel` 顶部标题栏发出 `chat_requested`，由 `AppController.open_chat_window()` 懒创建无父窗口的独立 `EnglishChatWindow`。窗口注册进 `_is_point_in_own_window()` 防止窗内划词触发全局悬浮胶囊；点击窗口外区域或按 `Esc` 不关闭，点击 `×` 仅 `hide()` 保留内存会话，仅在 `AppController.quit_app()` 调用 `prepare_for_app_exit()` 时清空历史并销毁。
- **双模式与能力复用**：欢迎页提供「模型主动选题开聊（`ChatWorker(initiate_topic=True)`）」与「用户直接开聊」两路入口。对话区每个气泡内嵌自适应高度的 `AutoHeightSelectableEdit`，复用 `PhraseSegmentationWorker`（下划线标注）、`OfflineLookupWorker`（单击五栏查词）、`TranslationWorker`（气泡内一键流式 `en_to_zh` 翻译与输入框草稿 `zh_to_en` 转换）、`AnalysisWorker`（窗口底部可拖拽分隔的 `AnalysisDrawer`）与 `TTSPlayer`（按 `chat_bubble_<id>` / `chat_analysis` 隔离同步播放状态）。

---

### 3. 三引擎路由与「英文定向」混合解析闭环

项目坚持 **「解析与朗读只针对英文」** 原则：中译英时所有下划线、点击查词、句段结构标注与朗读自动绑定在**译文（英文）框**；英译中时自动绑定在**原文（英文）框**。

```mermaid
flowchart LR
    Input["输入或划选文本"] --> Dir{"方向判定"}
    Dir -->|"点击 > 手动指定"| Force["锁定中译英 / 英译中"]
    Dir -->|"直接点击翻译"| Auto["Python 统计汉字数 vs 英文词数"]
    Force --> Wrap["包裹 source_text 防复读提示词"]
    Auto --> Wrap

    Wrap --> Mode{"当前翻译模式"}
    Mode -->|"在线 AI"| Online["云端大模型 (stream=True)"]
    Online -->|"失效且开启自动降级"| LocalLLM
    Online -->|"成功"| Anchor["自动识别英文侧 (中译英=译文, 英译中=原文)"]

    Mode -->|"方案 B: Ollama"| LocalLLM["本地 Ollama (stream=True + 纯 LLM 漏中文整句校对)"]
    LocalLLM --> Anchor

    Mode -->|"方案 A: Argos"| LocalNMT["懒加载 Argos 离线机翻 (已屏蔽 Stanza 联网)"]
    LocalNMT --> Anchor

    Anchor --> Seg["词组/单词下划线标注 (LLM 或方案 A 本地 spaCy)"]
    Seg --> Lookup["单击下划线 -> 五栏离线词典小卡 + 🔊 朗读"]

    Anchor --> Speak["🔊 Kokoro-82M 纯离线美语朗读 (LRU 缓存)"]

    Anchor --> Anal["点击 句段解析 / 划选英文长句"]
    Anal --> P1["Phase 1: 本地 spaCy 毫秒级秒出彩色下划线句法图 (所有模式可用)"]
    P1 --> P2{"当前模式是否含大模型?"}
    P2 -->|"在线 AI / Ollama"| AIEnrich["Phase 2: 结合 spaCy 嵌套线索生成 🧩长难句深度拆解 + 💡地道习语"]
    P2 -->|"方案 A (Argos)"| OnlySyntax["仅展示本地句法结构图，不调用大模型"]
```

---

## 四、关键工程细节备忘

- **Qt6 Windows 11 浅色主题与防黑块**：`apply_light_app_theme()` 强制使用 `Fusion` 风格、浅色 `QPalette` 与全局 `QToolTip` 样式；所有 `QComboBox` 挂载显式 `QListView`；滚动容器样式严格按 `objectName` 限定作用域，防止 `background: transparent` 级联渗透到 `QToolTip` 导致黑块。
- **单实例与 Conda DLL 挂载**：`main.py` 在脱离终端通过 `pythonw.exe` 启动时自动把 `Library/bin` 加入 `os.add_dll_directory()`，并通过 `QLocalServer` 保证全局单实例运行（重复启动时自动唤醒已有主面板）。
- **倒装疑问句句法拆分**：`SpacySyntaxParser._extract_clause()` 按 token 实际连续性把动词组切分为多个连续区间，确保 `Does [this] mean`、`Would [subject] fix` 等疑问倒装句中的助动词不会吞并中间的主语成分。
- **Argos 真离线补丁**：`offline_engine.py` 对 `StanzaSentencizer` 注入 `download_method=None`，并对短文本（`≤80` 字符）直接走纯 Python 分句，彻底阻断其访问 `raw.githubusercontent.com`。
- **Windows 异步 WAV 播放**：Python `winsound` 不允许 `SND_MEMORY | SND_ASYNC` 同时使用，`TTSPlayer` 通过系统临时目录双槽轮换 WAV 文件配合 `SND_FILENAME | SND_ASYNC` 实现不卡 UI、切换无文件锁、随时秒停与退出自动清理。
- **独立对话气泡层次绘制与 QSS 隔离**：`ChatMessageBubble.paintEvent()` 直接使用 `QPainter` 绘制蓝/绿外层斜向渐变，并围绕无边框文本区叠加多层半透明白色羽化柔光，实现「纯白阅读区 → 向外边框渐深」的舒适层次；消息行包装容器严格限定为 `QWidget#ChatRowWrap { background: transparent; }`，避免透明样式向下级联覆盖角色白底胶囊与操作按钮。`SelectableOutputEdit` 通过 `set_span_block_background(None)` 关闭聊天气泡内的灰蓝段落底色，防止下划线渲染覆盖气泡配色。
- **共享离线 ASR 双路径架构（免 PyTorch）**：`app/asr_engine.py` 采用线程安全懒加载单例 `SharedASREngine`（`faster-whisper` CTranslate2 + `Silero VAD v6` ONNX + `PyAudioWPatch`），一库同时支撑 **路径 A（`LiveTranscriptionSession`：WASAPI Loopback 视频音频与麦克风实时流式转写，带 256ms 前摇与背压保护）** 和 **路径 B（`MicUtteranceRecorder`：对话窗/主面板点按录完一整句，录音前自动停止 Kokoro 朗读防回声，经 VAD 裁首尾静音后高精度识别填回输入框）**。转写窗采用单文本流 `ContinuousTranscriptEdit`（自动做边界重词去重与句中衔接，仅长停顿且前句闭合时才换行分段，划选期间自动暂缓重绘防抖动）；新增定稿片段增量走本地 `spaCy` 挂单词/词组下划线供单击查词，拖选文本直接透传给悬浮 `[译 | >]` 按钮零剪贴板触发翻译与句段解析。
