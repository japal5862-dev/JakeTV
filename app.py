import os
import re
from flask import Flask, request, jsonify, redirect, abort

app = Flask(__name__)

def authorised(user, password):
    return (
        bool(os.getenv("TV_PASSWORD"))
        and user == os.getenv("TV_USERNAME")
        and password == os.getenv("TV_PASSWORD")
    )
from functools import lru_cache
@lru_cache(maxsize=1)   
def channels():
    from urllib.request import urlopen

    items = []
    name = ""

    with open("JakeTV.m3u", encoding="utf-8-sig") as f:
        lines = f.readlines()

    try:
        url = "https://iptv-org.github.io/iptv/languages/eng.m3u"
        with urlopen(url, timeout=10) as response:
            lines += response.read().decode("utf-8").splitlines()
    except Exception:
        pass

    for line in lines:
        line = line.strip()
        if line.startswith("#EXTINF"):
        name = re.split(r',(?=(?:[^"]*"[^"]*")*[^"]*$)', line, maxsplit=1)[-1].strip()
        elif line.startswith(("https://", "http://")):
            items.append((name, line))

    return items
@app.route("/")
def home():
    return "JakeTV is online"

@app.route("/player_api.php")
def api():
    user = request.args.get("username")
    password = request.args.get("password")
    if not authorised(user, password):
        return jsonify({"user_info": {"auth": 0}})

    action = request.args.get("action", "")

    if action == "get_live_categories":
        return jsonify([{
            "category_id": "1",
            "category_name": "Live TV",
            "parent_id": 0
        }])

    if action == "get_live_streams":
        return jsonify([
            {
                "num": i,
                "name": name,
                "stream_id": i,
                "stream_type": "live",
                "stream_icon": "",
                "category_id": "1",
                "epg_channel_id": "",
                "direct_source": url
            }
            for i, (name, url) in enumerate(channels(), 1)
        ])

    if action:
        return jsonify([])

    return jsonify({
        "user_info": {
            "username": user,
            "auth": 1,
            "status": "Active",
            "exp_date": "4102444800",
            "is_trial": "0",
            "active_cons": "0",
            "max_connections": "1",
            "allowed_output_formats": ["m3u8"]
        },
        "server_info": {
            "url": request.host.split(":")[0],
            "port": "80",
            "https_port": "443",
            "server_protocol": "https",
            "timezone": "Europe/London"
        }
    })

@app.route("/live/<user>/<password>/<stream>")
def live(user, password, stream):
    if not authorised(user, password):
        abort(403)
    try:
        index = int(stream.split(".")[0]) - 1
        if index < 0:
            abort(404)
        return redirect(channels()[index][1])
    except (ValueError, IndexError):
        abort(404)
