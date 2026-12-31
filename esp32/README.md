# 硬件（可选）：ESP8266 开发板当 VoicePilot 的物理外设

> 注意：手上这块板子**不是 ESP32**，是 **ESP8266EX**（NodeMCU 风格，CH340 USB 串口，4MB flash）。
> 下面的步骤都按 ESP8266 写。

## 它给 VoicePilot 带来什么

| 优先级 | 功能 | 引脚 | 说明 |
|---|---|---|---|
| P0 | **急停/启动一键切换** | 板载 FLASH 键 = GPIO0（按下为低） | 干活时按 → 立刻停播 + 静默 + 取消下载；**静音时再按一下 → 重新启动监听**（板子会自己判断） |
| P1 | **状态灯** | 板载 LED = GPIO2（低电平亮） | 按主程序状态闪：idle 慢闪 / listen 常亮 / think 0.42s 闪 / act 快闪 / mute 灭 / err 快闪 |
| P2 | **唤醒键（可选）** | GPIO14（外接按钮，按下接地） | 按下 → 串口发 `wake` → 主程序进入监听窗口（免喊 Hey Buddy） |

板子不在、驱动没装、COM 口打不开 → 主程序自动跳过，**不影响语音功能**。

## 接线

- USB 线连电脑即可（CH340 虚拟串口，本机是 COM9；换了 USB 口端口号可能变，改 `config/local.toml` 的 `[esp32] port`）
- **只用手上的两颗键就够了**：FLASH 键 = 急停/启动切换键；RST 键是硬件复位（按下板子重启，**不要拿来当功能键**）。
- 想再加一个独立唤醒键（可选）：按钮一端接 **D5（GPIO14）**，另一端接 **GND**
- 不要接 3.3V/5V 到 GPIO 上

## 协议（纯文本行，115200 波特）

| 方向 | 内容 | 含义 |
|---|---|---|
| 板 → PC | `vp ready` | 固件启动完成 |
| 板 → PC | `pong` | 回应 ping |
| 板 → PC | `stop` | FLASH 键（干活时按）→ 急停/静音 |
| 板 → PC | `wake` | FLASH 键（静音时按）或外接唤醒键 → 启动/唤醒 |
| PC → 板 | `S idle` / `S listen` / `S think` / `S act` / `S mute` / `S err` | 切换状态灯 |
| PC → 板 | `ping` | 探测 |
| PC → 板 | `state?` | 问当前状态，板回 `S <state>` |
| PC → 板 | `repl` | 让板子重启回 REPL（维护用，写 `vp_repl` 标记后复位） |
| 仅测试 | `simstop` / `simwake` | 板子把 stop/wake 自己发回来（没有手指也能测事件链路） |

## 三步装好

前提：Python 环境有 `pyserial` 和 `esptool`（`pip install pyserial esptool`）。

### 1) 刷 MicroPython 固件（只需一次）

下载 ESP8266_GENERIC 固件（v1.23.0，633,048 字节），然后：

```bash
python -m esptool --port COM9 erase_flash
python -m esptool --port COM9 --after hard_reset write_flash --flash_size=detect 0 ESP8266_GENERIC-*.bin
```

> 必须先 `erase_flash`，否则 115200 会一直出乱码。刷完等 2 秒，串口 115200 敲回车应出现 `>>>`。

### 2) 上传 VoicePilot 固件

```bash
python esp32/flash_firmware.py COM9 --name boot.py --src esp32/boot.py --keep
python esp32/flash_firmware.py COM9 --name main.py --src esp32/voicepilot_esp32.py
```

第二条会写完自动软复位，板子开始跑固件（串口会先出一串 74880 的 ROM 启动乱码，然后 `vp ready`）。

`boot.py` 会把 REPL 从 UART0 上摘掉（`os.dupterm(None, 1)`），否则 REPL 会抢串口、固件读不到字节。
`main.py` 是纯 ASCII 写的（MicroPython ESP8266 不能 import 含中文的源文件）。

### 3) 验证

```bash
# 不用启动语音主程序，先看硬件桥能不能通
python vp_esp32.py
```

应看到 `[esp32] connected COM9 @ 115200`，之后每 1.5 秒切一次灯（板载 LED 闪法会变）。
按一下板上的 FLASH 键，终端应打印 `[esp32] 急停键 → 停播+静默`；再按一下应打印 `[hw] 唤醒键 → 启动监听`（同一颗键，按状态自动切换）。

再启动语音主程序：

```bash
python live.py --live     # 或双击 start-voice.bat
```

- 启动时打印 `[esp32] connected COM9 @ 115200`
- 说一句 → 灯从「待机慢闪」变「监听常亮」→「思考慢闪」→「执行快闪」→「监听常亮」
- 播报时说「安静」→ 立刻停止（软件打断，和 FLASH 键等效）

## 维护：怎么把 REPL 拿回来

固件跑起来后 REPL 被摘掉了，`>>>` 不出现。两种办法：

1. **软恢复（推荐）**：用任意串口工具 115200 发一行 `repl`（带换行）。固件写标记文件 `vp_repl` 并复位；`boot.py` 看到标记就保留 REPL 并删掉标记。下次再复位又回到固件。
2. **硬恢复**：`python -m esptool --port COM9 --after hard_reset flash_id` 复位后立刻（1 秒内）用 115200 敲 `Ctrl+C` 进 REPL——时机不好抓，**优先用第 1 种**。

## 串口打不开 / 找不着端口

| 症状 | 原因 | 处理 |
|---|---|---|
| 设备管理器里 CH340 黄色感叹号 | 驱动装失败（CM_PROB_FAILED_ADD） | 重新装 CH340 驱动；本机是靠改注册表 `PortName=COM9`（避开蓝牙占用的 COM3/COM4）再 `pnputil /restart-device` 修好的 |
| `[esp32] 没找到 CH340 串口` | 端口没识别 | 看设备管理器端口号，在 `config/local.toml` 写 `[esp32] port = "COMx"` |
| 打开 COM 口报拒绝访问 | 被别的软件占用 | 关掉串口助手/Arduino IDE 的串口监视器 |
| 刷完固件 115200 全是乱码 | 没擦除就写、或 flash 参数不对 | 重新 `erase_flash` 再 `write_flash --flash_size=detect 0` |
| 115200 打开无响应 | 板子还在跑旧固件/没复位 | `python -m esptool --port COM9 --after hard_reset flash_id` 硬复位 |

## 已知限制

- 只做了「板子当 PC 的外设」：急停、状态灯、唤醒键。**不做**外置麦克风采集（P3，性价比低）。
- 唤醒键只是 PC 端监听窗口的辅助输入，不能在没有 PC 麦克风时单独唤醒。
- 状态灯刷新是「状态变化才发一行」，不会刷屏。
