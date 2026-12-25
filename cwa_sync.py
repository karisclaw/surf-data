#!/usr/bin/env python3
"""把中央氣象署的浮標觀測與潮汐預報整理成小工具可讀的公開檔案 data/latest.json。

主跑（GitHub Actions）：python3 cwa_sync.py
    授權碼取自環境變數 CWA_API_KEY（存放於 GitHub Secrets）。
備援（Mac mini）：python3 cwa_sync.py --backup 帳號/儲存庫
    授權碼與 GitHub 權杖取自 macOS 鑰匙圈；只有公開檔案超過 90 分鐘未更新時才上傳。

輸出檔與執行訊息都不含授權碼。只使用 Python 標準函式庫（3.9 以上）。
資料來源：交通部中央氣象署氣象資料開放平臺。
"""
import base64
import json
import math
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BEACHES = [
    {"name": "基隆外木山", "lat": 25.17, "lon": 121.71},
    {"name": "馬祖塘后", "lat": 26.23, "lon": 120.01},
    {"name": "新北中角灣", "lat": 25.24, "lon": 121.64},
    {"name": "宜蘭外澳", "lat": 24.88, "lon": 121.84},
    {"name": "臺東金樽", "lat": 22.96, "lon": 121.3},
    {"name": "屏東佳樂水", "lat": 21.99, "lon": 120.85},
    {"name": "臺南漁光島", "lat": 22.98, "lon": 120.15},
]
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "latest.json")
CWA = "https://opendata.cwa.gov.tw"
TPE = timezone(timedelta(hours=8))
HOUR = 3600 * 1000
MAX_WAVE_KM = 60          # 超過此距離的浮標不採用
FRESH_HOURS = 3           # 觀測值超過 3 小時視為過期
BACKUP_AFTER_MIN = 90     # 公開檔案超過此時間未更新，備援才接手


class SyncError(Exception):
    """訊息不含網址，避免授權碼出現在紀錄中。"""


def http(url, label, headers=None, method="GET", body=None, tries=3):
    for n in range(tries):
        try:
            req = urllib.request.Request(url, data=body, method=method, headers={"User-Agent": "surf-tide-widget", **(headers or {})})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            problem = f"{label}：HTTP {e.code}"
            if e.code in (400, 401, 403, 404, 409, 422):
                break
        except (urllib.error.URLError, OSError) as e:
            problem = f"{label}：連線失敗（{type(getattr(e, 'reason', e)).__name__}）"
        if n + 1 < tries:
            time.sleep(10 * (n + 1))
    raise SyncError(problem) from None


def dataset(key, name):
    """先用 REST 介面，失敗或內容不符時改用檔案下載介面。"""
    q = urllib.parse.urlencode({"Authorization": key, "format": "JSON"})
    problem = None
    for path in (f"/api/v1/rest/datastore/{name}?{q}", f"/fileapi/v1/opendataapi/{name}?{q}&downloadType=WEB"):
        try:
            data = json.loads(http(CWA + path, name))
            if find(data, "Location") is not None:
                return data
            problem = SyncError(f"{name}：回應中沒有 Location")
        except SyncError as e:
            problem = e
        except ValueError:
            problem = SyncError(f"{name}：回應不是 JSON")
    raise problem


def find(node, key):
    """不分大小寫，深度優先找出第一個名為 key 的值。"""
    if isinstance(node, dict):
        for k, v in node.items():
            if k.lower() == key.lower():
                return v
        node = list(node.values())
    if isinstance(node, list):
        for v in node:
            hit = find(v, key)
            if hit is not None:
                return hit
    return None


def as_list(v):
    return v if isinstance(v, list) else [] if v is None else [v]


def num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) and x > -90 else None
    except (TypeError, ValueError):
        return None


def ms(text):
    try:
        d = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return int((d if d.tzinfo else d.replace(tzinfo=TPE)).timestamp() * 1000)


def km(a, lat, lon):
    p, q = math.radians(a["lat"]), math.radians(lat)
    h = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(lon - a["lon"]) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def read_stations(data):
    out = {}
    for loc in as_list(find(find(data, "SeaSurfaceObs") or data, "Location")):
        s = loc.get("Station") or loc
        lat, lon = num(s.get("StationLatitude")), num(s.get("StationLongitude"))
        if s.get("StationID") and lat is not None and lon is not None:
            out[s["StationID"]] = {"name": s.get("StationName") or s["StationID"], "lat": lat, "lon": lon}
    return out


def read_waves(data):
    """每站最新一筆有浪高的觀測。"""
    out = {}
    for loc in as_list(find(find(data, "SeaSurfaceObs") or data, "Location")):
        sid = (loc.get("Station") or {}).get("StationID")
        for obs in as_list((loc.get("StationObsTimes") or {}).get("StationObsTime")):
            w, t = obs.get("WeatherElements") or {}, ms(obs.get("DateTime"))
            h = num(w.get("WaveHeight"))
            if sid and t and h is not None and h >= 0 and (sid not in out or t > out[sid]["t"]):
                out[sid] = {"t": t, "h": h, "period": num(w.get("WavePeriod")), "deg": num(w.get("WaveDirection"))}
    return out


def pick_wave(beach, stations, waves, now):
    near = []
    for sid, w in waves.items():
        s = stations.get(sid)
        if s and -HOUR <= now - w["t"] <= FRESH_HOURS * HOUR:
            d = km(beach, s["lat"], s["lon"])
            if d <= MAX_WAVE_KM:
                near.append((d, sid, s, w))
    if not near:
        return None
    d, sid, s, w = min(near, key=lambda x: x[0])
    return {"station": s["name"], "id": sid, "km": round(d), **w}


def read_tides(data):
    places = []
    for item in as_list(find(data, "TideForecasts")):
        for loc in as_list(item.get("Location") if isinstance(item, dict) else None):
            lat, lon = num(loc.get("Latitude")), num(loc.get("Longitude"))
            turns = []
            for day in as_list((loc.get("TimePeriods") or {}).get("Daily")):
                for x in as_list(day.get("Time")):
                    t, h = ms(x.get("DateTime")), num_tide((x.get("TideHeights") or {}).get("AboveLocalMSL"))
                    k = {"滿潮": 1, "乾潮": -1}.get(x.get("Tide"))
                    if t and h is not None and k:
                        turns.append({"t": t, "h": h, "k": k})
            if lat is not None and lon is not None and turns:
                places.append({"place": loc.get("LocationName") or "", "lat": lat, "lon": lon, "turns": sorted(turns, key=lambda p: p["t"])})
    # 氣象署潮高以公分表示；以全臺最大值判斷單位，避免日後改用公尺時出錯。
    if places and max(abs(p["h"]) for q in places for p in q["turns"]) > 20:
        for q in places:
            for p in q["turns"]:
                p["h"] = round(p["h"] / 100, 2)
    return places


def num_tide(v):   # 潮高可低於 -90 公分，不能沿用 num() 的缺值門檻
    try:
        x = float(v)
        return x if math.isfinite(x) and abs(x) < 900 else None
    except (TypeError, ValueError):
        return None


def pick_tide(beach, places, before, now):
    if not places:
        return None
    q = min(places, key=lambda p: km(beach, p["lat"], p["lon"]))
    turns = q["turns"]
    # 預報從今天開始，因此接上前一次留存的過去滿乾潮，曲線才能從凌晨畫起。
    if before and before.get("place") == q["place"]:
        turns = [p for p in before["turns"] if p["t"] < turns[0]["t"] - HOUR] + turns
    turns = [p for p in turns if now - 36 * HOUR <= p["t"] <= now + 8 * 24 * HOUR]
    return {"place": q["place"], "km": round(km(beach, q["lat"], q["lon"])), "turns": turns} if turns else None


def build(key, prev, now):
    problems, waves, stations, places = [], {}, {}, []
    try:
        stations, waves = read_stations(dataset(key, "O-B0076-001")), read_waves(dataset(key, "O-B0075-001"))
    except SyncError as e:
        problems.append(str(e))
    try:
        places = read_tides(dataset(key, "F-A0021-001"))
        if not places:
            problems.append("F-A0021-001：找不到滿乾潮欄位")
    except SyncError as e:
        problems.append(str(e))
    if len(problems) == 2:
        raise SyncError("；".join(problems))
    old = {b["name"]: b for b in (prev or {}).get("beaches", [])}
    beaches = []
    for b in BEACHES:
        was = old.get(b["name"], {})
        # 某一項失敗時沿用上次的值；觀測時間保留原樣，由小工具判斷是否過期。
        wave = pick_wave(b, stations, waves, now) or was.get("wave")
        tide = pick_tide(b, places, was.get("tide"), now) or was.get("tide")
        beaches.append({"name": b["name"], "wave": wave, "tide": tide})
        w = f"{wave['station']}（約 {wave['km']} 公里）浪高 {wave['h']} m，{clock(wave['t'])}" if wave else "無可用浮標"
        print(f"{b['name']}：{w}；潮汐：{tide['place'] if tide else '無'}")
    if not any(b["wave"] or b["tide"] for b in beaches):
        raise SyncError("沒有任何可用資料")
    for p in problems:
        print("注意：" + p)
    return {"v": 1, "at": now, "source": "交通部中央氣象署", "beaches": beaches}


def clock(t):
    return datetime.fromtimestamp(t / 1000, TPE).strftime("%m/%d %H:%M")


def keychain(service):
    r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", service, "-w"], capture_output=True, text=True)
    if r.returncode:
        raise SyncError(f"鑰匙圈中找不到 {service}，請重新執行安裝程式")
    return r.stdout.strip()


def dump(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"


def run_main(now):
    key = os.environ.get("CWA_API_KEY", "").strip()
    if not key:
        raise SyncError("找不到 CWA_API_KEY，請在 GitHub 的 Secrets 中設定")
    try:
        with open(OUT, encoding="utf-8") as f:
            prev = json.load(f)
    except (OSError, ValueError):
        prev = None
    text = dump(build(key, prev, now))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(text)
    print("已寫入 data/latest.json")


def run_backup(repo, now):
    url = f"https://api.github.com/repos/{repo}/contents/data/latest.json"
    head = {"Authorization": "Bearer " + keychain("surf-widget-github"), "Accept": "application/vnd.github+json"}
    sha = prev = None
    try:
        got = json.loads(http(url, "讀取 GitHub 檔案", head))
        sha, prev = got["sha"], json.loads(base64.b64decode(got["content"]))
    except SyncError as e:
        if "404" not in str(e):
            raise
    age = (now - prev["at"]) / 60000 if prev else None
    if age is not None and age < BACKUP_AFTER_MIN:
        print(f"{clock(now)} GitHub 主跑正常（{age:.0f} 分鐘前更新），備援不需動作")
        return
    text = dump(build(keychain("surf-widget-cwa"), prev, now))
    body = {"message": "備援更新海象資料", "content": base64.b64encode(text.encode()).decode()}
    if sha:
        body["sha"] = sha
    http(url, "上傳 GitHub 檔案", head, "PUT", json.dumps(body).encode())
    print(f"{clock(now)} 備援已接手更新")


if __name__ == "__main__":
    try:
        now_ms = int(time.time() * 1000)
        if len(sys.argv) == 3 and sys.argv[1] == "--backup":
            run_backup(sys.argv[2], now_ms)
        elif len(sys.argv) == 1:
            run_main(now_ms)
        else:
            raise SyncError("用法：cwa_sync.py [--backup 帳號/儲存庫]")
    except SyncError as err:
        print("失敗：" + str(err), file=sys.stderr)
        sys.exit(1)
