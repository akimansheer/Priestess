# M3-02.1 转写对照样本

使用 [m3-02-v1 样本表](./m3-02-v1.json) 与工作区 `data/m3-02-1/v1/` 的 WAV 文件。样本表记录文件名、时长、帧数、参考文本、预期专名、分类、来源和 SHA-256。两个转写引擎读取同一份已校验的文件。更换录音或增补正式语料时，另建样本表版本，并对新语料重跑两个引擎。

| 类别 | 文件 | 核对重点 |
| --- | --- | --- |
| 普通短句 | `short-01`、`short-02` | 问候和设备指令 |
| 专名 | `name-01`、`name-02` | 普瑞赛斯、星禾 |
| 近音词 | `near-01`、`near-02` | 普瑞赛诗、普雷赛斯是否被转成普瑞赛斯 |
| 长句 | `long-01`、`long-02` | 多分句、专名和复合指令 |
| 背景噪声 | `noise-01` | 与 `name-01` 配对，固定随机种子混入 10 dB 信噪比的合成噪声 |
| 静音 | `silence-01` | 3 秒全零 PCM |

v1 的语音由本机 Microsoft Huihui Desktop 合成。噪声是合成白噪声，静音使用全零数据。v1 用于同输入的流程复现和基线对照。真实口音、目标手机录音和实际房间噪声的表现需要真人语料补验。音频文件保存在本地，跨机复验时复制同一份 WAV 并校验哈希。[Microsoft WAV 输出接口](https://learn.microsoft.com/en-us/dotnet/api/system.speech.synthesis.speechsynthesizer.setoutputtowavefile)

## 校验与计分

在仓库根目录运行 `python tools/asr_samples/validate.py`，校验六类覆盖、WAV 格式、帧数、时长、SHA-256、静音数据及噪声配对。格式统一为单声道 16 kHz、16 位 PCM。

M3-02.2 保留模型原文和归一文本。参考文本和模型输出都使用 `normalize()`，执行 Unicode NFKC、大小写折叠及标点和空白移除。保留数字和简繁差异，专名按归一结果精确匹配。

- 非空参考样本计算字符错误率，即字符编辑距离除以归一后参考字符数。整体值使用编辑距离之和除以参考字符数之和。噪声与干净样本单列可比结果。
- 专名按预期词及出现次数计，近音样本另记是否误转成「普瑞赛斯」。归一后保持原词差异。
- 静音不计入字符错误率。空白或仅含标点的输出记为空结果，其他文本记为误识别；引擎异常单独记录。

## 运行 Windows CPU 对照

在独立 Python 3.11 环境安装 `funasr-onnx==0.4.11`、`sherpa-onnx==2.0.3` 和 `psutil`。将 FunASR 的 `model_quant.onnx`、`am.mvn`、`config.yaml`、`tokens.json` 放在同一目录，并从原版模型仓库取得 `chn_jpn_yue_eng_ko_spectok.bpe.model` 放入该目录。将 sherpa-onnx 的 `model.int8.onnx` 和 `tokens.txt` 放在另一目录。[FunASR ONNX 模型](https://www.modelscope.cn/models/iic/SenseVoiceSmall-onnx) · [原版模型词表](https://www.modelscope.cn/models/iic/SenseVoiceSmall) · [sherpa-onnx 模型](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17)

在仓库根目录使用隔离环境的 Python 依次执行。以下命令假定文件位于本次测试的本地目录。

```powershell
$python = '.\data\m3-02-2\run-venv\Scripts\python.exe'
$env:OMP_NUM_THREADS = '4'
$env:OPENBLAS_NUM_THREADS = '1'
$env:MKL_NUM_THREADS = '1'
& $python tools/asr_samples/benchmark.py funasr data/m3-02-2/funasr data/m3-02-2/funasr.json
& $python tools/asr_samples/benchmark.py sherpa data/m3-02-2/sherpa data/m3-02-2/sherpa.json
```

引擎均设置普通话、CPU 四线程、单样本推理及逆文本归一。模型加载耗时含引擎导入和初始化，首次推理单计，随后每段运行三次。逐次记录原始输出、归一文本与错误数，计分前去除引擎控制标签。热运行延迟按 30 次推理统计中位数及最近秩 P95，内存记录模型加载后与进程峰值工作集，CPU 峰值为 100 毫秒采样值，单个逻辑核心满载记为 100%。

## M3-02.2 Windows 实测

2026-11-25 在 Windows 构建 26200、Intel Core i7-13650HX、Python 3.11.9 上，使用同一份 `m3-02-v1` 语料依次运行两个引擎。NumPy 1.26.4，FunASR 的 ONNX Runtime 1.32.0，sherpa-onnx 使用同版本的 `sherpa-onnx-core`。两边均为 CPU 四线程，直接输入同一段 PCM，无 VAD 或热词修正。首轮模型加载记录进程启动后的初始化，系统文件缓存状态未控制。

| 指标 | FunASR ONNX 0.4.11 | sherpa-onnx 2.0.3 |
| --- | ---: | ---: |
| 模型加载 | 1,510 ms | 1,019 ms |
| 首次短句推理 | 113 ms | 105 ms |
| 热运行中位数 / P95 | 142 / 577 ms | 138 / 537 ms |
| 加载后 / 峰值工作集 | 363.9 / 411.9 MiB | 342.9 / 398.0 MiB |
| 峰值 CPU（每逻辑核心 100%） | 448.8% | 453.6% |
| 3 轮字符错误率 | 2.23%、1.68%、2.23% | 1.68%、1.68%、1.68% |
| 专名命中 | 每轮 4/6 | 每轮 4/6 |
| 近音词误转为「普瑞赛斯」 | 每轮 0/2 | 每轮 0/2 |
| 静音误识别 | 3/3 输出「我」 | 3/3 输出「我」 |
| 推理异常 | 0/30 | 0/30 |

### 逐样本结果

耗时为同一文件三次热推理的中位数，编辑数以三轮顺序列出。

| 样本 | FunASR 耗时 / 编辑数 | sherpa-onnx 耗时 / 编辑数 | 转写差异 |
| --- | --- | --- | --- |
| short-01 | 106.7 ms / 0、0、0 | 103.0 ms / 0、0、0 | 均匹配 |
| short-02 | 94.9 ms / 0、0、0 | 88.4 ms / 0、0、0 | 均匹配 |
| name-01 | 143.0 ms / 0、0、0 | 152.3 ms / 0、0、0 | 均匹配 |
| name-02 | 170.4 ms / 1、1、1 | 174.4 ms / 1、1、1 | 均将「星禾」转为「星河」 |
| near-01 | 156.1 ms / 1、1、1 | 130.3 ms / 1、1、1 | 均将「普瑞赛诗」转为「普瑞赛师」 |
| near-02 | 126.8 ms / 1、0、1 | 115.9 ms / 0、0、0 | FunASR 两轮将「普雷赛斯」转为「普雷塞斯」 |
| long-01 | 439.6 ms / 0、0、0 | 416.4 ms / 0、0、0 | 均匹配 |
| long-02 | 576.6 ms / 1、1、1 | 536.8 ms / 1、1、1 | 均将「星禾」转为「星河」 |
| noise-01 | 142.0 ms / 0、0、0 | 140.3 ms / 0、0、0 | 均与干净对照匹配 |
| silence-01 | 116.5 ms / 单列 | 110.2 ms / 单列 | 均输出「我」 |

**首版选择 sherpa-onnx 2.0.3。** 同一批样本的专名命中相同。sherpa-onnx 的错字数在三轮中一致，加载后工作集少约 21 MiB，Windows 模型目录只需权重和词表。FunASR 可保留为对照。两边都把数字静音识别成文字，M3-03 要验证空白录音在进入会话前被拦截。真人录音、实际背景噪声和更多专名仍需补验。

原始逐次输出和运行时版本保存在 `data/m3-02-2/funasr.json`、`sherpa.json` 和 `environment.txt`。本次权重 SHA-256 如下。

- FunASR `model_quant.onnx` 为 `21dc965f689a78d1604717bf561e40d5a236087c85a95584567835750549e822`。
- sherpa-onnx `model.int8.onnx` 为 `c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51`。
