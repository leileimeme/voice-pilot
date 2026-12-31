# 本地离线语音（SenseVoiceSmall + sherpa-onnx）

不联网、不用 API Key，在这台 Windows 上把说的话转成文字。

## 为什么用它

- **离线**：模型下到本地，断网也能识别
- **快**：5 秒语音，CPU 约 0.2–2 秒出结果
- **轻**：装的是 `sherpa-onnx`（onnx 运行时），不用装 PyTorch，省几个 G 硬盘
- **中文准**：SenseVoiceSmall 官方测试音频实测「开饭时间早上9点至下午5点。」一次对

## 已装好的环境

- Python：`C:/Users/Administrator/.workbuddy/binaries/python/envs/default/Scripts/python.exe`
- 依赖：`sherpa-onnx`、`numpy`、`sounddevice`
- 模型：`models/sense-voice/model.int8.onnx`（约 240MB）+ `tokens.txt`

换电脑时按下面步骤重装：

```bash
pip install -i https://mirrors.aliyun.com/pypi/simple sherpa-onnx numpy sounddevice
# 模型从魔搭下载（国内快）
curl -L -o model.int8.onnx "https://www.modelscope.cn/models/poloniumrock/SenseVoiceSmallOnnx/resolve/master/model.int8.onnx"
curl -L -o tokens.txt "https://www.modelscope.cn/models/poloniumrock/SenseVoiceSmallOnnx/resolve/master/tokens.txt"
```

## 怎么用

### 1. 实时监听（推荐）

```bash
python voice_loop.py --list          # 先看麦克风设备编号
python voice_loop.py                 # 默认设备，自动听、自动分段、自动识别
python voice_loop.py --device 1      # 指定麦克风
```

说一句，停一下，它自动识别并把结果追加到 `transcripts.jsonl`：

```json
{"ts": "2026-12-31 22:15:03", "text": "打开记事本写个待办"}
```

### 2. 按回车录一段

```bash
python listen.py              # 回车开始、回车结束
python listen.py --once 5     # 直接录 5 秒
```

### 3. 识别已有 WAV

```bash
python listen.py --file some.wav
```

## 参数

- 灵敏度：`--threshold 0.012`（默认）。环境吵就调高到 0.02；说话小声调低到 0.008。
- 分段逻辑：连续 3 帧（90ms）超过阈值开始录；连续 22 帧（660ms）静音结束一段。

## 已知限制

- 一次只说一件事，说完停顿 0.6 秒以上再接下句（分段靠静音判断）
- 不支持多说话人分离
- 方言只支持粤语（SenseVoiceSmall 支持中英日韩粤）
