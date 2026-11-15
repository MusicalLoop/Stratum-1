# Stratum-1 Dashboard - PowerPi

GPS-disciplined Stratum-1 NTP server on a Raspberry Pi 5, with a Flask web
dashboard, dual HT16K33 7-segment LED displays, and Home Assistant control
of the displays over MQTT.

| | |
|---|---|
| Hardware | Raspberry Pi 5, Waveshare Pico-GPS-L76X HAT (LC76G), PPS on GPIO 12 |
| Software | chrony, gpsd, Flask, SQLite, Adafruit HT16K33, paho-mqtt |
| Install path | `/opt/stratum1-dashboard` (systemd service `stratum1-dashboard`) |
| Dashboard | `http://PowerPi:8080/` |

## Documentation

- [Setup & Deployment Guide](docs/setup_guide.md)
- [Operations Guide](docs/operations_guide.md)
- [Requirements & Design Specification](docs/requirements.md)

Word versions of each guide are in `docs/`.

## Layout

    app/                Python source (Flask app, poller, collectors, API, LED display, MQTT bridge)
    web/templates/      Jinja2 page templates
    docs/               Guides (markdown + Word)
    archive/            Earlier prototype scripts and one-off patch tools
    requirements.txt    Python dependencies

Not in the repo: `data/` (config + database), `mqtt_secrets.json`, `venv/`,
and the vendor JS/CSS downloaded during setup.
