import os
import json
import hashlib
import time
from functools import lru_cache
from urllib.request import urlopen, Request
from urllib.parse import urlencode, quote
from concurrent.futures import ThreadPoolExecutor
from threading import Thread, Lock
from flask import Flask, request, jsonify, redirect, abort

app = Flask(__name__)

VERSION = "3.3"

def authorised(user, password):
    return (
        bool(os.getenv("TV_PASSWORD"))
        and user == os.getenv("TV_USERNAME")
        and password == os.getenv("TV_PASSWORD")
    )

def fetch_json(url):
    req = Request(url, headers={
        "User-Agent": "JakeTV/3.3",
        "Accept": "application/json"
    })
    with urlopen(req, timeout=10) as response:
        return json.load(response)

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

categories = {
    "2": "Classic Movies",
    "3": "Science Fiction",
    "4": "Horror",
    "5": "Comedy",
    "6": "History and Archaeology",
    "7": "Space and Science",
    "8": "Documentaries",
    "9": "Animation",
    "10": "Classic Television",
    "11": "UFO and Mysteries",
    "12": "Other Films"
}

def category(title):
    title = title.lower()

    keywords = {
        "11": ["ufo", "alien", "flying saucer"],
        "6": ["history", "ancient", "egypt", "archaeology"],
        "3": ["science fiction", "sci-fi"],
        "7": ["space", "nasa", "astronomy", "science"],
        "4": ["horror", "vampire", "monster"],
        "5": ["comedy", "comedian"],
        "9": ["cartoon", "animation", "animated"],
        "10": ["television", "tv series"],
        "8": ["documentary"],
        "2": ["classic", "feature film"]
    }

    for cid, words in keywords.items():
        if any(word in title for word in words):
            return cid

    return "12"

def stable_id(identifier):
    return int(
        hashlib.sha256(identifier.encode()).hexdigest()[:7],
        16
    ) + 1000

def open_license(value):
    if isinstance(value, list):
        return any(open_license(v) for v in value)

    value = str(value).lower().strip()

    return any(
        value.startswith(prefix)
        for prefix in (
            "https://creativecommons.org/publicdomain/",
            "http://creativecommons.org/publicdomain/",
            "https://creativecommons.org/licenses/by/",
            "http://creativecommons.org/licenses/by/",
            "https://creativecommons.org/licenses/by-sa/",
            "http://creativecommons.org/licenses/by-sa/"
        )
    )

catalogue = {
    1: {
        "name": "Playback Test",
        "url": "https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4",
        "category": "12",
        "icon": "",
        "creator": "",
        "license": "CC0"
    }
}

catalogue_time = 0
loading = False
catalogue_lock = Lock()

def check_video(url):
    try:
        req = Request(url, headers={
            "User-Agent": "JakeTV/3.3",
            "Range": "bytes=0-1023"
        })

        with urlopen(req, timeout=8) as response:
            content_type = response.headers.get(
                "Content-Type", ""
            ).lower()

            return (
                response.status in (200, 206)
                and (
                    "video/mp4" in content_type
                    or "application/octet-stream" in content_type
                )
            )

    except Exception:
        return False

def prepare_movie(doc):
    try:
        identifier = doc.get("identifier")

        if not identifier:
            return None

        if not open_license(doc.get("licenseurl", "")):
            return None

        data = fetch_json(
            "https://archive.org/metadata/"
            + quote(identifier, safe="")
        )

        metadata = data.get("metadata", {})

        if not open_license(metadata.get("licenseurl", "")):
            return None

        candidates = []

        for file in data.get("files", []):
            name = file.get("name", "")
            fmt = str(file.get("format", "")).lower()

            if (
                name.lower().endswith(".mp4")
                and not file.get("private")
                and (
                    "h.264" in fmt
                    or "mpeg4" in fmt
                    or "h264" in fmt
                )
            ):
                candidates.append(file)

        candidates.sort(
            key=lambda f: "h.264" in str(
                f.get("format", "")
            ).lower(),
            reverse=True
        )

        for file in candidates[:3]:
            url = (
                "https://archive.org/download/"
                + quote(identifier, safe="")
                + "/"
                + quote(file["name"], safe="/")
            )

            if not check_video(url):
                continue

            title = str(doc.get("title", identifier))
            subject = str(doc.get("subject", ""))

            return stable_id(identifier), {
                "name": title,
                "url": url,
                "category": category(title + " " + subject),
                "icon": (
                    "https://archive.org/services/img/"
                    + quote(identifier, safe="")
                ),
                "creator": str(metadata.get("creator", "")),
                "license": str(metadata.get("licenseurl", ""))
            }

    except Exception as error:
        print("Skipped video:", repr(error), flush=True)

    return None

def import_catalogue():
    global catalogue_time, loading

    try:
        params = urlencode({
            "q": "mediatype:movies AND licenseurl:[* TO *]",
            "fl[]": [
                "identifier",
                "title",
                "subject",
                "licenseurl"
            ],
            "rows": 500,
            "page": 1,
            "output": "json"
        }, doseq=True)

        data = fetch_json(
            "https://archive.org/advancedsearch.php?"
            + params
        )

        if "response" not in data:
            raise ValueError(str(data)[:500])

        docs = [
            doc for doc in data["response"]["docs"]
            if open_license(doc.get("licenseurl", ""))
        ]

        print("Checking candidates:", len(docs), flush=True)

        with ThreadPoolExecutor(max_workers=4) as executor:
            for result in executor.map(prepare_movie, docs):
                if result:
                    mid, item = result

                    with catalogue_lock:
                        catalogue[mid] = item

        print(
            "Validated movies:",
            len(catalogue) - 1,
            flush=True
        )

    except Exception as error:
        print("Import error:", repr(error), flush=True)

    finally:
        with catalogue_lock:
            catalogue_time = time.time()
            loading = False

def movies():
    global loading

    with catalogue_lock:
        if (
            not loading
            and time.time() - catalogue_time > 3600
        ):
            loading = True

            Thread(
                target=import_catalogue,
                daemon=True
            ).start()

        return dict(catalogue)

def active_categories():
    used = {
        item["category"]
        for item in movies().values()
    }

    return {
        cid: name
        for cid, name in categories.items()
        if cid in used
    }

@app.route("/")
def home():
    movies()
    return "JakeTV 3.3 is online"

@app.route("/status")
def status():
    items = movies()

    return jsonify({
        "version": VERSION,
        "movies": len(items) - 1,
        "loading": loading
    })

@app.route("/player_api.php")
def api():
    user = request.args.get("username")
    password = request.args.get("password")

    if not authorised(user, password):
        return jsonify({"user_info": {"auth": 0}})

    action = request.args.get("action", "")
    selected = request.args.get("category_id")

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

    if action == "get_short_epg":
        return jsonify({"epg_listings": []})

    if action == "get_vod_categories":
        return jsonify([
            {
                "category_id": cid,
                "category_name": name,
                "parent_id": 0
            }
            for cid, name in active_categories().items()
        ])

    if action == "get_vod_streams":
        return jsonify([
            {
                "num": n,
                "name": item["name"],
                "stream_id": mid,
                "stream_type": "movie",
                "stream_icon": item["icon"],
                "category_id": item["category"],
                "container_extension": "mp4",
                "rating": "",
                "added": "1767225600",
                "direct_source": item["url"]
            }
            for n, (mid, item) in enumerate(movies().items(), 1)
            if not selected or selected == item["category"]
        ])

    if action == "get_vod_info":
        mid = request.args.get("vod_id", type=int)
        item = movies().get(mid)

        if not item:
            return jsonify({})

        return jsonify({
            "info": {
                "name": item["name"],
                "plot": (
                    "Creator: " + item["creator"]
                    + " License: " + item["license"]
                ),
                "movie_image": item["icon"],
                "cover_big": item["icon"]
            },
            "movie_data": {
                "stream_id": mid,
                "name": item["name"],
                "category_id": item["category"],
                "container_extension": "mp4",
                "direct_source": item["url"]
            }
        })

    if action == "get_series_categories":
        return jsonify([{
            "category_id": "20",
            "category_name": "Video Collections",
            "parent_id": 0
        }])

    if action == "get_series":
        return jsonify([
            {
                "num": int(cid),
                "name": name + " Collection",
                "series_id": int(cid),
                "cover": "",
                "plot": "Openly licensed videos",
                "category_id": "20",
                "rating": "",
                "last_modified": "1767225600"
            }
            for cid, name in active_categories().items()
        ])

    if action == "get_series_info":
        sid = request.args.get("series_id")

        if sid not in categories:
            return jsonify({})

        entries = [
            (mid, item)
            for mid, item in movies().items()
            if item["category"] == sid
        ]

        return jsonify({
            "info": {
                "name": categories[sid] + " Collection",
                "cover": "",
                "category_id": "20"
            },
            "seasons": [{
                "season_number": 1,
                "name": "Collection",
                "episode_count": len(entries)
            }],
            "episodes": {
                "1": [
                    {
                        "id": str(mid),
                        "episode_num": n,
                        "title": item["name"],
                        "container_extension": "mp4",
                        "season": 1,
                        "info": {
                            "movie_image": item["icon"],
                            "plot": (
                                item["creator"] + " "
                                + item["license"]
                            )
                        },
                        "direct_source": item["url"]
                    }
                    for n, (mid, item) in enumerate(entries, 1)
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
@app.route("/series/<user>/<password>/<stream>")
def video(user, password, stream):
    if not authorised(user, password):
        abort(403)

    try:
        mid = int(stream.split(".")[0])

    except ValueError:
        abort(404)

    item = movies().get(mid)

    if not item:
        abort(404)

    return redirect(item["url"])
