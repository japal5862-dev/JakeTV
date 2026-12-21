
import os
import re
import json
import time
import hashlib
from threading import Thread, RLock
from urllib.request import Request, urlopen
from urllib.parse import urlencode, quote
from concurrent.futures import ThreadPoolExecutor
from flask import Flask, request, jsonify, redirect, abort

app = Flask(__name__)

VERSION = "5.5.1"
TARGET = 500
PAGE_SIZE = 250
MAX_PAGES = 80
REFRESH = 86400

LIVE_SOURCE = "https://iptv-org.github.io/iptv/index.m3u"

LIVE = {}
MOVIES = {}
SERIES = {}

LOCK = RLock()

STATE = {
    "loading": False,
    "updated": 0,
    "checked": 0,
    "page": 0,
    "error": ""
}

def uid(value):
    return int(hashlib.sha256(
        value.encode()
    ).hexdigest()[:7], 16) + 1000

def authorised(user, password):
    return (
        bool(os.getenv("TV_PASSWORD"))
        and user == os.getenv("TV_USERNAME")
        and password == os.getenv("TV_PASSWORD")
    )

def fetch(url, timeout=25):
    req = Request(url, headers={
        "User-Agent": "JakeTV/5.0"
    })
    with urlopen(req, timeout=timeout) as response:
        return response.read()

def fetch_json(url):
    return json.loads(fetch(url))

def attr(line, key):
    match = re.search(
        key + r'="([^"]*)"', line
    )
    return match.group(1) if match else ""

def genre(text):
    text = text.lower()

    groups = {
        "UFO and Mysteries": [
            "ufo", "ancient aliens",
            "paranormal", "flying saucer"
        ],
        "History and Archaeology": [
            "history", "archaeology", "egypt",
            "pyramid", "ancient", "civilization",
            "mayan", "inca", "aztec"
        ],
        "Action and Adventure": [
            "action", "adventure", "martial arts"
        ],
        "Science Fiction": [
            "science fiction", "sci-fi"
        ],
        "Horror": [
            "horror", "zombie", "vampire"
        ],
        "Comedy": [
            "comedy", "comedian", "humor"
        ],
        "Crime and Thriller": [
            "crime", "thriller", "detective"
        ],
        "Western": [
            "western", "cowboy"
        ],
        "Animation": [
            "animation", "cartoon"
        ],
        "War and Military": [
            "military", "world war", "war film"
        ],
        "Nature and Wildlife": [
            "wildlife", "nature", "animals"
        ],
        "Space and Science": [
            "space", "nasa", "astronomy", "science"
        ],
        "Technology": [
            "technology", "engineering"
        ],
        "Documentaries": [
            "documentary"
        ],
        "Romance": [
            "romance", "romantic"
        ],
        "Drama": [
            "drama"
        ],
        "Classic Television": [
            "television", "tv series"
        ],
        "Classic Movies": [
            "classic", "silent film", "feature film"
        ],
        "Music": [
            "music", "concert"
        ],
        "Education": [
            "education", "educational", "tutorial"
        ]
    }

    for group, words in groups.items():
        if any(word in text for word in words):
            return group

    return "Other Videos"

def parse_live(text, output, seen, force_uk=False):
    info = ""

    for line in text.splitlines():
        line = line.strip()

        if line.startswith("#EXTINF"):
            info = line

        elif line.startswith(("http://", "https://")):
            if not info:
                continue

            current = info
            info = ""

            if line in seen:
                continue

            if "password=" in line or "username=" in line:
                continue

            name = current.rsplit(",", 1)[-1].strip()
            group = attr(current, "group-title")
            group = group or "General TV"

            tvg = attr(current, "tvg-id")

            if "." in tvg:
                country = tvg.rsplit(".", 1)[-1]

                if len(country) == 2:
                    group = country.upper() + " | " + group

            if force_uk or tvg.lower().endswith((".uk", ".gb")) or group.upper().startswith(("UK |", "GB |")):
                label = group.lower()
                kinds = (("sport", "Sports"), ("news", "News"), ("document", "Documentaries"), ("movie", "Movies"), ("kids", "Kids"), ("music", "Music"))
                kind = next((v for k, v in kinds if k in label), "Entertainment")
                group = "01 UK | " + kind

            sid = uid("live:" + line)

            output[sid] = {
                "name": name,
                "url": line,
                "group": group,
                "icon": attr(current, "tvg-logo"),
                "epg": tvg
            }

            seen.add(line)

def load_live():
    output = {}
    seen = set()

    try:
        data = fetch("https://iptv-org.github.io/iptv/countries/uk.m3u").decode("utf-8", errors="replace")
        parse_live(data, output, seen, force_uk=True)
    except Exception as error:
        STATE["error"] = "UK playlist: " + str(error)[:250]

    try:
        with open(
            "JakeTV.m3u",
            encoding="utf-8-sig"
        ) as file:
            parse_live(file.read(), output, seen)
    except Exception:
        pass

    try:
        data = fetch(LIVE_SOURCE).decode(
            "utf-8", errors="replace"
        )
        parse_live(data, output, seen)

    except Exception as error:
        STATE["error"] = str(error)[:300]

    if output:
        with LOCK:
            LIVE.clear()
            LIVE.update(output)

def open_license(value):
    if isinstance(value, list):
        return any(open_license(v) for v in value)

    value = str(value).lower().strip()
    value = value.replace("http://", "https://")

    return value.startswith((
        "https://creativecommons.org/publicdomain/",
        "https://creativecommons.org/licenses/by/",
        "https://creativecommons.org/licenses/by-sa/"
    ))

def playable(url):
    try:
        req = Request(url, headers={
            "User-Agent": "JakeTV/5.0",
            "Range": "bytes=0-1023"
        })

        with urlopen(req, timeout=10) as response:
            content = response.headers.get(
                "Content-Type", ""
            ).lower()

            return (
                response.status in (200, 206)
                and (
                    "video/mp4" in content
                    or "application/octet-stream" in content
                )
            )

    except Exception:
        return False

def prepare_video(doc):
    try:
        ident = doc["identifier"]

        if not open_license(doc.get("licenseurl")):
            return None

        mid = uid("video:" + ident)

        with LOCK:
            if mid in MOVIES:
                return None

        data = fetch_json(
            "https://archive.org/metadata/"
            + quote(ident, safe="")
        )

        meta = data.get("metadata", {})

        if not open_license(meta.get("licenseurl")):
            return None

        candidates = []

        for file in data.get("files", []):
            name = file.get("name", "")
            fmt = str(file.get("format", "")).lower()

            if (
                name.lower().endswith(".mp4")
                and not file.get("private")
                and any(x in fmt for x in (
                    "h.264", "h264", "mpeg4"
                ))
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
                + quote(ident, safe="")
                + "/"
                + quote(file["name"], safe="/")
            )

            if not playable(url):
                continue

            title = str(doc.get("title", ident))

            item = {
                "name": title,
                "url": url,
                "group": genre(
                    title + " " + str(meta.get("subject", ""))
                ),
                "icon": (
                    "https://archive.org/services/img/"
                    + quote(ident, safe="")
                ),
                "plot": str(
                    meta.get("description", "")
                )[:1000],
                "creator": str(meta.get("creator", "")),
                "license": str(meta.get("licenseurl", "")),
                "series": "",
                "season": 1,
                "episode": 0
            }

            match = re.search(
                r"(.+?)\s*[-_. ]*(?:S|Season\s*)(\d{1,2})\s*[-_. ]*(?:E|Episode\s*)(\d{1,3})",
                title,
                re.I
            )

            if not match:
                match = re.search(r"(.+?)\s*[-_. ]+(\d{1,2})x(\d{1,3})\b", title, re.I)

            if match:
                item["series"] = match.group(1).strip()
                item["season"] = int(match.group(2))
                item["episode"] = int(match.group(3))

            else:
                show = meta.get("series")
                episode = meta.get("episode")

                if isinstance(show, str) and episode:
                    try:
                        item["series"] = show
                        item["episode"] = int(episode)
                        item["season"] = int(
                            meta.get("season", 1)
                        )
                    except (ValueError, TypeError):
                        item["series"] = ""

            return mid, item

    except Exception:
        return None

    return None

def add_video(mid, item):
    with LOCK:
        if len(MOVIES) >= TARGET:
            return

        MOVIES[mid] = item

        if item["series"]:
            sid = uid(
                "series:" + item["series"].lower()
            )

            SERIES.setdefault(sid, {
                "name": item["series"],
                "group": item["group"],
                "icon": item["icon"],
                "episodes": {}
            })

            SERIES[sid]["episodes"][mid] = item


def catalogue_request(query="", payload=None):
    base = os.getenv("SUPABASE_URL", "").rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    if not base or not key:
        return None
    headers = {"apikey": key, "Content-Type": "application/json",
               "Prefer": "resolution=merge-duplicates,return=minimal"}
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = "Bearer " + key
    req = Request(base + "/rest/v1/jaketv_catalogue" + query,
                  data=json.dumps(payload).encode() if payload is not None else None,
                  headers=headers)
    with urlopen(req, timeout=20) as response:
        raw = response.read()
        return json.loads(raw) if raw else True

def save_catalogue():
    try:
        with LOCK:
            data = {"live": LIVE.copy(), "movies": MOVIES.copy(), "quality_schema": 1}
        result = catalogue_request("?on_conflict=id", {"id": 1, "data": data})
        STATE["cache"] = "saved" if result else "not configured"
    except Exception as error:
        STATE["cache"] = "write failed: " + type(error).__name__

def restore_catalogue():
    try:
        rows = catalogue_request("?id=eq.1&select=data")
        if not rows:
            return
        data = rows[0]["data"]
        with LOCK:
            LIVE.update({int(k): v for k, v in data.get("live", {}).items()})
            for k, item in (data.get("movies", {}) if data.get("quality_schema") == 1 else {}).items():
                add_video(int(k), item)
        STATE["cache"] = "restored"
    except Exception as error:
        STATE["cache"] = "read failed: " + type(error).__name__


def refresh():
    try:
        if not MOVIES:
            restore_catalogue()
        load_live()
        save_catalogue()

        STATE["error"] = ""
        load_curated_films()

    except Exception as error:
        STATE["error"] = str(error)[:300]

    finally:
        save_catalogue()
        with LOCK:
            STATE["updated"] = time.time()
            STATE["loading"] = False

def ensure_loaded():
    with LOCK:
        if (
            not STATE["loading"]
            and time.time() - STATE["updated"] > (max(300, STATE.get("retry_delay", 300)) if STATE.get("error") else REFRESH)
        ):
            STATE["loading"] = True

            Thread(
                target=refresh,
                daemon=True
            ).start()

def snapshot(items):
    with LOCK:
        return dict(items)

def category_id(group):
    return str(uid("category:" + group))

def categories(items):
    groups = sorted({
        item["group"]
        for item in items.values()
    })

    groups.sort(key=lambda group: (not group.upper().startswith(("01 UK |", "UK |", "GB |")), group.casefold()))

    return [
        {
            "category_id": category_id(group),
            "category_name": group,
            "parent_id": 0
        }
        for group in groups
    ]

def selected(item, category):
    return (
        not category
        or category == "0"
        or category == category_id(item["group"])
    )

def description(item):
    return (
        item.get("plot", "")
        + " Creator: "
        + item.get("creator", "")
        + " License: "
        + item.get("license", "")
    )

@app.route("/")
def home():
    ensure_loaded()
    return f"JakeTV {VERSION} Ultimate Edition is online"

@app.route("/status")
def status():
    ensure_loaded()

    return jsonify({
        "version": VERSION,
        "live_channels": len(LIVE),
        "videos": len(MOVIES),
        "series": len(SERIES),
        "target": TARGET,
        "loading": STATE["loading"],
        "checked": STATE["checked"],
        "page": STATE["page"],
        "last_error": STATE["error"],
        "catalogue_cache": STATE.get("cache", "pending")
    })

@app.route("/player_api.php")
def api():
    user = request.args.get("username")
    password = request.args.get("password")

    if not authorised(user, password):
        return jsonify({
            "user_info": {"auth": 0}
        })

    ensure_loaded()

    ensure_epg()
    action = request.args.get("action", "")
    cat = request.args.get("category_id")

    if action == "get_live_categories":
        return jsonify(categories(snapshot(LIVE)))

    if action == "get_live_streams":
        return jsonify([
            {
                "num": n,
                "name": item["name"],
                "stream_id": sid,
                "stream_type": "live",
                "stream_icon": item["icon"],
                "category_id": category_id(item["group"]),
                "epg_channel_id": item["epg"],
                "direct_source": item["url"]
            }
            for n, (sid, item) in enumerate(
                snapshot(LIVE).items(), 1
            )
            if selected(item, cat)
        ])

    if action in (
        "get_short_epg",
        "get_simple_data_table"
    ):
        return epg_response()

    if action == "get_vod_categories":
        return jsonify(categories(snapshot(MOVIES)))

    if action == "get_vod_streams":
        return jsonify([
            {
                "num": n,
                "name": item["name"],
                "stream_id": mid,
                "stream_type": "movie",
                "stream_icon": item["icon"],
                "category_id": category_id(item["group"]),
                "container_extension": "mp4",
                "rating": "",
                "added": "1767225600",
                "direct_source": item["url"]
            }
            for n, (mid, item) in enumerate(
                snapshot(MOVIES).items(), 1
            )
            if selected(item, cat)
        ])

    if action == "get_vod_info":
        mid = request.args.get("vod_id", type=int)
        item = snapshot(MOVIES).get(mid)

        if not item:
            return jsonify({})

        return jsonify({
            "info": {
                "name": item["name"],
                "plot": description(item),
                "movie_image": item["icon"],
                "cover_big": item["icon"]
            },
            "movie_data": {
                "stream_id": mid,
                "name": item["name"],
                "category_id": category_id(item["group"]),
                "container_extension": "mp4",
                "direct_source": item["url"]
            }
        })

    if action == "get_series_categories":
        return jsonify(categories(snapshot(SERIES)))

    if action == "get_series":
        return jsonify([
            {
                "num": n,
                "name": item["name"],
                "series_id": sid,
                "cover": item["icon"],
                "plot": "Openly licensed television series",
                "category_id": category_id(item["group"]),
                "rating": "",
                "last_modified": "1767225600"
            }
            for n, (sid, item) in enumerate(
                snapshot(SERIES).items(), 1
            )
            if selected(item, cat)
        ])

    if action == "get_series_info":
        sid = request.args.get("series_id", type=int)

        with LOCK:
            show = SERIES.get(sid)

            if not show:
                return jsonify({})

            entries = list(show["episodes"].items())

        episodes = {}

        for mid, item in sorted(
            entries,
            key=lambda x: (
                x[1]["season"],
                x[1]["episode"]
            )
        ):
            season = str(item["season"])

            episodes.setdefault(season, []).append({
                "id": str(mid),
                "episode_num": item["episode"],
                "title": item["name"],
                "container_extension": "mp4",
                "season": item["season"],
                "info": {
                    "movie_image": item["icon"],
                    "plot": description(item)
                },
                "direct_source": item["url"]
            })

        return jsonify({
            "info": {
                "name": show["name"],
                "cover": show["icon"],
                "category_id": category_id(show["group"])
            },
            "seasons": [
                {
                    "season_number": int(season),
                    "name": "Season " + season,
                    "episode_count": len(items)
                }
                for season, items in episodes.items()
            ],
            "episodes": episodes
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
            "allowed_output_formats": [
                "m3u8", "ts"
            ]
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
def play_live(user, password, stream):
    if not authorised(user, password):
        abort(403)

    try:
        sid = int(stream.split(".")[0])
    except ValueError:
        abort(404)

    item = snapshot(LIVE).get(sid)

    if not item:
        abort(404)

    return redirect(item["url"])

@app.route("/movie/<user>/<password>/<stream>")
@app.route("/series/<user>/<password>/<stream>")
def play_video(user, password, stream):
    if not authorised(user, password):
        abort(403)

    try:
        mid = int(stream.split(".")[0])
    except ValueError:
        abort(404)

    item = snapshot(MOVIES).get(mid)

    if not item:
        abort(404)

    return redirect(item["url"])

@app.route("/get.php")
def playlist():
    user = request.args.get("username")
    password = request.args.get("password")

    if not authorised(user, password):
        abort(403)

    ensure_loaded()

    lines = ["#EXTM3U"]

    for item in snapshot(LIVE).values():
        name = item["name"].replace("\n", " ")
        group = item["group"].replace('"', "")
        icon = item["icon"].replace('"', "")

        epg = item.get("epg", "").replace('"', "")
        lines.append(
            f'#EXTINF:-1 tvg-id="{epg}" tvg-logo="{icon}" '
            f'group-title="{group}",{name}'
        )

        lines.append(item["url"])

    return app.response_class(
        "\n".join(lines),
        mimetype="audio/x-mpegurl"
    )

# Independent XMLTV cache; only exact channel IDs are matched.
import gzip
import base64
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

EPG_LOCK = RLock()
EPG = {"xml": b"", "programmes": {}, "updated": 0, "loading": False, "error": ""}

def refresh_epg():
    try:
        source = os.getenv("EPG_SOURCE", "https://raw.githubusercontent.com/dp247/Freeview-EPG/master/epg.xml")
        raw = fetch(source, timeout=60)
        if raw.startswith(b"\x1f\x8b"):
            raw = gzip.decompress(raw)
        root = ET.fromstring(raw)
        if root.tag != "tv":
            raise ValueError("Not an XMLTV guide")
        aliases = {}
        for ch in root.findall("channel"):
            cid = ch.get("id", "").casefold()
            for name in ch.findall("display-name"):
                key = epg_normalize(name.text or "")
                if key:
                    aliases.setdefault(key, set()).add(cid)
        programmes = {}
        for p in root.findall("programme"):
            try:
                start = int(datetime.strptime(p.get("start", ""), "%Y%m%d%H%M%S %z").timestamp())
                stop = int(datetime.strptime(p.get("stop", ""), "%Y%m%d%H%M%S %z").timestamp())
            except ValueError:
                continue
            if stop <= time.time():
                continue
            channel = p.get("channel", "")
            programmes.setdefault(channel.casefold(), []).append((start, stop, p))
        for entries in programmes.values():
            entries.sort(key=lambda e: e[0])
        with EPG_LOCK:
            EPG.update(xml=raw, programmes=programmes, aliases=aliases, updated=time.time(), error="")
    except Exception as error:
        with EPG_LOCK:
            EPG.update(error=str(error)[:200], updated=time.time())
    finally:
        with EPG_LOCK:
            EPG["loading"] = False

def ensure_epg():
    with EPG_LOCK:
        if not EPG["loading"] and time.time() - EPG["updated"] > (21600 if EPG["xml"] else 300):
            EPG["loading"] = True
            Thread(target=refresh_epg, daemon=True).start()

def epg_normalize(name):
    name = re.sub(r"\[[^\]]*\]|\(\d{3,4}p\)", "", name.casefold())
    return re.sub(r"[^a-z0-9]", "", name)

def epg_match(item):
    channel = item.get("epg", "").casefold()
    programmes = EPG["programmes"]
    if channel in programmes:
        return channel
    if not item.get("group", "").startswith("01 UK |"):
        return ""
    match = re.fullmatch(r"([a-z0-9]+)\.(?:uk|gb)(?:@([a-z0-9]+))?", channel)
    if match:
        base, region = match.groups()
        region = region or ""
        if region in ("sd", "hd", "uk"):
            region = ""
        for candidate in (base + region + ".uk", base + region + "hd.uk"):
            if candidate in programmes:
                return candidate
    key = epg_normalize(item.get("name", ""))
    for candidate in (key, re.sub(r"(?:uk)?(?:hd|sd)$", "", key)):
        matches = EPG.get("aliases", {}).get(candidate, set())
        valid = matches.intersection(programmes)
        if len(valid) == 1:
            return next(iter(valid))
    return ""

def epg_response():
    ensure_epg()
    item = snapshot(LIVE).get(request.args.get("stream_id", type=int), {})
    channel = item.get("epg", "")
    limit = max(1, min(100, request.args.get("limit", default=4, type=int)))
    with EPG_LOCK:
        entries = list(EPG["programmes"].get(epg_match(item), []))
    def enc(value):
        return base64.b64encode(value.encode("utf-8")).decode("ascii")
    rows = []
    for start, stop, p in entries:
        if stop <= time.time():
            continue
        rows.append({"id": str(uid(channel + str(start))), "epg_id": channel,
                     "channel_id": channel, "title": enc(p.findtext("title", "")),
                     "description": enc(p.findtext("desc", "")),
                     "start": datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                     "end": datetime.fromtimestamp(stop, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                     "start_timestamp": str(start), "stop_timestamp": str(stop),
                     "now_playing": int(start <= time.time() < stop), "has_archive": 0})
        if len(rows) >= limit:
            break
    return jsonify({"epg_listings": rows})

@app.route("/xmltv.php")
def xmltv():
    if not authorised(request.args.get("username"), request.args.get("password")):
        abort(403)
    ensure_epg()
    with EPG_LOCK:
        raw = EPG["xml"]
    if not raw:
        return app.response_class("<tv/>", mimetype="application/xml", status=503)
    return app.response_class(raw, mimetype="application/xml")

@app.route("/epg-status")
def epg_status():
    ensure_loaded()
    ensure_epg()
    with EPG_LOCK:
        ids = set(EPG["programmes"])
        result = {"loading": EPG["loading"], "updated": EPG["updated"],
                  "guide_channels": len(ids), "error": EPG["error"]}
    live = snapshot(LIVE)
    with EPG_LOCK:
        result["matched_streams"] = sum(bool(epg_match(i)) for i in live.values())
    return jsonify(result)

@app.route("/epg-diagnostics")
def epg_diagnostics():
    ensure_loaded()
    ensure_epg()
    live = snapshot(LIVE)
    uk = [i for i in live.values() if i.get("group", "").startswith("01 UK |") or i.get("epg", "").lower().endswith((".uk", ".gb"))]
    with EPG_LOCK:
        aliases = EPG.get("aliases", {})
        guide = sorted(EPG["programmes"])
        return jsonify({
            "live_loading": STATE["loading"],
            "epg_loading": EPG["loading"],
            "uk_count": len(uk),
            "uk_sample": [{"name": i.get("name"), "id": i.get("epg")} for i in uk[:40]],
            "guide_ids": guide[:40],
            "guide_names": sorted(aliases)[:60],
            "matched_uk": sum(bool(epg_match(i)) for i in uk)
        })

def load_curated_films():
    # Use Wikidata film metadata to select documented feature films.
    query = """SELECT DISTINCT ?film ?filmLabel ?archive ?minutes WHERE {
      ?film wdt:P31 wd:Q11424; wdt:P2047 ?minutes; wdt:P57 ?director;
            wdt:P724 ?archive; wdt:P161 ?actor.
      FILTER(?minutes >= 60)
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
    } LIMIT 2000"""
    url = "https://query.wikidata.org/sparql?" + urlencode({"query": query, "format": "json"})
    req = Request(url, headers={"User-Agent": "JakeTV/5.5 (personal film catalogue)", "Accept": "application/sparql-results+json"})
    from urllib.error import HTTPError
    try:
        with urlopen(req, timeout=90) as response:
            rows = json.load(response)["results"]["bindings"]
    except HTTPError as error:
        if error.code == 429:
            retry = error.headers.get("Retry-After", "300")
            try:
                STATE["retry_delay"] = max(300, int(retry))
            except ValueError:
                from email.utils import parsedate_to_datetime
                try:
                    STATE["retry_delay"] = max(300, int(parsedate_to_datetime(retry).timestamp() - time.time()))
                except (ValueError, TypeError, OverflowError):
                    STATE["retry_delay"] = 600
        raise
    STATE["retry_delay"] = 300
    seen = set()
    for row in rows:
        if len(MOVIES) >= TARGET:
            break
        ident = row["archive"]["value"]
        film = row["film"]["value"]
        if film in seen:
            continue
        try:
            meta = fetch_json("https://archive.org/metadata/" + quote(ident, safe="")).get("metadata", {})
            # Explicit worldwide reusable CC licenses only; US-only public domain is insufficient.
            license_value = str(meta.get("licenseurl", "")).lower().replace("http://", "https://")
            if not license_value.startswith(("https://creativecommons.org/licenses/by/", "https://creativecommons.org/licenses/by-sa/", "https://creativecommons.org/publicdomain/zero/")):
                continue
            result = prepare_video({"identifier": ident, "title": row["filmLabel"]["value"], "licenseurl": meta.get("licenseurl")})
            STATE["checked"] += 1
            if result:
                mid, item = result
                item["series"] = ""
                add_video(mid, item)
                seen.add(film)
                if len(MOVIES) % 10 == 0:
                    save_catalogue()
        except Exception:
            continue
