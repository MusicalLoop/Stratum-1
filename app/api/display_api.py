"""
api/display_api.py — Display control API blueprint.

GET  /api/display         — current display state
PUT  /api/display         — send a control command
GET  /api/display/config  — current display config section
POST /api/display/config  — update display config
"""

from flask import Blueprint, jsonify, request
import config
import dim_rules
import display

bp = Blueprint("display_api", __name__)


@bp.route("/api/display", methods=["GET"])
def get_display_state():
    """Return current display state — page, brightness, what's showing."""
    state = display.get_state()
    cfg   = config.get("display", {})
    return jsonify({
        **state,
        "all_pages":       display.ALL_PAGES,
        "rotate_interval": cfg.get("rotate_interval_seconds", 10),
        "pps_dot_enabled": cfg.get("pps_dot_indicator", True),
        "dim_enabled":     cfg.get("dim_enabled", False),
        "dim_start":       cfg.get("dim_start", "22:00"),
        "dim_end":         cfg.get("dim_end", "07:00"),
        "dim_brightness":  cfg.get("dim_brightness", 2),
        "normal_brightness": cfg.get("brightness", 7),
        "dim_override":    dim_rules.override_active(cfg),
        "dim_override_at": cfg.get("dim_override_at"),
    })


@bp.route("/api/display", methods=["PUT"])
def control_display():
    """
    Send a control command to the display thread.

    Body examples:
        {"cmd": "next"}
        {"cmd": "prev"}
        {"cmd": "start"}
        {"cmd": "stop"}
        {"cmd": "on"}
        {"cmd": "off"}
        {"cmd": "set_brightness", "brightness": 10}
        {"cmd": "set_page", "page": "SYNC"}
        {"cmd": "set_mode", "mode": "lock"}
        {"cmd": "brightness_up"}
        {"cmd": "brightness_down"}
        {"cmd": "brightness_up", "source": "keyboard"}   (display_ctrl.py)

    Brightness commands with source "keyboard" follow the night-dim override
    rule (dim_rules.py); without a source (the web pages) they work as before.
    """
    data = request.get_json(silent=True) or {}
    cmd  = data.get("cmd")

    valid_cmds = {
        "next", "prev", "start", "stop", "on", "off",
        "toggle_on", "set_brightness", "set_page", "set_mode",
        "brightness_up", "brightness_down",
    }

    if not cmd or cmd not in valid_cmds:
        return jsonify({"error": f"Unknown command: {cmd!r}. "
                                 f"Valid: {sorted(valid_cmds)}"}), 400

    display.send_command(cmd, **{k: v for k, v in data.items() if k != "cmd"})

    return jsonify({"ok": True, "cmd": cmd})


@bp.route("/api/display/config", methods=["GET"])
def get_display_config():
    """Return the display section of config.json."""
    return jsonify(config.get("display", {}))


@bp.route("/api/display/config", methods=["POST"])
def update_display_config():
    """
    Update display configuration. Merges provided keys into the
    display config block. Changes take effect within one display cycle.

    Body example:
        {
            "rotate_interval_seconds": 15,
            "pages_enabled": ["TIME", "SYNC", "SATS"],
            "dim_enabled": true,
            "dim_start": "23:00",
            "dim_end": "06:30",
            "dim_brightness": 1,
            "brightness": 10,
            "pps_dot_indicator": true
        }
    """
    data = request.get_json(silent=True)
    if not data or not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object"}), 400

    # Validate brightness values
    for key in ("brightness", "dim_brightness"):
        if key in data:
            try:
                data[key] = max(0, min(15, int(data[key])))
            except (ValueError, TypeError):
                return jsonify({"error": f"{key} must be 0-15"}), 400

    # Night dimming. Invalid times or switch values are dropped (the rest of the
    # page's settings are still saved). A real change of dim_enabled is the switch
    # set by hand, which clears any night-dim override.
    data.pop("dim_override_at", None)           # only set by the override rule
    ignored = {}
    for key in ("dim_start", "dim_end"):
        if key in data:
            t = dim_rules.parse_time(data[key])
            if t is None:
                ignored[key] = data.pop(key)
            else:
                data[key] = t
    if "dim_enabled" in data:
        on = dim_rules.parse_bool(data["dim_enabled"])
        if on is None:
            ignored["dim_enabled"] = data.pop("dim_enabled")
        elif on != bool(config.get("display", {}).get("dim_enabled", False)):
            data.update(dim_rules.on_switch(config.get("display", {}), on))

    # Validate rotate_interval
    if "rotate_interval_seconds" in data:
        try:
            data["rotate_interval_seconds"] = max(2, int(data["rotate_interval_seconds"]))
        except (ValueError, TypeError):
            return jsonify({"error": "rotate_interval_seconds must be an integer >= 2"}), 400

    # Validate pages_enabled
    if "pages_enabled" in data:
        if not isinstance(data["pages_enabled"], list):
            return jsonify({"error": "pages_enabled must be a list"}), 400
        data["pages_enabled"] = [p for p in data["pages_enabled"]
                                  if p in display.ALL_PAGES]
        if not data["pages_enabled"]:
            return jsonify({"error": "pages_enabled must contain at least one valid page"}), 400

    # Validate mode
    if "mode" in data and data["mode"] not in ("rotate", "lock"):
        return jsonify({"error": "mode must be 'rotate' or 'lock'"}), 400

    result = config.save({"display": data})
    out = {"saved": True, "result": result}
    if ignored:
        out["ignored"] = {k: repr(v) for k, v in ignored.items()}
    return jsonify(out)
