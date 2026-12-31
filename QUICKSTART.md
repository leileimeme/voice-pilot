# 3 分钟快速上手（Windows）

```bash
git clone https://github.com/leileimeme/voice-pilot.git
cd voice-pilot
pip install -r requirements.txt

python live.py --bench    # 不用麦克风：先看基准（含回声/流式/切句）
python live.py --live     # 接麦克风：喊 Hey Buddy 开始
```

- 没配模型 key？在 `config/local.toml` 里写 `[llm] api_key = "sk-..."`；不写会尝试读 `~/.workbuddy/models.json`。
- 想换音色：看 `docs/VOICE.md`（`tts_cache/voices_demo/` 有 6 个试听 mp3）。
- 接 ESP8266 板子：`esp32/README.md`（急停键/状态灯/唤醒键）。
- 常见问题：`docs/STARTUP.md`。

只测一句：

```bash
python live.py --once "打开记事本"
python live.py --once "下载何同学的最新视频"
```
