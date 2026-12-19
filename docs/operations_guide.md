# Stratum-1 Dashboard — Operations Guide

**Version:** v1.5  
**Hardware:** Raspberry Pi 5 — PowerPi  
**Install path:** /opt/stratum1-dashboard  
**Dashboard URL:** http://PowerPi:8080/  
**Health endpoint:** http://PowerPi:8080/health  
**Config file:** /opt/stratum1-dashboard/data/config.json  
**Database:** /opt/stratum1-dashboard/data/stratum1.db  
**Logs:** `journalctl -u stratum1-dashboard`  

---

## 1. Quick Reference

| Task | Command |
|------|---------|
| Check service status | `sudo systemctl status stratum1-dashboard` |
| Start service | `sudo systemctl start stratum1-dashboard` |
| Stop service | `sudo systemctl stop stratum1-dashboard` |
| Restart service | `sudo systemctl restart stratum1-dashboard` |
| Live logs | `journalctl -u stratum1-dashboard -f` |
| Last 50 log lines | `journalctl -u stratum1-dashboard -n 50` |
| PPS offset now | `chronyc tracking \| grep 'System time'` |
| All chrony sources | `chronyc sources -v` |
| All services | `sudo systemctl status chronyd gpsd stratum1-dashboard` |
| Database size | `du -sh /opt/stratum1-dashboard/data/` |
| Database row count | `sqlite3 /opt/stratum1-dashboard/data/stratum1.db 'SELECT COUNT(*) FROM raw_samples;'` |
| Backup data | `tar -czf stratum1-data-$(date +%Y%m%d).tar.gz -C /opt/stratum1-dashboard data/` |
| Open config page | http://PowerPi:8080/config |

---

## 2. Reading the Dashboard

### 2.1 Overview page — status badge

| Badge | Meaning |
|-------|---------|
| ● OK (green) | All metrics within thresholds. Server well-disciplined. |
| ▲ WARN (amber) | One or more metrics above warning threshold. Functional but worth investigating. |
| ✕ ALERT (red) | One or more metrics above critical threshold. Action may be required. |
| — (grey) | No data yet — poller has not completed its first cycle. |

> On first start or after a reboot, the badge shows **ALERT** for 1–3 minutes while chrony re-acquires PPS lock. This is normal — the badge will transition to WARN then OK automatically.

### 2.2 NTP/Chrony page — sources table

| Symbol | Meaning |
|--------|---------|
| `#*` (green row) | PPS — current best reference. Should always have `*` state. |
| `#?` GPS row | NMEA source — always shows `?` state with large negative offset (~10–40ms). Normal — NMEA delay. |
| `^-` | NTP server peer — available but not current best. |
| `^?` fritz.box | Always `?` with dashes — home router NTP is unusable. Normal. |
| `*` | Current best source (should be PPS) |
| `+` | Combined — contributing to clock |
| `-` | Not combined — available but unused |
| `?` | Unusable |

### 2.3 Satellites page — sky plot

- **Filled circle + PRN:** satellite used in current fix
- **Hollow coloured circle:** visible but not used in fix
- **Grey circle at edge:** below elevation mask (10°)
- **Dashed red ring:** elevation mask boundary
- **Circle size:** proportional to SNR (larger = stronger signal)
- Green = GPS · Orange = BeiDou · Blue = GLONASS · Purple = Galileo

> GLONASS (blue circles) appears consistently after the read_best_sky() fix — typically 8–9 visible, 2–3 used. BeiDou is visible but shows 0 used — normal when GPS+GLONASS geometry is sufficient.

### 2.4 System Health — temp/frequency chart

The dual-axis chart shows CPU temperature (orange, left) and chrony frequency correction (blue dashed, right) together. These should correlate — when temperature rises, frequency correction changes in tandem. This is thermal drift: the crystal oscillator's frequency changes slightly with temperature. It's a diagnostic, not an alert.

---

## 3. Normal Operating Values

| Metric | Normal range |
|--------|-------------|
| PPS offset (disciplined) | ±10–300 ns |
| PPS offset (settling after reboot) | Up to ±1,000,000 ns — reduces over 1–3 min |
| Jitter (RMS offset) | 100–1,500 ns |
| Root dispersion | 8–15 µs |
| Frequency correction | 4.5–5.5 ppm slow (varies slowly with temperature) |
| Skew | 0.05–0.20 ppm |
| GPS source offset | –5 ms to –40 ms (NMEA delay — always negative, always large, always normal) |
| CPU temperature (idle) | 44–56 °C |
| CPU usage | 0–5% |
| Memory usage | 8–15% |
| Satellites visible | 6–20 (varies through day) |
| Satellites used | 4–12 |
| HDOP | 0.8–2.0 |

---

## 4. Common Situations

### 4.1 ALERT badge after power cut / reboot

**Expected.** Chrony needs 1–3 minutes to re-acquire PPS lock. Watch the PPS offset on the Overview page decrease. Badge will go WARN then OK automatically. No action required unless it does not settle within 5 minutes.

If not settling after 5 minutes:

```bash
chronyc sources -v         # Is PPS showing * state?
chronyc tracking           # Is system time offset decreasing?
sudo systemctl status gpsd # Is gpsd running?
ls -la /dev/pps*           # Are PPS devices present?
cat /sys/class/pps/pps0/assert  # Timestamp updating every second?
```

### 4.2 PPS offset stuck large

If offset is large and not reducing after 5 minutes:

```bash
# Check PPS device is firing
cat /sys/class/pps/pps0/assert
# Should show a timestamp updating every second

# Check GNSS fix
# Open http://PowerPi:8080/gnss
# Fix mode should show 3D
```

If fix mode shows "No fix", the antenna may be obstructed.

### 4.3 Status badge stays WARN

Possible causes and checks:
- **Poor satellite geometry today** — check Satellites page, count and sky plot
- **Temperature spike** — check System Health page, temp/frequency chart
- **Time of day** — geometry varies; some periods naturally produce wider offset

> A WARN badge with offset 100–300ns when PPS has `*` state and the server has been running for >10 minutes is not a problem. The threshold is intentionally sensitive.

### 4.4 Dashboard not loading after reboot

```bash
sudo systemctl status stratum1-dashboard
journalctl -u stratum1-dashboard -n 30

# Common causes:
# - gpsd not started yet (dependency timing)
# - Port 8080 in use
# - Python path issue

# Fix:
sudo systemctl restart stratum1-dashboard
```

### 4.5 No satellite data / sky plot empty

```bash
sudo systemctl status gpsd
gpspipe -w -n 5
# Should print TPV and SKY JSON messages
# If SKY shows 0 satellites: check antenna connection
```

### 4.6 History page shows sparse / no data

The History page requires accumulated data. The 24h view fills in after 24 hours; 7d after 7 days. If data stops at a point:

```bash
journalctl -u stratum1-dashboard --since '1 hour ago'
# Look for ERROR or WARNING lines

# Check heartbeat via config page:
# http://PowerPi:8080/config → Check database → Heartbeat age
```

---

## 5. Updating the Application

```bash
sudo systemctl stop stratum1-dashboard

# Copy changed files:
# Python files  → /opt/stratum1-dashboard/app/
# HTML templates → /opt/stratum1-dashboard/web/templates/
# Static assets  → /opt/stratum1-dashboard/web/static/

# If requirements.txt changed:
cd /opt/stratum1-dashboard
source venv/bin/activate
pip install -r requirements.txt

sudo systemctl start stratum1-dashboard
sudo systemctl status stratum1-dashboard
```

> **Never delete `data/stratum1.db` or `data/config.json`** when updating.

---

## 6. Configuration

All settings are at `http://PowerPi:8080/config`. Changes take effect within one poll cycle (default 10s) — no restart needed.

### 6.1 Adjusting alert thresholds

If the server consistently achieves ±50ns, tighten the warning threshold to 75ns for more meaningful alerts. Set via Configuration page → Alert Thresholds → Offset warning.

### 6.2 Hiding position

Set **show_position = Hidden** on the Configuration page. Altitude is still shown. The poller stops storing lat/lon in the database.

### 6.3 Poll interval

Default 10s is appropriate. Chrony's own update interval is 8s — polling faster gives diminishing returns. Increase to 30s to reduce database growth.

### 6.4 Config page test actions

| Test | Verifies |
|------|---------|
| Test chronyc | Binary path, permissions, raw output |
| Test gpsd | Connection to localhost:2947, fix mode, constellation summary |
| Test PPS devices | /dev/pps0–2 present, GPIO PPS badge (pps@12.-1) |
| Check database | File size, row counts, oldest/newest samples, heartbeat age |

---

## 7. Database Maintenance

### Check size

```bash
du -sh /opt/stratum1-dashboard/data/
du -sh /opt/stratum1-dashboard/data/stratum1.db

sqlite3 /opt/stratum1-dashboard/data/stratum1.db \
  'SELECT COUNT(*) FROM raw_samples;'

sqlite3 /opt/stratum1-dashboard/data/stratum1.db \
  'SELECT MIN(datetime(timestamp,"unixepoch")),
          MAX(datetime(timestamp,"unixepoch")) FROM raw_samples;'
```

### Expected growth

At 34 metrics × 10s interval: ~12,000 rows/hour, ~290,000 rows/day, ~26M rows over 90 days. Database stays well under 500MB for 90-day retention.

### Manual purge

```bash
cd /opt/stratum1-dashboard
source venv/bin/activate
python3 -c "
import sys; sys.path.insert(0, 'app')
import database, config
config.load()
database.init()
n = database.purge_old_data(config.get('retention_days', 90))
print(f'Deleted {n} rows')
"
```

### Backup

```bash
# Data only (most important)
tar -czf ~/stratum1-data-$(date +%Y%m%d).tar.gz \
  -C /opt/stratum1-dashboard data/

# Full project (excluding venv)
tar -czf ~/stratum1-full-$(date +%Y%m%d).tar.gz \
  -C /opt stratum1-dashboard/ --exclude=venv
```

### Restore

```bash
sudo systemctl stop stratum1-dashboard
tar -xzf stratum1-data-20260512.tar.gz -C /opt/stratum1-dashboard/
sudo systemctl start stratum1-dashboard
```

---

## 8. Log Reference

### Viewing logs

```bash
journalctl -u stratum1-dashboard -f              # Live stream
journalctl -u stratum1-dashboard -n 50           # Last 50 lines
journalctl -u stratum1-dashboard -b              # Since last boot
journalctl -u stratum1-dashboard \
  --since '2026-05-12 10:00' --until '2026-05-12 11:00'
```

### Log message reference

| Message | Meaning |
|---------|---------|
| `INFO  Database initialised. WAL mode enabled.` | Normal startup |
| `INFO  Poller thread started (interval=10s)` | Normal startup |
| `INFO  Dashboard listening on http://0.0.0.0:8080` | Flask started |
| `DEBUG  Cycle N complete — 34 samples written` | Normal poll cycle |
| `WARNING  chronyc tracking failed: ...` | chronyc command failed — check chrony running and chronyc_path |
| `WARNING  gpsd collect failed: Connection refused` | gpsd not running or wrong host:port |
| `WARNING  Cycle completed with errors: ...` | One or more collectors failed — data may be partial |
| `INFO  Config file changed — reloading` | config.json modified — new settings picked up |
| `INFO  Nightly purge: deleted N rows older than 90 days` | Normal maintenance |
| `ERROR  Database write failed: ...` | SQLite error — check disk space and permissions |

---

## 9. Hardware Notes

### PPS devices

| Device | Identity |
|--------|---------|
| /dev/pps0 | GPIO pin 12 hardware PPS. **Chrony reference source.** sysfs name: `pps@12.-1` |
| /dev/pps1 | ptp0 — Pi 5 network hardware clock. Unrelated to GNSS. |
| /dev/pps2 | ttyAMA0 — Serial line discipline PPS. Lower quality. Not used by chrony. |

> The dtoverlay entry in `/boot/firmware/config.txt` for pps-gpio appears as a bare filename rather than `dtoverlay=pps-gpio,gpiopin=12`. It is functional but should be corrected at next maintenance.

### GNSS module (LC76G / Waveshare Pico-GPS-L76X HAT)

- Command interface: **disabled** — module is read-only
- Active constellations: GPS, BeiDou, GLONASS (all consistently present after read_best_sky() fix)
- LC76G split burst: sends GPS+BeiDou and GLONASS in separate NMEA groups per cycle → gpsd emits alternating 13-sat and 21-sat SKY objects → fixed by reading 3 SKY messages and returning the most complete
- gpsd: `/dev/serial0`, port 2947, flags `-G -n -b`

### Chrony

- Reference: PPS (0x50505300 = "PPS")
- Stratum: 1
- Update interval: 8s
- Typical PPS offset: ±10–300 ns when disciplined
- Typical root dispersion: 8–15 µs
- GPS source: coarse NMEA time only (~–30ms offset — expected)

---

## Revision History

| Version | Notes |
|---------|-------|
| v1.1 | GLONASS fix documented. read_best_sky() in gpsd_client.py. Dashboard now shows ~24 satellites across GPS+BeiDou+GLONASS consistently. |
| v1.0 | Initial release. All seven dashboard pages verified. systemd service confirmed with auto-restart on reboot. PowerPi / Raspberry Pi 5 / LC76G / GPIO 12 PPS. |

---

## 11. LED Display Operations

### 11.1 Quick reference

| Task | Method |
|------|--------|
| Check display is running | Overview page → LED Display card (green dot) |
| Check display thread | `journalctl -u stratum1-dashboard -n 20 \| grep display` |
| Keyboard control (SSH) | `python3 app/display_ctrl.py` |
| Web control | Overview page → LED Display card |
| Full display settings | `http://PowerPi:8080/config` → LED Display section |
| Home Assistant control | Settings → Devices & services → MQTT → PowerPi Display (see Section 12) |
| Set brightness | ☼/☀ buttons in widget, or Config page brightness slider |
| Change page order | Config page → Page rotation order checkboxes/arrows |
| Toggle a page off | Config page → uncheck the page |
| Night dimming | Config page → Night dimming section |

### 11.2 Display pages and what they show

| Page | Left | Right | Description |
|------|------|-------|-------------|
| TIME | `21:33` HH:MM | `41:5` SS:tenths | UTC time |
| SYNC | `St 1` | `+n42` | Stratum / PPS offset |
| SATS | `SA:10` | `10:21` | Sats used / used:visible |
| FIX | `F3P1` | `H1.0` | Fix mode & PDOP / HDOP |
| TEMP | `tP48` | `Fr5.1` | CPU temp / freq correction ppm |
| ALT | `ALt ` | ` 084` | GNSS altitude metres |
| QUAL | `dP11` | `rJ309` | Root dispersion µs / RMS jitter ns |
| DATE | `2026` | `15:05` | Year / day:month |

### 11.3 PPS dot indicator

The rightmost decimal point of the left display lights green when chrony has PPS as current best source. Goes dark if PPS lock is lost. This is the fastest visual indicator of timing health — visible at a glance without opening a browser.

### 11.4 Rotation vs halt

- **Rotate** (green ▶ button / `s` key): pages advance automatically every `rotate_interval_seconds`
- **Halt** (red ⏸ button / `h` key): stays on current page. Next/prev still work to navigate manually. Current page saved to config so it persists across restarts.
- Pressing next/prev while rotating advances immediately and resets the auto-advance timer.

### 11.5 Brightness

Normal brightness (0–15) is separate from dim brightness. Adjusting normal brightness never affects the dim level and vice versa. Brightness 0 is effectively off.

After a fresh install brightness defaults to 7. If the display appears at wrong brightness after a restart, use the ☀ button in the widget or set via Config page.

### 11.6 Night dimming

When `dim_enabled = true`, the display automatically reduces to `dim_brightness` between `dim_start` and `dim_end` **PowerPi local time** (Europe/London, so it follows GMT/BST). The overnight window (e.g. 22:00–07:00) is handled correctly — the display dims at 22:00 and restores at 07:00. Setting `dim_brightness = 0` turns the display off completely during the window. Equal start and end times mean no dimming at all.

Night dimming can also be set from Home Assistant ("Dim at night", "Dim starts", "Dim ends", "Dim level"), and a brightness change from HA or the keyboard during dim hours overrides it until the dim period ends. See Section 12.9.

### 11.7 SSH keyboard control

When running as a systemd service (no TTY), keyboard control via the main process is disabled. Use the control script from any SSH session:

```bash
python3 app/display_ctrl.py
# Same keys as physical KVM: < > s h [ ] o q
```

The script connects to the Flask API over HTTP — it can also be run from any machine on the network:

```bash
python3 app/display_ctrl.py --host 192.168.178.124 --port 8080
```

### 11.8 If the display is blank

Check in order:
1. **Is the display thread running?**
   ```bash
   curl -s http://localhost:8080/api/display | python3 -m json.tool | grep -E "running|hardware_ok|display_on"
   ```
   All three should be `true`.

2. **Is it in dim mode?**
   Check `dim_active` in the API response, or look at the Config page dimming schedule.

3. **Was the display turned off via web/keyboard?**
   `display_on` will be `false`. Press ON button in widget or `o` key in control script.

4. **Is brightness 0?**
   `brightness` will be `0`. Use ☀ button or set via Config page.

5. **Hardware not detected?**
   `hardware_ok` will be `false`. Check I2C:
   ```bash
   sudo i2cdetect -y 1
   # Should show 70 and 71
   ```

### 11.9 Known behaviour — Jinja2 template cache

Flask caches compiled templates in memory. After updating any `.html` file in `web/templates/`, the service **must be restarted** for changes to take effect:

```bash
sudo systemctl restart stratum1-dashboard
```

Simply copying a new file to disk is not sufficient. This applies to all template changes, not just display-related ones.

---

## 12. Home Assistant Control (MQTT)

The display appears in Home Assistant as the device **PowerPi Display** (Settings → Devices & services → MQTT). Every control goes through the same code path as the web dashboard, so HA, the web page and the keyboard always agree.

### 12.1 Entities

| Entity | Type | Purpose |
|--------|------|---------|
| `light.powerpi_display` | Light | Display on/off; brightness in the pop-up (click the name) |
| `number.powerpi_display_brightness` | Slider 0–15 | Brightness, directly on the device page |
| `switch.powerpi_display_rotation` | Switch | On = rotate; Off = hold the current page |
| `select.powerpi_display_current_page` | Select | Jump to a page in the rotation |
| `switch.powerpi_display_rotate_<page>` ×8 | Switch (config) | Include/exclude TIME, SYNC, SATS, FIX, TEMP, ALT, QUAL, DATE |
| `number.powerpi_display_rotation_interval` | Number (config) | Seconds per page, 2–300 |
| `binary_sensor.powerpi_display_night_dim_active` | Sensor (diagnostic) | On while the display is dimmed |
| `switch.powerpi_display_dim_at_night` | Switch | Night dimming on/off (`dim_enabled`) |
| `time.powerpi_display_dim_starts` | Time | `dim_start` (PowerPi local time) |
| `time.powerpi_display_dim_ends` | Time | `dim_end` |
| `number.powerpi_display_dim_level` | Slider 0–15 | `dim_brightness` |

### 12.2 Behaviour

- **Brightness vs night dimming** — HA sets the *normal* brightness. Outside dim hours it shows at once. Inside dim hours, with "Dim at night" on, it also shows at once and turns "Dim at night" off until that dim period ends (the override, Section 12.9). "Night dim active" shows whether the display is dimmed.
- **Invalid values** — a bad time, level or switch payload is ignored (logged as `MQTT: bad ...`) and the state is re-sent, so HA shows the real setting again.
- **Last page** — turning off the only page left in the rotation is refused; the HA switch flips back on.
- **Page order** — re-enabled pages return to the standard order, not the end of the list.
- **Current page** — choosing a page that is not in the rotation is ignored and the select reverts.
- **Held page** — while rotation is off, removing an earlier page keeps the held page on screen.
- **Unavailable** — if the dashboard service stops, the broker's last-will message marks all entities unavailable.
- **HA restart** — the bridge re-sends discovery when HA comes back online.

### 12.3 Topics

| Topic | Use |
|-------|-----|
| `stratum1/display/state` | Retained JSON state (all entities read this) |
| `stratum1/display/availability` | `online` / `offline` |
| `stratum1/display/<control>/set` | Commands: `power`, `brightness`, `rotation`, `page/<PAGE>`, `current_page`, `interval`, `dim_enabled` (ON/OFF), `dim_start` / `dim_end` (HH:MM or HH:MM:SS), `dim_level` (0–15) |
| `homeassistant/<component>/powerpi_display/<id>/config` | Retained discovery configs |

### 12.4 Watch commands arrive (PowerPi)

```bash
journalctl -u stratum1-dashboard -f -o cat | grep --line-buffered -E "MQTT|Traceback|Error"
```

### 12.5 Troubleshooting

| Symptom | Check |
|---------|-------|
| Entities unavailable | `systemctl is-active stratum1-dashboard`; log for `MQTT connected` |
| `MQTT connect failed: Not authorized` | Password in `mqtt_secrets.json` matches the HA `powerpi` user; re-run the login test (Setup Guide §11.6) |
| `MQTT host not set` / `disabled in config` | `mqtt` block in `data/config.json` |
| `paho-mqtt not installed` | `/opt/stratum1-dashboard/venv/bin/pip install "paho-mqtt>=2.0"` |
| Entities missing in HA | MQTT discovery enabled (Setup Guide §11.1); restart the service to re-send discovery |
| HA IP changed | Update `mqtt.host` in `data/config.json`, restart the service |

### 12.6 Changing the MQTT password

1. Change the `powerpi` user's password in HA (Settings → People).
2. On PowerPi: `vi /opt/stratum1-dashboard/mqtt_secrets.json`, update `password`, save.
3. `sudo systemctl restart stratum1-dashboard` and check for `MQTT connected`.

### 12.7 HA history growth

HA records every page change (about 8,600 a day at a 10-second interval). To stop recording it, exclude `select.powerpi_display_current_page` from the HA recorder.

### 12.8 Timing readings in Home Assistant (PowerPi Timing)

`app/timing_mqtt.py` publishes the poller's readings over the same MQTT connection as the display, as a second HA device, **PowerPi Timing**. It reads the poller in-process (it does not call the web API) and publishes every 10 s to `stratum1/timing/state` (JSON, not retained).

| Entity | Unit | Source |
|--------|------|--------|
| `sensor.powerpi_timing_pps_offset` | ns | 5-minute mean PPS offset (as `/api/overview`), signed |
| `sensor.powerpi_timing_jitter` | ns | chrony tracking `rms_offset_ns` |
| `sensor.powerpi_timing_satellites_used` / `_visible` | satellites | gpsd SKY |
| `sensor.powerpi_timing_satellites` | text | "16 of 23" |
| `sensor.powerpi_timing_fix` | text | `3D`, `2D` or `No fix` |
| `sensor.powerpi_timing_stratum` / `_reference` | – | chrony tracking |
| `sensor.powerpi_timing_cpu_temperature` | °C | system collector |
| `sensor.powerpi_timing_disk_used` | % | system collector |
| `sensor.powerpi_timing_status` | green / amber / red | `app/timing_status.py` |
| `sensor.powerpi_timing_status_reason` | text | plain-English reason |

Offsets are always in ns, whatever `offset_display_unit` says.

**Status rules** (`app/timing_status.py`, worst wins). Red: PPS is not chrony's selected (`*`) source; stratum is not 1; no fix; readings older than 60 s; chrony or gnss collector error; any critical threshold reached; any chrony/GPS reading missing. Amber: 2D fix only; system collector error; any warning threshold reached; a system or dispersion reading missing. Green: everything else. Thresholds are the ones the web badge uses (offset, dispersion, satellites, CPU temperature, disk). The `jitter_*_ns` settings are not applied: nothing in PowerPi uses them and normal jitter is well above them. The web dashboard's own badge is unchanged.

**Unavailable**: the sensors use the display's availability topic (last will) and `expire_after` = 45 s, so they go unavailable if the service stops or stops publishing.

**Tests** (stdlib `unittest`, no extra packages):

```bash
cd /opt/stratum1-dashboard && venv/bin/python -m unittest discover -s tests -v
```

**Remove the timing device from HA**: stop publishing (revert the code), then clear the retained discovery configs, e.g. from HA → MQTT → Publish a packet: empty, retained payload to each `homeassistant/sensor/powerpi_timing/<id>/config`.

### 12.9 Night dimming from Home Assistant, and the override

Controls (device **PowerPi Display**): **Dim at night** (switch), **Dim starts** / **Dim ends** (time, PowerPi local time), **Dim level** (0–15). They change the same settings as the Config page's Night dimming section; the Config page works as before.

**Override rule** (`app/dim_rules.py`):

| What happens | Result |
|--------------|--------|
| Brightness changed from HA or the keyboard (`display_ctrl.py`, `[` `]`) **during dim hours** with "Dim at night" on | New brightness shows at once; "Dim at night" turns **off**; it turns itself back **on** when that dim period ends |
| Brightness changed outside dim hours, or while "Dim at night" is already off | "Dim at night" is left alone |
| "Dim at night" turned off by hand (HA, or changed on the Config page) | Stays off; never turned back on automatically |
| "Dim at night" turned on (HA or Config page) | Clears any override; inside dim hours it dims at once |
| Config page brightness slider or its Brt +/− buttons | Work as before: they set the normal brightness and do not override dimming |

- Keyboard `[` / `]` during dimming step from the level shown (the dim level), e.g. dim level 1 → `]` → 2.
- The override is stored in `data/config.json` as `display.dim_override_at` (epoch seconds), so it survives a restart. Its end is worked out from the **current** hours each time: it ends as soon as the time is outside the dim hours, or once the dim period that contained the override has ended. So it also ends correctly if PowerPi was off at the end time, or the hours were changed meanwhile (if the change means the override time is no longer inside the dim hours, it ends at once).
- `GET /api/display` shows `dim_override` (true/false) and `dim_override_at`. The log shows `Night dim override: ...` when one starts and `Night dim override ended ...` when it ends.
- The Config page sends all its settings on every change. If it was opened before an override started, still shows "Enabled", and another setting is changed there, it sends "Enabled" again, which counts as turning dimming on (clears the override). Reload the page to see the current state.

**Tests**: `tests/test_dim_rules.py` (rules, midnight, equal times, bad input, clock changes) and `tests/test_display_dim.py` (display loop without hardware, MQTT handling and discovery, Config page API; uses a temporary data folder and an in-memory config, so it is safe on the live PowerPi). Run all tests as in 12.8.

**Roll back** (keeps the user's settings; the override marker is simply ignored by the old code):

```bash
cd /opt/stratum1-dashboard
git log --oneline -3                 # the night-dimming commit is on top
git revert --no-edit HEAD            # or: git checkout <previous commit> -- app tests docs
sudo systemctl restart stratum1-dashboard
```

Then remove the four retained discovery configs so HA drops the entities (HA → MQTT → Publish a packet, empty payload, retain on):
`homeassistant/switch/powerpi_display/dim_enabled/config`, `homeassistant/time/powerpi_display/dim_start/config`, `homeassistant/time/powerpi_display/dim_end/config`, `homeassistant/number/powerpi_display/dim_level/config`. If an override was active, set "Night dimming" on the Config page as wanted.

---

## 13. Revision History

| Version | Notes |
|---------|-------|
| v1.5 | Night dimming controls in Home Assistant and the brightness override rule (Sections 11.6, 12.1–12.3, 12.9). |
| v1.4 | PowerPi Timing sensors over MQTT (Section 12.8): readings, status rules, tests. |
| v1.3 | Home Assistant control via MQTT added (Section 12). Entities, behaviour, topics, troubleshooting, password change, HA history note. |
| v1.2 | LED display operations added (Section 11). Display pages reference, PPS dot indicator, rotation/halt behaviour, brightness, night dimming, SSH control, blank display diagnosis, Jinja2 cache note. |
| v1.1 | GLONASS fix documented. read_best_sky() in gpsd_client.py. |
| v1.0 | Initial release. All seven dashboard pages verified. systemd service confirmed. |
