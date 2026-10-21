# Xiaomi Bootloader Unlocker

[![GitHub Stars](https://img.shields.io/github/stars/mobilteknolojileri/xiaomi-bootloader-unlocker?style=flat-square)](https://github.com/mobilteknolojileri/xiaomi-bootloader-unlocker/stargazers)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)

Xiaomi limits bootloader unlock applications to a fixed daily quota (commonly reported as around 2,000). The quota resets at midnight Beijing time (UTC+8). This tool fires **30 parallel requests** at that reset moment to improve your chances of getting a slot.

Log in, set your delay, and walk away. The tool handles the rest.

```
Login → Status check → NTP sync → Wait → BURST (30 requests in ~450ms) → Done
```

## Setup

```bash
git clone https://github.com/mobilteknolojileri/xiaomi-bootloader-unlocker.git
cd xiaomi-bootloader-unlocker
pip install -r requirements.txt
```

On Windows you can also double-click `run.bat`.

## Usage

```bash
python main.py              # asks for the delay
python main.py --delay 100  # or pass it directly
```

It asks for your Xiaomi account (email or phone) and password, then waits for midnight Beijing time. Everything is also saved to `logs/`.

```
✅ Login successful.
[Account] Ready to apply for unlock.
[Target] Will send at: 2026-10-21 23:59:59.900000
⏳ Waiting... Do not close this window.

🔥 BURST MODE: sending 30 parallel requests...
🚀 Thread-1 sent: 23:59:59.900112
🚀 Thread-2 sent: 23:59:59.915348
...
```

### When to run

Start the script 2–5 minutes before midnight Beijing time:

| Region | Start at | Beijing midnight |
|---|---|---|
| Turkey (UTC+3) | 18:55 | 19:00 |
| Germany (UTC+1) | 16:55 | 17:00 |
| UK (UTC+0) | 15:55 | 16:00 |
| India (UTC+5:30) | 21:25 | 21:30 |
| US East (UTC-5) | 10:55 | 11:00 |

### What delay should I use?

Check your latency with `ping sgp-api.buy.mi.com`:

| Ping | Suggested delay |
|---|---|
| Under 100ms | `100` (default) |
| 100–300ms | `300–800` |
| Over 300ms | `1000+` |

## After approval

1. Wait for the cooling period (typically **72 hours**, can vary)
2. Download **Mi Unlock Tool** on PC
3. Boot your phone into fastboot (power + volume down)
4. Connect via USB and unlock through Mi Unlock Tool

## FAQ

**It showed errors. Did it fail?**
Not necessarily. One request can get through while others fail. Run the tool again: if you were approved, it says `Already approved`.

**It says Xiaomi wants to verify the login (2FA)?**
Xiaomi asks for an extra check on logins it finds unfamiliar. Open the link the tool prints, complete the check in your browser, then press Enter. If it keeps asking, log in once at [account.xiaomi.com](https://account.xiaomi.com) on the same PC and network, then try again.

**It didn't get a slot, what now?**
Try again the next day. The quota fills fast.

**Does it work on mobile?**
Yes, with Pydroid 3 on Android. PC gives better timing accuracy.

**Will I get banned?**
The tool sends one burst of 30 requests at the daily reset and stops. No bans have been reported for this, but use it at your own risk.

## Disclaimer

This tool is for educational purposes only. Use at your own risk. The developer is not responsible for any issues that may arise from using this tool.

## License

[MIT](LICENSE). Pull requests and issues are welcome.

---

If this helped you, drop a ⭐ so others can find it too.
