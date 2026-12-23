将 faster-whisper (CTranslate2) 英文离线语音转写模型放置在对应子目录中，例如：

  models/asr/
  ├── base.en/          # CPU 轻量推荐（约 145 MB）：含 config.json, model.bin, tokenizer.json, vocabulary.txt
  └── small.en/         # CUDA 独显或高精度推荐（约 460 MB）

说明：
- 首次点击「🎧 音频转写」或对话窗「🎤 语音输入」时，若本地目录尚无模型文件，程序会优先通过 ModelScope 国内高速源（失败后自动回退 hf-mirror / HuggingFace 官方源）自动下载到本目录。
- 已下载后全程 100% 离线运行，不消耗任何在线 API 费用，也不依赖 PyTorch。
- 官方开源项目（MIT 协议）：https://github.com/SYSTRAN/faster-whisper
