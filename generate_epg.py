#!/usr/bin/env python3
"""Generate a clean Italian XMLTV guide from Xtream Codes API EPG data.

Credentials come from environment variables only:
  XTREAM_BASE (e.g. http://host), XTREAM_USER, XTREAM_PASS
Output: guide.xml (and guide.xml.gz) in the current directory or OUTPUT_DIR.
"""
import base64
import concurrent.futures
import gzip
import json
import os
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

BASE = os.environ["XTREAM_BASE"].rstrip("/")
USER = os.environ["XTREAM_USER"]
PASS = os.environ["XTREAM_PASS"]
OUT_DIR = os.environ.get("OUTPUT_DIR", ".")
DAYS_AHEAD = int(os.environ.get("DAYS_AHEAD", "7"))
DAYS_BACK = int(os.environ.get("DAYS_BACK", "5"))
# Italian categories are those listed before the foreign block starts.
FOREIGN_START = "1 Deutschland Locale"


def api(action=None, **extra):
    params = {"username": USER, "password": PASS}
    if action:
        params["action"] = action
    params.update(extra)
    url = f"{BASE}/player_api.php?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def b64(text):
    if not text:
        return ""
    try:
        return base64.b64decode(text).decode("utf-8", "replace").strip()
    except Exception:
        return text


def parse_ts(value):
    # Xtream returns unix timestamps as strings in start_timestamp/stop_timestamp
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except Exception:
        return None


def fmt(dt):
    # Match the provider guide format: Europe/Rome local time with offset
    # (+0100 winter / +0200 summer). Some players build the catch-up
    # (timeshift) request from the programme start string, so the local
    # wall-clock time must match the server timezone.
    from zoneinfo import ZoneInfo
    local = dt.astimezone(ZoneInfo("Europe/Rome"))
    return local.strftime("%Y%m%d%H%M%S %z")


def main():
    categories = api("get_live_categories")
    names = [c["category_name"].strip() for c in categories]
    italian_ids = set()
    for c in categories:
        if c["category_name"].strip() == FOREIGN_START:
            break
        italian_ids.add(c["category_id"])
    if not italian_ids:
        italian_ids = {c["category_id"] for c in categories}

    streams = api("get_live_streams")
    italian = [s for s in streams if s.get("category_id") in italian_ids]

    # One representative stream per EPG channel id
    reps = {}
    for s in italian:
        epg_id = (s.get("epg_channel_id") or "").strip()
        if epg_id and epg_id not in reps:
            reps[epg_id] = s
    print(f"Italian streams: {len(italian)}, unique EPG ids: {len(reps)}", file=sys.stderr)

    now = datetime.now(timezone.utc)
    window_start = now - timedelta(days=DAYS_BACK)
    window_end = now + timedelta(days=DAYS_AHEAD)

    def fetch(item):
        epg_id, stream = item
        try:
            data = api("get_simple_data_table", stream_id=stream["stream_id"])
            listings = data.get("epg_listings") or []
        except Exception as e:
            print(f"WARN {epg_id}: {e}", file=sys.stderr)
            listings = []
        programmes = []
        for p in listings:
            start = parse_ts(p.get("start_timestamp"))
            stop = parse_ts(p.get("stop_timestamp"))
            if not start or not stop:
                continue
            if stop < window_start or start > window_end:
                continue
            title = b64(p.get("title"))
            if not title:
                continue
            programmes.append({
                "start": start, "stop": stop, "title": title,
                "desc": b64(p.get("description")),
            })
        programmes.sort(key=lambda x: x["start"])
        # de-duplicate identical slots
        seen, unique = set(), []
        for p in programmes:
            key = (p["start"], p["stop"], p["title"])
            if key not in seen:
                seen.add(key)
                unique.append(p)
        return epg_id, stream, unique

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(fetch, sorted(reps.items())):
            results.append(res)

    tv = ET.Element("tv", {"generator-info-name": "epg-maxplayer"})
    total_programmes = 0
    channels_with_programmes = 0
    for epg_id, stream, programmes in results:
        ch = ET.SubElement(tv, "channel", {"id": epg_id})
        dn = ET.SubElement(ch, "display-name")
        dn.text = stream.get("name") or epg_id
        if stream.get("stream_icon"):
            ET.SubElement(ch, "icon", {"src": stream["stream_icon"]})
        if programmes:
            channels_with_programmes += 1
    for epg_id, stream, programmes in results:
        for p in programmes:
            pr = ET.SubElement(tv, "programme", {
                "start": fmt(p["start"]), "stop": fmt(p["stop"]), "channel": epg_id,
            })
            t = ET.SubElement(pr, "title", {"lang": "it"})
            t.text = p["title"]
            if p["desc"]:
                d = ET.SubElement(pr, "desc", {"lang": "it"})
                d.text = p["desc"]
            total_programmes += 1

    os.makedirs(OUT_DIR, exist_ok=True)
    xml_bytes = ET.tostring(tv, encoding="utf-8", xml_declaration=True)
    out_xml = os.path.join(OUT_DIR, "guide.xml")
    with open(out_xml, "wb") as f:
        f.write(xml_bytes)
    with gzip.open(out_xml + ".gz", "wb") as f:
        f.write(xml_bytes)
    print(f"Channels: {len(results)} ({channels_with_programmes} with programmes), "
          f"programmes: {total_programmes}, size: {len(xml_bytes)} bytes", file=sys.stderr)


if __name__ == "__main__":
    main()
