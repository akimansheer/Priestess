# M3-06.1 本地关键词验证

目标词「普瑞赛斯」。本轮在小米 23127PN0CC（Android API 36，arm64）比较 WeNetSpeech 中文模型和中英双语模型。使用 USB 传入公开模型与合成样本，在手机本地运行 CPU 推理。每轮开始和结束均核对飞行模式已开、Wi-Fi 和移动数据已关、无默认网络。

## 固定参数

| 项目 | 配置 |
| --- | --- |
| 运行时 | sherpa-onnx v2.0.3 Android aarch64 Termux shared，使用 Termux `libc++` 30 的 `libc++_shared.so` |
| 优先候选 | `sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01`，`epoch-12-avg-2-chunk-16-left-64` 的 INT8 encoder、decoder、joiner |
| 对照候选 | `sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20`，`epoch-13-avg-2-chunk-16-left-64` 的 INT8 encoder、joiner 与 FP32 decoder |
| 检测 | 16 kHz 特征输入、80 维、CPU 2 线程、最多 4 条活跃路径、1 个尾随 blank、score 1.0、threshold 0.25 |
| 关键词文件 | UTF-8、无 BOM，单行 `p ǔ r uì s ài s ī @PRIESTESS` |

[sherpa-onnx v2.0.3](https://github.com/k2-fsa/sherpa-onnx/releases/tag/v2.0.3) · [官方 KWS 模型](https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html) · [Termux libc++](https://github.com/termux/termux-packages/blob/master/packages/libc%2B%2B/build.sh)

WeNetSpeech 验收用文件的 SHA-256 如下。三个权重文件使用参数表中的相同后缀。

| 文件 | SHA-256 |
| --- | --- |
| encoder INT8 | `dd784973fc9d2fabb3b800d6dcd20fc3b0ca84f8e2415afe54b032878e447f4d` |
| decoder INT8 | `ed83454004d5bd16d831eaf00adcd181ed7734886aab6ef440f3ffa5aa3cfe3b` |
| joiner INT8 | `f79760052b87239e325f0567c752ad3130b30d92effb847d4307743c20c59a24` |
| tokens.txt | `72316508d9119696145abc6f1f8cdc46287535c34e5ce7e595f845cb1499cf2e` |

## 复跑

1. 在手机的 `/data/local/tmp/priestess-m3061/` 放入可执行的 `sherpa-onnx-keyword-spotter`、运行时共享库、`libc++_shared.so`、`keywords.txt`。把两套权重与各自的 `tokens.txt` 放入 `wenet/` 和 `bilingual/`。
2. 把 M3-02.1 既有样本放入 `samples/v1/`，M3-02.3 的两种音色各四段 WAV 放入 `samples/voices/`。`background-dialogue.wav` 用 `Serena-greeting.wav`、`Cherry-command.wav` 依次拼接，每段后加 0.25 秒静音，原有 24 kHz 单声道 PCM16 格式不变。
3. 通过 USB ADB 连接后，让手机进入飞行模式并关闭 Wi-Fi、移动数据。脚本会检查离线状态并在不符合时中止。将命令中的 `SERIAL` 替换为当前设备序列号。测试后恢复原网络设置。

```powershell
python tools/kws_probe.py --serial SERIAL --model wenet --output data/m3-06-1/wenet-offline.json
python tools/kws_probe.py --serial SERIAL --model bilingual --output data/m3-06-1/bilingual-offline.json
```

扬声器回采使用 [Android 真机测试](../android/app/src/androidTest/java/local/priestess/app/KeywordSpeakerProbeTest.kt)。将 `Serena-names.wav`、`Cherry-names.wav`、`Serena-greeting.wav`、`Cherry-command.wav` 放入调试包私有目录 `files/m3061/input/`。以 `keywordSpeakerProbe=1` 运行测试，通过实际路由和非零峰值确认手机内置扬声器与麦克风均在工作。将 `files/m3061/output/` 的四段 WAV 在手机内部复制到 `samples/loopback/`，给上面的命令加 `--speaker-loopback`，用单独的 JSON 路径保存结果。回采 WAV 从手机临时目录清理，只保留峰值和检测计数。

原始输入与完整检测结果位于工作区 `data/m3-06-1/`。基线为固定合成语料，扬声器组为同一台手机实际播音和回采，真人口音、不同距离及持续监听的误触发率尚待后续真机验证。[M3-02 样本表](./asr_samples/m3-02-v1.json) · [已有 TTS 试听记录](./tts_probe.md)
