#!/usr/bin/env python3
"""브이월드 '법정구역정보' 전국 SHP(zip)를 사이트용 경량 경계 파일로 변환한다.

사용법:  python3 scripts/build_geo.py AL_D001_00_YYYYMMDD.zip

읍면동 경계만 읽고, 시군구·시도는 읍면동을 합쳐서 만든다. 이웃한 구역이 공유하는
선(arc)을 한 번만 단순화하므로 구역 사이에 틈이 생기지 않는다.

출력 형식 (site/data/geo/*.json)
  arcs    : [x0, y0, dx, dy, ...]  경위도 * 1e5 정수, 첫 점 이후는 차분
  regions : {코드: [[arc번호, ...], ...]}  음수 ~i 는 arc i 를 거꾸로 읽는다
            고리들은 even-odd 규칙으로 칠한다(구멍을 따로 구분하지 않음)
"""
import io
import json
import math
import re
import struct
import sys
import zipfile
from array import array
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "data" / "geo"
TOL_SNAP = 10.0      # 시군구 사이의 어긋난 경계를 붙이는 거리(m)
TOL_NATION = 120.0   # 시도·시군구 단순화 허용 오차(m)
TOL_EMD = 14.0       # 읍면동 단순화 허용 오차(m)
MIN_AREA_NATION = 400_000  # 이보다 작은 섬/조각은 생략(㎡)
MIN_AREA_EMD = 8_000

# 원본 SHP의 오타·옛 이름 보정
SIDO_FIX = {"전북특별차지도": "전북특별자치도", "제주도": "제주특별자치도"}


# ---------- SHP / DBF 읽기 ----------
def read_dbf(b):
    count, header, reclen = struct.unpack("<IHH", b[4:12])
    widths, p = [], 32
    while b[p] != 13:
        widths.append(b[p + 16])
        p += 32
    rows = []
    for r in range(count):
        o, row = header + r * reclen + 1, []
        for w in widths:
            row.append(b[o:o + w].decode("cp949").strip())
            o += w
        rows.append(row)
    return rows


def read_shp(b):
    """도형마다 고리 목록을 돌려준다. 좌표는 cm 단위 정수."""
    p = 100
    while p < len(b):
        size = struct.unpack(">i", b[p + 4:p + 8])[0] * 2
        q = p + 8
        p = q + size
        kind = struct.unpack("<i", b[q:q + 4])[0]
        if kind == 0:
            yield []
            continue
        if kind != 5:
            sys.exit(f"지원하지 않는 도형 종류입니다: {kind}")
        parts, points = struct.unpack("<2i", b[q + 36:q + 44])
        idx = list(struct.unpack(f"<{parts}i", b[q + 44:q + 44 + 4 * parts])) + [points]
        a = array("d")
        o = q + 44 + 4 * parts
        a.frombytes(b[o:o + 16 * points])
        rings = []
        for k in range(parts):
            ring = []
            for i in range(idx[k], idx[k + 1]):
                pt = (round(a[2 * i] * 100), round(a[2 * i + 1] * 100))
                if not ring or ring[-1] != pt:
                    ring.append(pt)
            if len(ring) > 1 and ring[0] == ring[-1]:
                ring.pop()
            if len(ring) >= 3:
                rings.append(ring)
        yield rings


def open_layer(outer, tag):
    name = next((n for n in outer.namelist() if f"({tag})" in n), None)
    if not name:
        sys.exit(f"zip 안에 ({tag}) 레이어가 없습니다. '전체데이터' 파일인지 확인하세요.")
    z = zipfile.ZipFile(io.BytesIO(outer.read(name)))

    def get(ext):
        return z.read(next(n for n in z.namelist() if n.lower().endswith(ext)))

    if "5186" not in (prj := get(".prj").decode("latin1")) and "Central_Belt_2010" not in prj:
        sys.exit("좌표계가 EPSG:5186이 아닙니다: " + prj[:80])
    return get


# ---------- EPSG:5186 → 경위도 ----------
A, F = 6378137.0, 1 / 298.257222101
E2 = 2 * F - F * F
EP2 = E2 / (1 - E2)


def meridian(lat):
    return A * ((1 - E2 / 4 - 3 * E2**2 / 64 - 5 * E2**3 / 256) * lat
                - (3 * E2 / 8 + 3 * E2**2 / 32 + 45 * E2**3 / 1024) * math.sin(2 * lat)
                + (15 * E2**2 / 256 + 45 * E2**3 / 1024) * math.sin(4 * lat)
                - (35 * E2**3 / 3072) * math.sin(6 * lat))


M0 = meridian(math.radians(38))
E1 = (1 - math.sqrt(1 - E2)) / (1 + math.sqrt(1 - E2))


def to_lonlat(pt):
    x, y = pt[0] / 100 - 200000, pt[1] / 100 - 600000
    mu = (M0 + y) / (A * (1 - E2 / 4 - 3 * E2**2 / 64 - 5 * E2**3 / 256))
    f = (mu + (3 * E1 / 2 - 27 * E1**3 / 32) * math.sin(2 * mu)
         + (21 * E1**2 / 16 - 55 * E1**4 / 32) * math.sin(4 * mu)
         + (151 * E1**3 / 96) * math.sin(6 * mu))
    s, c, t = math.sin(f), math.cos(f), math.tan(f) ** 2
    cc = EP2 * c * c
    n = A / math.sqrt(1 - E2 * s * s)
    r = A * (1 - E2) / (1 - E2 * s * s) ** 1.5
    d = x / n
    lat = f - (n * math.tan(f) / r) * (
        d * d / 2 - (5 + 3 * t + 10 * cc - 4 * cc * cc - 9 * EP2) * d**4 / 24)
    lon = math.radians(127) + (d - (1 + 2 * t + cc) * d**3 / 6
                               + (5 - 2 * cc + 28 * t - 3 * cc * cc + 8 * EP2 + 24 * t * t) * d**5 / 120) / c
    return round(math.degrees(lon) * 1e5), round(math.degrees(lat) * 1e5)


# ---------- 기하 ----------
def area(ring):
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1]))) / 2 / 1e4


def simplify(pts, tol):
    """Douglas-Peucker. 닫힌 선은 가장 먼 점에서 둘로 나눠 처리한다."""
    if len(pts) <= 2:
        return pts
    if pts[0] == pts[-1]:
        x0, y0 = pts[0]
        far = max(range(len(pts)), key=lambda i: (pts[i][0] - x0) ** 2 + (pts[i][1] - y0) ** 2)
        if 0 < far < len(pts) - 1:
            return simplify(pts[:far + 1], tol)[:-1] + simplify(pts[far:], tol)
    limit = (tol * 100) ** 2
    keep = {0, len(pts) - 1}
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        if j - i < 2:
            continue
        ax, ay = pts[i]
        dx, dy = pts[j][0] - ax, pts[j][1] - ay
        dd = dx * dx + dy * dy
        best, at = -1.0, 0
        for k in range(i + 1, j):
            px, py = pts[k][0] - ax, pts[k][1] - ay
            if dd:
                t = (px * dx + py * dy) / dd
                t = 0 if t < 0 else 1 if t > 1 else t
                px -= t * dx
                py -= t * dy
            d = px * px + py * py
            if d > best:
                best, at = d, k
        if best > limit:
            keep.add(at)
            stack += [(i, at), (at, j)]
    return [pts[i] for i in sorted(keep)]


def snap(shapes, tol):
    """원본은 시군구마다 따로 그려져 맞닿은 경계가 몇 m씩 어긋난다. 어긋난 선을 서로 붙인다.

    1) 짝이 없는 변의 꼭짓점을 tol 안에서 하나로 모으고
    2) 변 가까이에 있는 이웃 꼭짓점을 그 변에 끼워 넣어 양쪽이 같은 점을 지나게 한다.
    """
    t = tol * 100
    tt = t * t
    edges = {e for rings in shapes for ring in rings for e in zip(ring, ring[1:] + ring[:1])}
    loose = {p for a, b in edges if (b, a) not in edges for p in (a, b)}

    grid, rep = defaultdict(list), {}
    for x, y in sorted(loose):
        cx, cy = int(x // t), int(y // t)
        found = next((q for i in (cx - 1, cx, cx + 1) for j in (cy - 1, cy, cy + 1)
                      for q in grid.get((i, j), ()) if (q[0] - x) ** 2 + (q[1] - y) ** 2 <= tt), None)
        if found is None:
            found = (x, y)
            grid[cx, cy].append(found)
        rep[x, y] = found

    def clean(ring):
        out = []
        for p in ring:
            if not out or out[-1] != p:
                out.append(p)
            if len(out) >= 3 and out[-1] == out[-3]:  # 갔다가 되돌아오는 가시 제거
                del out[-2:]
        while len(out) > 1 and out[0] == out[-1]:
            out.pop()
        return out

    def between(a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        dd = dx * dx + dy * dy
        cells, steps = set(), int(math.sqrt(dd) // t) + 1
        for k in range(steps + 1):
            cx, cy = int((a[0] + dx * k / steps) // t), int((a[1] + dy * k / steps) // t)
            cells.update((i, j) for i in (cx - 1, cx, cx + 1) for j in (cy - 1, cy, cy + 1))
        hits = []
        for c in cells:
            for q in grid.get(c, ()):
                if q == a or q == b:
                    continue
                u = ((q[0] - a[0]) * dx + (q[1] - a[1]) * dy) / dd
                if 0 < u < 1 and (q[0] - a[0] - u * dx) ** 2 + (q[1] - a[1] - u * dy) ** 2 <= tt:
                    hits.append((u, q))
        return [q for _, q in sorted(hits)]

    shapes = [[clean([rep.get(p, p) for p in ring]) for ring in rings] for rings in shapes]
    for _ in range(3):
        shapes = [[r for r in rings if len(r) >= 3] for rings in shapes]
        edges = {e for rings in shapes for ring in rings for e in zip(ring, ring[1:] + ring[:1])}
        memo = {}
        for a, b in edges:
            if (b, a) not in edges:
                memo[a, b] = between(a, b)
        if not any(memo.values()):
            break
        shapes = [[clean([p for a, b in zip(ring, ring[1:] + ring[:1]) for p in (a, *memo.get((a, b), ()))])
                   for ring in rings] for rings in shapes]
    return [[r for r in rings if len(r) >= 3] for rings in shapes]


def build_arcs(shapes):
    """모든 고리를 '양옆 구역이 일정한 선(arc)'으로 쪼갠다."""
    owner = {}
    for s, rings in enumerate(shapes):
        for ring in rings:
            for e in zip(ring, ring[1:] + ring[:1]):
                owner[e] = s

    def neighbours(ring):
        return [owner.get((b, a), -1) for a, b in zip(ring, ring[1:] + ring[:1])]

    nodes = set()
    for rings in shapes:
        for ring in rings:
            nb = neighbours(ring)
            nodes.update(ring[i] for i in range(len(ring)) if nb[i] != nb[i - 1])

    arcs, index, shape_rings = [], {}, []
    for rings in shapes:
        out = []
        for ring in rings:
            cuts = [i for i, p in enumerate(ring) if p in nodes]
            if not cuts:
                cuts = [ring.index(min(ring))]
            refs = []
            for k, i in enumerate(cuts):
                j = cuts[(k + 1) % len(cuts)]
                pts = ring[i:j + 1] if j > i else ring[i:] + ring[:j + 1]
                key = tuple(pts)
                if key in index:
                    ref = index[key]
                elif (rev := key[::-1]) in index:
                    ref = ~index[rev]
                else:
                    ref = index[key] = len(arcs)
                    arcs.append(pts)
                refs.append(ref)
            out.append(refs)
        shape_rings.append(out)
    return arcs, shape_rings


def ring_points(refs, arcs):
    pts = []
    for r in refs:
        a = arcs[r] if r >= 0 else arcs[~r][::-1]
        pts += a[:-1]
    return pts


def dissolve(members, shape_rings, arcs):
    """members를 하나로 합친 외곽 고리들을 돌려준다.

    안쪽 선은 양옆 구역이 서로 반대 방향으로 지나므로 더하면 0이 된다. 남는 선은 항상 닫힌 고리를 이룬다.
    """
    net = defaultdict(int)
    for s in members:
        for refs in shape_rings[s]:
            for r in refs:
                net[r if r >= 0 else ~r] += 1 if r >= 0 else -1
    starts = defaultdict(list)
    for i, n in net.items():
        if n:
            head, tail = (arcs[i][0], arcs[i][-1]) if n > 0 else (arcs[i][-1], arcs[i][0])
            starts[head] += [(i if n > 0 else ~i, tail)] * abs(n)
    rings = []
    while starts:
        head = at = next(iter(starts))
        ring = []
        while True:
            r, nxt = starts[at].pop()
            if not starts[at]:
                del starts[at]
            ring.append(r)
            at = nxt
            if at == head:
                break
        rings.append(ring)
    return rings


def prune(rings, arcs, min_area):
    """작은 섬을 버리되 구역마다 가장 큰 고리는 남긴다."""
    sized = sorted(((area(ring_points(r, arcs)), r) for r in rings), key=lambda t: -t[0])
    return [r for i, (a, r) in enumerate(sized) if i == 0 or a >= min_area]


def write(path, groups, arcs, tol):
    used, out_arcs = {}, []

    def ref(r):
        i = r if r >= 0 else ~r
        if i not in used:
            used[i] = len(out_arcs)
            pts, flat, prev = [to_lonlat(p) for p in simplify(arcs[i], tol)], [], None
            for p in pts:
                if prev is None:
                    flat += p
                elif p != prev:
                    flat += (p[0] - prev[0], p[1] - prev[1])
                prev = p
            out_arcs.append(flat)
        return used[i] if r >= 0 else ~used[i]

    data = {lv: {c: [[ref(r) for r in ring] for ring in rings] for c, rings in g.items()}
            for lv, g in groups.items()}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"arcs": out_arcs, "regions": data}, separators=(",", ":")))
    print(f"  {path.relative_to(ROOT)}  {path.stat().st_size / 1024:,.0f} KB")


def bbox(rings, arcs):
    pts = [p for r in rings for p in ring_points(r, arcs)]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    corners = [to_lonlat(p) for p in ((min(xs), min(ys)), (min(xs), max(ys)), (max(xs), min(ys)), (max(xs), max(ys)))]
    lon, lat = [c[0] / 1e5 for c in corners], [c[1] / 1e5 for c in corners]
    return [round(v, 3) for v in (min(lat), min(lon), max(lat), max(lon))]


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    src = Path(sys.argv[1])
    outer = zipfile.ZipFile(src)

    sgg_name, sido_name, city_name, city_of = {}, {}, {}, {}
    for _, code, full, *_ in read_dbf(open_layer(outer, "SIG")(".dbf")):
        words = full.split()
        sido = SIDO_FIX.get(words[0], words[0])
        sido_name[code[:2]] = sido
        # 일반구(수원시 장안구 등)는 기초자치단체인 '시'로도 묶는다. 시 코드는 끝자리 0.
        city = code[:4] + "0" if len(words) == 3 else code
        city_of[code] = city
        city_name[city] = words[1] if len(words) > 1 else sido
        sgg_name[code] = " ".join(words[1:]) or sido

    layer = open_layer(outer, "EMD")
    rows, shapes = read_dbf(layer(".dbf")), list(read_shp(layer(".shp")))
    assert len(rows) == len(shapes)
    codes = [r[1] for r in rows]
    # 출장소 코드(옹진군 덕적면 등)는 SIG에 없으므로 상위 시군구 코드(A4)를 쓴다.
    sgg = [c[:5] if c[:5] in sgg_name else r[4] for c, r in zip(codes, rows)]
    missing = {s for s in sgg if s not in sgg_name}
    if missing:
        sys.exit(f"시군구 이름을 찾을 수 없습니다: {missing}")
    print(f"읍면동 {len(codes)}개, 시군구 {len(sgg_name)}개, 시도 {len(sido_name)}개")

    snapped = snap(shapes, TOL_SNAP)
    # 붙이는 과정에서 사라질 만큼 작은 구역은 원래 모양을 그대로 쓴다
    shapes = [new or old for new, old in zip(snapped, shapes)]
    arcs, shape_rings = build_arcs(shapes)
    print(f"경계선 {len(arcs)}개로 분해")

    # 전국 지도용: 시군구로 합친 모양에서 선을 다시 나눠, 읍면동 경계점마다 끊기지 않게 한다
    by_sgg = defaultdict(list)
    for i, s in enumerate(sgg):
        by_sgg[s].append(i)
    order = sorted(by_sgg)
    outlines = [[ring_points(r, arcs) for r in prune(dissolve(by_sgg[s], shape_rings, arcs), arcs, MIN_AREA_NATION / 10)]
                for s in order]
    big, big_rings = build_arcs(outlines)
    nation, boxes = {}, {}
    for level, parent in (("sido", lambda s: s[:2]), ("city", city_of.get), ("sgg", lambda s: s)):
        members = defaultdict(list)
        for i, s in enumerate(order):
            members[parent(s)].append(i)
        nation[level] = {}
        for p, m in sorted(members.items()):
            rings = prune(dissolve(m, big_rings, big), big, MIN_AREA_NATION)
            nation[level][p] = rings
            boxes[p] = bbox(rings, big)

    for old in [*OUT.glob("*.json"), *(OUT / "emd").glob("*.json")]:  # apt/ 는 남긴다
        old.unlink()
    write(OUT / "nation.json", nation, big, TOL_NATION)
    by_sido = defaultdict(dict)
    emd_box = {}
    for i, code in enumerate(codes):
        rings = prune(shape_rings[i], arcs, MIN_AREA_EMD)
        by_sido[sgg[i][:2]][code] = rings
        emd_box[code] = bbox(rings, arcs)
    for sido, group in sorted(by_sido.items()):
        write(OUT / "emd" / f"{sido}.json", {"emd": dict(sorted(group.items()))}, arcs, TOL_EMD)

    date = re.search(r"(20\d{6})", src.name)
    regions = {
        "date": date.group(1) if date else "",
        "sido": [[c, n, boxes[c]] for c, n in sorted(sido_name.items())],
        "city": [[c, n, c[:2], boxes[c]] for c, n in sorted(city_name.items())],
        "sgg": [[c, n, city_of[c], boxes[c]] for c, n in sorted(sgg_name.items())],
        "emd": sorted([c, r[2], s, emd_box[c]] for c, r, s in zip(codes, rows, sgg)),
    }
    path = OUT / "regions.json"
    path.write_text(json.dumps(regions, ensure_ascii=False, separators=(",", ":")))
    print(f"  {path.relative_to(ROOT)}  {path.stat().st_size / 1024:,.0f} KB")


if __name__ == "__main__":
    main()
