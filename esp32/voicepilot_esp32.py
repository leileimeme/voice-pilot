# VoicePilot board firmware for ESP8266 (NodeMCU) + MicroPython.
# Pure ASCII source only: MicroPython ESP8266 cannot import files with non-ASCII.
#
# Pins (NodeMCU):
#   FLASH key = GPIO0  (active low)  -> toggles: "stop" when active, "wake" when muted
#   wake key  = GPIO14 (active low, external pull-up, optional) -> sends "wake"
#   LED       = GPIO2  (active low, onboard)
#
# Protocol (plain text lines, 115200 baud):
#   board -> PC : "vp ready" | "pong" | "stop" | "wake"
#   PC -> board : "S idle|listen|think|act|mute|err" | "ping" | "state?" | "repl"
#   bench only  : "simstop" | "simwake" (loop the key events back for testing)
#   "repl" writes marker file vp_repl and resets; boot.py then restores the REPL.

import os
import time
from machine import UART, Pin, reset

u = UART(0, baudrate=115200)
led = Pin(2, Pin.OUT)
key_stop = Pin(0, Pin.IN, Pin.PULL_UP)
key_wake = Pin(14, Pin.IN, Pin.PULL_UP)

SLEEP_MS = 20
DEBOUNCE_MS = 30

# state -> (on_ms, off_ms); off = (0, 0) steady on, (0, 1) steady off
BLINK = {
    "idle":   (60, 900),
    "listen": (0, 0),
    "think":  (420, 420),
    "act":    (80, 80),
    "mute":   (0, 1),
    "err":    (120, 120),
}
state = "idle"
led_now = 1
rx = b""
stop_down = False
wake_down = False
stop_at = 0
wake_at = 0

def set_led(v):
    global led_now
    if v != led_now:
        led_now = v
        try:
            led.value(1 if v == 0 else 0)
        except Exception:
            pass

def tick_led():
    on_ms, off_ms = BLINK.get(state, BLINK["idle"])
    if off_ms == 0:
        set_led(0)
    elif on_ms == 0:
        set_led(1)
    else:
        set_led(0 if (time.ticks_ms() % (on_ms + off_ms)) < on_ms else 1)

def write(b):
    try:
        u.write(b)
    except Exception:
        pass

def flash_state():
    """One short blink of the onboard LED (ack for a key press)."""
    try:
        led.value(0)
        time.sleep_ms(30)
        led.value(1)
    except Exception:
        pass

def handle_line(line):
    global state
    line = line.strip()
    if not line:
        return
    if line == "ping":
        write(b"pong\n")
    elif line.startswith("S "):
        s = line[2:].strip()
        if s in BLINK:
            state = s
    elif line == "state?":
        write(("S " + state + "\n").encode())
    elif line == "simstop":
        write(b"stop\n")
    elif line == "simwake":
        write(b"wake\n")
    elif line == "repl":
        try:
            f = open("vp_repl", "w")
            f.write("1")
            f.close()
        except Exception:
            pass
        reset()

def poll_rx():
    global rx
    n = u.any()
    if not n:
        return
    d = u.read(n)
    if not d:
        return
    rx += d
    while b"\n" in rx:
        line, rx = rx.split(b"\n", 1)
        try:
            handle_line(line.decode())
        except Exception:
            pass

def poll_keys():
    global stop_down, wake_down, stop_at, wake_at
    t = time.ticks_ms()
    if key_stop.value() == 0:
        if not stop_down and time.ticks_diff(t, stop_at) > DEBOUNCE_MS:
            stop_down = True
            stop_at = t
            if state == "mute":
                # Same key toggles: muted -> wake up again
                write(b"wake\n")
            else:
                write(b"stop\n")
            flash_state()
    else:
        stop_down = False
    if key_wake.value() == 0:
        if not wake_down and time.ticks_diff(t, wake_at) > DEBOUNCE_MS:
            wake_down = True
            wake_at = t
            write(b"wake\n")
            flash_state()
    else:
        wake_down = False

write(b"vp ready\n")
while True:
    poll_rx()
    poll_keys()
    tick_led()
    time.sleep_ms(SLEEP_MS)
