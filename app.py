import os
import re
from functools import lru_cache
from urllib.request import urlopen
from flask import Flask, request, jsonify, redirect, abort

app = Flask(__name__)

def authorised(user, password):
    return (
        bool(os.getenv("TV_PASSWORD"))
        and user == os.getenv("TV_USERNAME")
        and password == os.getenv("TV_PASSWORD")
    )

@lru_cache(maxsize=1)
def channels():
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
            name = line.rsplit(",", 1)[-1].strip()
        elif line.startswith(("https://", "http://")):
            items.append((name, line))

    return items

movies = {
    1: {
        "name": "Big Buck Bunny",
        "url": "https://storage.googleapis.com/gtv-videos-bucket/sample/BigBuckBunny.mp4"
    },
    2: {
        "name": "Sintel",
        "url": "https://storage.googleapis.com/gtv-videos-bucket/sample/Sintel.mp4"
    },
    3: {
        "name": "Elephants Dream",
        "url": "https://storage.googleapis.com/gtv-videos-bucket/sample/ElephantsDream.mp4"
    }
}

episodes = {
    101: movies[1],
    102: movies[2],
    103: movies[3]
}

@app.route("/")
def home():
    return "JakeTV 2.0 is online"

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

    if action == "get_vod_categories":
        return jsonify([{
            "category_id": "2",
            "category_name": "Free Movies",
            "parent_id": 0
        }])

    if action == "get_vod_streams":
        return jsonify([
            {
                "num": i,
                "name": movie["name"],
                "stream_id": i,
                "stream_type": "movie",
                "stream_icon": "",
                "category_id": "2",
                "container_extension": "mp4",
                "rating": "",
                "added": "1767225600",
                "direct_source": movie["url"]
            }
            for i, movie in movies.items()
        ])

    if action == "get_vod_info":
        mid = request.args.get("vod_id", type=int)
        movie = movies.get(mid)
        if not movie:
            return jsonify({})
        return jsonify({
            "info": {
                "name": movie["name"],
                "plot": "Open film",
                "movie_image": ""
            },
            "movie_data": {
                "stream_id": mid,
                "name": movie["name"],
                "category_id": "2",
                "container_extension": "mp4",
                "direct_source": ""
            }
        })

    if action == "get_series_categories":
        return jsonify([{
            "category_id": "3",
            "category_name": "Free Series",
            "parent_id": 0
        }])

    if action == "get_series":
        return jsonify([{
            "num": 1,
            "name": "Open Film Collection",
            "series_id": 1,
            "cover": "",
            "plot": "A collection of open films",
            "category_id": "3",
            "rating": "",
            "last_modified": "1767225600"
        }])

    if action == "get_series_info":
        if request.args.get("series_id") != "1":
            return jsonify({})
        return jsonify({
            "info": {
                "name": "Open Film Collection",
                "cover": "",
                "plot": "Open films",
                "category_id": "3"
            },
            "seasons": [{
                "season_number": 1,
                "name": "Season 1",
                "episode_count": 3
            }],
            "episodes": {
                "1": [
                    {
                        "id": str(i),
                        "episode_num": n,
                        "title": episode["name"],
                        "container_extension": "mp4",
                        "season": 1,
                        "info": {},
                        "direct_source": ""
                    }
                    for n, (i, episode)
                    in enumerate(episodes.items(), 1)
                ]
            }
        })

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

@app.route("/movie/<user>/<password>/<stream>")
def movie(user, password, stream):
    if not authorised(user, password):
        abort(403)
    try:
        mid = int(stream.split(".")[0])
        return redirect(movies[mid]["url"])
    except (ValueError, KeyError):
        abort(404)

@app.route("/series/<user>/<password>/<stream>")
def series(user, password, stream):
    if not authorised(user, password):
        abort(403)
    try:
        eid = int(stream.split(".")[0])
        return redirect(episodes[eid]["url"])
    except (ValueError, KeyError):
        abort(404)
