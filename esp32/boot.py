# VoicePilot boot.py (ESP8266 / MicroPython)
# Detaches the REPL from UART0 so main.py owns the serial port.
# Maintenance: send "repl\n" to the firmware; it writes the vp_repl marker and
# resets. boot.py then keeps the REPL (and removes the marker, so the next
# reset returns to normal firmware operation).
import os
try:
    if "vp_repl" in os.listdir():
        os.remove("vp_repl")
    else:
        os.dupterm(None, 1)
except Exception:
    try:
        os.dupterm(None, 1)
    except Exception:
        pass
