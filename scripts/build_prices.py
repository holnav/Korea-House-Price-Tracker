#!/usr/bin/env python3
"""월별 거래 파일을 사이트가 읽는 집계 JSON으로 바꾼다.

사용법:  python3 scripts/build_prices.py            (실거래)
        python3 scripts/build_prices.py --sample   (가짜 데이터)

모든 추이는 [월번호, 거래 건수, 평당가(만원, 전용)×10, 비교에 쓰인 거래 수] 네 개씩 이어 붙인 배열이다.
평당가는 price_index.py 가 거래 구성의 영향을 걷어 낸 값이다. 어떤 기간의 평균 평당가는 달마다의 값을
거래 건수로 가중평균한 것이고, 상승률은 그런 평균 두 개의 비율이다. 화면의 숫자·그래프·지도가 모두 이 규칙을 쓴다.

지도와 목록에는 최근 RECENT개월만 담은 파일을 쓰고, 전체 기간은 hist/ 아래에 나눠 두었다가
지역이나 단지를 골랐을 때 그 부분만 불러온다.
growth/{개월}.json 은 그만큼 전과 견준 지역별 상승률로, 평균 기간마다 한 줄이다. 값의 순서는 regions.json의
전국·시도·시·시군구·읍면동 순서와 같고(코드가 같은 시와 시군구는 한 번만) 0.1% 단위 정수, 빈칸은 거래 부족이다.
peak.json 은 같은 순서로, 지금 평균이 가장 높았던 때의 평균보다 얼마나 낮은지를 평균 기간마다 한 줄씩 담는다.
"""
import argparse
import hashlib
import json
import multiprocessing
import re
import shutil
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import price_index
from common import (APT_GEO, ROOT, SAMPLE, TRADES, EmdFinder, load_regions, month_add, pnu_of, read_manifest,
                    read_month)

OUT = ROOT / "site" / "data" / "prices"
MIN_GROWTH = 3  # 상승률은 양쪽 기간 모두 비교할 거래가 이만큼 있어야 낸다(app.js와 같은 값)
RECENT = 24  # 지도·목록용 개월 수. 화면에서 고를 수 있는 평균 기간의 최댓값(app.js의 MAX_PERIOD)과 같다


def stamp_assets():
    """index.html이 부르는 파일 이름에 내용의 지문을 붙인다. 파일이 바뀌면 브라우저가 예전 것을 쓰지 않고 새로 받는다."""
    page = ROOT / "site" / "index.html"
    html = page.read_text()
    for name in ("app.js", "style.css"):
        mark = hashlib.sha1((page.parent / name).read_bytes()).hexdigest()[:8]
        html = re.sub(rf'"{re.escape(name)}(\?v=\w+)?"', f'"{name}?v={mark}"', html)
    if html != page.read_text():
        page.write_text(html)


def recent(series, first):
    """[월, 건수, 금액, 면적, ...] 가운데 first 번째 달 이후만"""
    i = len(series)
    while i and series[i - 4] >= first:
        i -= 4
    return series[i:]


shared = {}  # 자식 프로세스가 물려받는 자료


def run_district(sgg):
    return sgg, price_index.district(shared["rows"][sgg], shared["place"][sgg], shared["months"], shared["prior"])


def write_growth(gap):
    """gap개월 전과 견준 상승률. 두 기간이 겹치지 않도록 평균 기간은 gap을 넘지 않는다."""
    months, lines = shared["months"], []
    # 지역마다 (건수, 건수×평당가, 비교 거래)의 누적합을 써서 어떤 기간의 합도 뺄셈 한 번으로 구한다
    for k in range(1, min(RECENT, gap, months - gap) + 1):
        line = []
        for sums in shared["sums"]:
            if sums is None:
                line.append("")
                continue
            a, b, c, d = sums[months], sums[months - k], sums[months - gap], sums[months - gap - k]
            if a[2] - b[2] < MIN_GROWTH or c[2] - d[2] < MIN_GROWTH:
                line.append("")
            else:
                now, old = (a[1] - b[1]) / (a[0] - b[0]), (c[1] - d[1]) / (c[0] - d[0])
                line.append(str(round((now / old - 1) * 1000)))
        lines.append(",".join(line))
    return dump(OUT / "growth" / f"{gap}.json", lines)


def peak_line(period):
    """평균 기간이 period개월일 때, 지금 평균이 자료가 있는 기간의 가장 높은 평균보다 얼마나 낮은지(0.1% 단위)."""
    months, line = shared["months"], []
    for sums in shared["sums"]:
        best = now = None
        if sums is not None:
            for end in range(period, months + 1):
                a, b = sums[end], sums[end - period]
                now = (a[1] - b[1]) / (a[0] - b[0]) if a[2] - b[2] >= MIN_GROWTH else None
                if now is not None and (best is None or now > best):
                    best = now
        line.append("" if now is None else str(round((now / best - 1) * 1000)))
    return ",".join(line)


def running_sums(series, months):
    out = [(0, 0, 0)]
    at = {series[i]: series[i + 1:i + 4] for i in range(0, len(series), 4)}
    for m in range(months):
        n, unit, linked = at.get(m, (0, 0, 0))
        x = out[-1]
        out.append((x[0] + n, x[1] + n * unit, x[2] + linked))
    return out


def split_bulk(rows):
    """한꺼번에 넘긴 거래를 골라낸다. (남길 거래, 제외한 건수)

    공공임대 매각이나 법인의 통매입은 한 단지 수십~수백 채가 같은 날 시세와 다른 값으로 신고돼 평균을 흔든다.
    매도·매수자 유형을 표본으로 확인했을 때, 같은 단지에서 하루 10건 이상이거나 5건 이상이면서
    같은 면적·가격이 3건 이상 되풀이되는 묶음은 거의 모두 이런 거래였다.
    """
    days = defaultdict(list)
    for r in rows:
        sgg, _, umd, jibun, seq, name, _, area, price, day = r
        days[sgg, seq or (umd, jibun, name), day].append((round(float(area)), price))
    bulk = {k for k, v in days.items()
            if len(v) >= 10 or len(v) >= 5 and max(Counter(v).values()) >= 3}
    keep = [r for r in rows if (r[0], r[4] or (r[2], r[3], r[5]), r[9]) not in bulk]
    return keep, len(rows) - len(keep)


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    return path.stat().st_size


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", action="store_true")
    args = ap.parse_args()
    src = SAMPLE if args.sample else TRADES

    files = {p.name[:6]: p for p in src.glob("*.csv.gz")}
    if not files:
        raise SystemExit(f"{src.relative_to(ROOT)} 에 거래 파일이 없습니다.")
    # 가장 최근 달부터 거꾸로, 빠진 달이 나오기 전까지만 쓴다(과거 달은 며칠에 걸쳐 채워진다)
    months = [max(files)]
    while (prev := month_add(months[0], -1)) in files:
        months.insert(0, prev)
    first = max(0, len(months) - RECENT)

    regions = load_regions()
    finder = EmdFinder(regions)
    city_of = {s[0]: s[2] for s in regions["sgg"]}
    emd_of = {}  # (시군구, 법정동코드, 이름) → 읍면동 코드. 같은 조합이 수없이 반복되므로 기억해 둔다

    apts = defaultdict(dict)   # 시군구 → {단지: 정보}
    rows = defaultdict(list)   # 시군구 → [(집, 월, 건수, 금액, 면적×100)], 집 = 같은 단지·같은 면적(㎡)
    place = defaultdict(dict)  # 시군구 → {집: (읍면동, 단지)}
    homes = {}
    total = unplaced = bulk = 0
    for m, ym in enumerate(months):
        trades, dropped = split_bulk(list(read_month(files[ym])))
        bulk += dropped
        sums = defaultdict(lambda: [0, 0, 0])
        for sgg, umd_code, umd, jibun, seq, name, built, area, price, _ in trades:
            area = round(float(area) * 100)
            if sgg not in city_of or area <= 0:
                continue
            total += 1
            where = (sgg, umd_code, umd)
            if where not in emd_of:
                emd_of[where] = finder.find(*where)
            emd = emd_of[where]
            if not emd:
                unplaced += 1
            seq = seq or hashlib.sha1(f"{umd}|{jibun}|{name}".encode()).hexdigest()[:10]
            # 이름과 주소는 가장 최근 거래의 것을 쓴다
            apts[sgg][seq] = (name, emd or "", f"{umd} {jibun}".strip(), built, pnu_of(sgg, umd_code, jibun))
            c = sums[sgg, seq, round(area / 100)]
            c[0] += 1
            c[1] += int(price)
            c[2] += area
        for home, c in sums.items():
            sgg, seq, _ = home
            h = homes.setdefault(home, len(homes))
            place[sgg][h] = (apts[sgg][seq][1], seq)
            rows[sgg].append((h, m, *c))

    count = len(months)
    shared.update(rows=rows, place=place, months=count, prior=price_index.nation_flow(rows, count))
    context = multiprocessing.get_context("fork")
    with context.Pool() as pool:
        # 거래가 많은 곳부터 나눠 줘야 빨리 끝난다
        done = dict(pool.imap_unordered(run_district, sorted(rows, key=lambda g: -len(rows[g]))))
    groups = {"sido": defaultdict(list), "city": defaultdict(list)}
    for sgg in sorted(done):
        groups["sido"][sgg[:2]].append(done[sgg])
        groups["city"][city_of[sgg]].append(done[sgg])
    levels = {lv: {c: price_index.combine(parts, count) for c, parts in g.items()} for lv, g in groups.items()}
    levels["sgg"] = {g: d["sgg"] for g, d in done.items()}
    levels["emd"] = {c: s for d in done.values() for c, s in d["emd"].items()}
    everything = price_index.combine(list(done.values()), count)

    if OUT.exists():
        shutil.rmtree(OUT)
    size = dump(OUT / "nation.json", {lv: {c: recent(s, first) for c, s in sorted(levels[lv].items())}
                                      for lv in ("sido", "city", "sgg")})
    size += dump(OUT / "hist" / "nation.json", {"0": everything})
    for sido, *_ in regions["sido"]:
        size += dump(OUT / "hist" / f"{sido}.json", {c: s for lv in ("sido", "city", "sgg")
                                                     for c, s in sorted(levels[lv].items()) if c[:2] == sido})
    by_code = {"0": everything, **levels["emd"], **levels["sgg"], **levels["city"], **levels["sido"]}
    order = dict.fromkeys(["0"] + [x[0] for lv in ("sido", "city", "sgg", "emd") for x in regions[lv]])
    shared.update(sums=[running_sums(by_code[c], count) if c in by_code else None for c in order])
    with context.Pool() as pool:
        size += sum(pool.imap_unordered(write_growth, range(1, count)))
        size += dump(OUT / "peak.json", pool.map(peak_line, range(1, min(RECENT, count) + 1)))

    sgg_of = {e[0]: e[2] for e in regions["emd"]}
    by_sido, by_sgg = defaultdict(dict), defaultdict(dict)
    for code, s in sorted(levels["emd"].items()):
        by_sido[sgg_of[code][:2]][code] = recent(s, first)
        by_sgg[sgg_of[code]][code] = s
    for sido, *_ in regions["sido"]:
        size += dump(OUT / "emd" / f"{sido}.json", by_sido[sido])
    index = {}
    for sgg in city_of:
        ordered = sorted(apts[sgg].items(), key=lambda kv: (kv[1][0], kv[0]))
        lines = done[sgg]["apt"] if sgg in done else {}
        size += dump(OUT / "hist" / "emd" / f"{sgg}.json", by_sgg[sgg])
        size += dump(OUT / "apt" / f"{sgg}.json", [[k, *info[:4], recent(lines[k], first), info[4]] for k, info in ordered])
        size += dump(OUT / "hist" / "apt" / f"{sgg}.json", {k: lines[k] for k, _ in ordered})
        if ordered:
            index[sgg] = [[k, info[0], info[2].rsplit(" ", 1)[0]] for k, info in ordered]
    size += dump(OUT / "apt-index.json", index)

    stamp_assets()
    now = datetime.now(timezone(timedelta(hours=9)))
    # 신고 기한이 30일이라 이번 달과 지난달은 아직 거래가 다 들어오지 않았다
    open_months = [i for i, ym in enumerate(months) if ym >= month_add(f"{now:%Y%m}", -1)]
    # 화면의 "갱신" 날짜는 빌드한 날이 아니라 가장 최근 달의 거래를 받은 날이다
    fetched = None if args.sample else read_manifest().get(months[-1])
    dump(OUT / "meta.json", {"months": months, "open": open_months, "updated": fetched or f"{now:%Y-%m-%d}",
                             "sample": args.sample, "trades": total, "bulk": bulk,
                             "build": int(now.timestamp()), "aptGeo": sorted(p.stem for p in APT_GEO.glob("*.json"))})
    print(f"{'[샘플] ' if args.sample else ''}{months[0]}~{months[-1]} 거래 {total:,}건, "
          f"단지 {sum(map(len, apts.values())):,}개, {size / 1e6:.1f} MB")
    print(f"한꺼번에 넘긴 거래 {bulk:,}건은 제외했습니다.")
    if unplaced:
        print(f"읍면동을 찾지 못한 거래 {unplaced:,}건 ({unplaced / total:.2%})은 시군구 이상에만 반영했습니다.")


if __name__ == "__main__":
    main()
