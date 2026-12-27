#!/usr/bin/env python3
"""아파트 단지의 땅 모양(필지 경계)을 브이월드에서 받아 site/data/geo/apt/ 에 저장한다.

사용법:  python3 scripts/build_apt_geo.py

인증키는 VWORLD_KEY, 키를 발급받을 때 적은 서비스 주소는 VWORLD_DOMAIN(기본 http://localhost:8765)에서 읽는다.
이미 받은 단지는 건너뛰므로 여러 번 실행해도 된다. 거래가 많은 시군구부터 받는다.

출력: {필지고유번호: [고리, ...]}  고리 = [x0, y0, dx, dy, ...] 경위도 * 1e6 정수, 첫 점 이후는 차분.
      찾지 못한 필지는 빈 배열로 남겨 다시 묻지 않는다.
"""
import json
import math
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from common import APT_GEO, TRADES, env_value, pnu_of, read_month

URL = "https://api.vworld.kr/req/data"
WORKERS = 4
BATCH = 100       # 한 번에 묻는 필지 수
TOLERANCE = 1.0  # 단순화 허용 오차(m)


class Stop(Exception):
    pass


def simplify(points):
    """Douglas-Peucker. 필지는 작으므로 평면으로 보고 계산한다."""
    kx = 111320 * math.cos(math.radians(points[0][1]))
    flat = [(x * kx, y * 110950) for x, y in points]
    far = max(range(len(flat)), key=lambda i: math.dist(flat[0], flat[i]))
    keep, stack = {0, far, len(flat) - 1}, [(0, far), (far, len(flat) - 1)]
    while stack:
        i, j = stack.pop()
        (ax, ay), (bx, by) = flat[i], flat[j]
        dd = (bx - ax) ** 2 + (by - ay) ** 2
        best, at = TOLERANCE, 0
        for k in range(i + 1, j):
            px, py = flat[k]
            t = max(0, min(1, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / dd)) if dd else 0
            d = math.hypot(px - ax - t * (bx - ax), py - ay - t * (by - ay))
            if d > best:
                best, at = d, k
        if at:
            keep.add(at)
            stack += [(i, at), (at, j)]
    return [points[i] for i in sorted(keep)]


def encode(geometry):
    polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
    rings = []
    for ring in (r for p in polygons for r in p):
        pts = [(round(x * 1e6), round(y * 1e6)) for x, y, *_ in simplify([tuple(c[:2]) for c in ring])]
        flat = [*pts[0]]
        for a, b in zip(pts, pts[1:]):
            flat += (b[0] - a[0], b[1] - a[1])
        rings.append(flat)
    return rings


def fetch(pnus, key, domain):
    """{필지고유번호: 고리들}. 찾지 못한 필지는 빈 배열."""
    query = urllib.parse.urlencode({
        "service": "data", "version": "2.0", "request": "GetFeature", "data": "LP_PA_CBND_BUBUN", "format": "json",
        "crs": "EPSG:4326", "size": 1000, "attrFilter": "pnu:in:" + ",".join(pnus), "key": key, "domain": domain})
    error = ""
    for attempt in range(4):
        if attempt:
            time.sleep(2 ** attempt)
        try:
            with urllib.request.urlopen(f"{URL}?{query}", timeout=30) as r:
                body = json.loads(r.read())["response"]
        except (OSError, ValueError, KeyError) as e:
            error = str(e).replace(key, "***")
            continue
        found = {pnu: [] for pnu in pnus}
        if body["status"] == "OK":
            for f in body["result"]["featureCollection"]["features"]:
                found[f["properties"]["pnu"]] += encode(f["geometry"])
        if body["status"] in ("OK", "NOT_FOUND"):
            return found
        code, text = body["error"]["code"], body["error"]["text"]
        if "KEY" in code or "LIMIT" in code:
            raise Stop(f"{text} ({code})")
        error = f"{text} ({code})"
    raise RuntimeError(f"{pnus[0][:5]} 조회 실패: {error}")


def main():
    key = env_value("VWORLD_KEY")
    if not key:
        sys.exit("브이월드 인증키가 없습니다. .env 파일에 VWORLD_KEY=발급받은키 를 적어 주세요.")
    domain = env_value("VWORLD_DOMAIN") or "http://localhost:8765"

    wanted, trades = defaultdict(set), Counter()
    for path in TRADES.glob("*.csv.gz"):
        for sgg, umd_code, _, jibun, *_ in read_month(path):
            if pnu := pnu_of(sgg, umd_code, jibun):
                wanted[sgg].add(pnu)
                trades[sgg] += 1

    done = {sgg: json.loads(p.read_text()) if (p := APT_GEO / f"{sgg}.json").exists() else {} for sgg in wanted}
    todo = {sgg: sorted(wanted[sgg] - done[sgg].keys()) for sgg in wanted}
    left = sum(map(len, todo.values()))
    print(f"받을 단지 필지 {left:,}개 (이미 받은 것 {sum(map(len, done.values())):,}개)", flush=True)

    def save(sgg):
        APT_GEO.mkdir(parents=True, exist_ok=True)
        path = APT_GEO / f"{sgg}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(sorted(done[sgg].items())), separators=(",", ":")))
        tmp.replace(path)

    stop = threading.Event()
    problem = []

    def work(job):
        sgg, pnus = job
        if stop.is_set():
            return sgg, {}
        try:
            return sgg, fetch(pnus, key, domain)
        except (Stop, RuntimeError) as e:
            problem.append(e)
            stop.set()
            return sgg, {}

    jobs = [(sgg, todo[sgg][i:i + BATCH]) for sgg in sorted(todo, key=lambda s: -trades[s])
            for i in range(0, len(todo[sgg]), BATCH)]
    with ThreadPoolExecutor(WORKERS) as pool:
        for i, (sgg, got) in enumerate(pool.map(work, jobs), 1):
            if got:
                done[sgg].update(got)
                save(sgg)
                left -= len(got)
            if i % 50 == 0:
                print(f"  남은 필지 {left:,}개", flush=True)
    if stop.is_set():
        sys.exit(f"중단: {problem[0]}\n받은 데까지 저장했습니다. 같은 명령을 다시 실행하면 이어서 받습니다.")
    found = sum(bool(v) for d in done.values() for v in d.values())
    print(f"완료. 땅 모양을 찾은 필지 {found:,}개 / {sum(map(len, done.values())):,}개")


if __name__ == "__main__":
    main()
