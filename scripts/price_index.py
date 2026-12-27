"""거래 구성에 휘둘리지 않는 월별 평당가 추이를 만든다.

단순 평균은 그달에 비싼 집이 많이 팔렸는지에 따라 출렁인다. 여기서는 '집'(같은 단지·같은 면적)마다
고유한 가격 수준이 있고 지역의 시세가 달마다 함께 움직인다고 보고, 두 가지를 나눠서 추정한다.

    log(집 h의 m월 평당가) = 집의 수준[h] + 상위 지역의 흐름[m] + 이 지역만의 흐름[m] + 오차

여러 달에 걸쳐 거래된 집들의 가격 변화만이 흐름을 정한다. 거래가 거의 없는 달은 상위 지역의 흐름을 따른다
(PULL 은 그 힘을 거래 건수로 나타낸 것). 마지막으로, 최근 12개월 평균이 실제 거래의 평균 평당가와
같아지도록 높이를 맞춘다.

화면의 평당가·그래프·지도·상승률은 모두 이 추이 하나에서 나온다.
"""
from math import exp, log

PYEONG = 3.305785
PULL = {"nation": 0.01, "sgg": 1.0, "emd": 1.0, "apt": 0.1}


def solve(cells, months, prior, pull):
    """지역 하나의 흐름(로그). cells = [(집, 월, 건수, 로그 평당가)]"""
    # 한 달에만 거래된 집은 변화를 알려주지 않는다
    seen = {}
    for h, m, _, _ in cells:
        if seen.setdefault(h, m) != m:
            seen[h] = -1
    ids = {}
    H, T, N, Y = [], [], [], []
    for h, m, n, y in cells:
        if seen[h] == -1:
            H.append(ids.setdefault(h, len(ids)))
            T.append(m)
            N.append(n)
            Y.append(y - prior[m])
    if not H:
        return prior[:]
    weight = [0.0] * len(ids)
    level = [0.0] * len(ids)
    for h, n, y in zip(H, N, Y):
        weight[h] += n
        level[h] += n * y
    level = [a / w for a, w in zip(level, weight)]
    diag, rhs = [pull] * months, [0.0] * months
    for h, m, n, y in zip(H, T, N, Y):
        diag[m] += n
        rhs[m] += n * (y - level[h])

    def apply(v):
        mean = [0.0] * len(weight)
        for h, m, n in zip(H, T, N):
            mean[h] += n * v[m]
        mean = [a / w for a, w in zip(mean, weight)]
        out = [d * x for d, x in zip(diag, v)]
        for h, m, n in zip(H, T, N):
            out[m] -= n * mean[h]
        return out

    # 켤레기울기법
    x = [0.0] * months
    r = rhs
    z = [a / d for a, d in zip(r, diag)]
    p = z[:]
    rz = sum(a * b for a, b in zip(r, z))
    stop = rz * 1e-14
    for _ in range(500):
        if rz <= stop or rz == 0:
            break
        q = apply(p)
        step = rz / sum(a * b for a, b in zip(p, q))
        x = [a + step * b for a, b in zip(x, p)]
        r = [a - step * b for a, b in zip(r, q)]
        z = [a / d for a, d in zip(r, diag)]
        rz, old = sum(a * b for a, b in zip(r, z)), rz
        p = [a + rz / old * b for a, b in zip(z, p)]
    return [a + b for a, b in zip(prior, x)]


def totals(rows, months):
    """달마다 [건수, 금액, 면적×100, 변화를 알려주는 거래 수]. rows = [(집, 월, 건수, 금액, 면적×100)]"""
    first, repeat = {}, set()
    for h, m, *_ in rows:
        if first.setdefault(h, m) != m:
            repeat.add(h)
    out = [[0, 0, 0, 0] for _ in range(months)]
    for h, m, n, price, area in rows:
        c = out[m]
        c[0] += n
        c[1] += price
        c[2] += area
        if h in repeat:
            c[3] += n
    return out


def scale(flow, total):
    """흐름을 만원/평 단위로 바꾼다. 거래가 있는 마지막 12개월의 평균이 실제 평균과 같아지게 한다."""
    months = len(flow)
    last = max(m for m in range(months) if total[m][0])
    window = range(max(0, (last if last < months - 12 else months - 1) - 11), months)
    actual = sum(total[m][1] for m in window) / (sum(total[m][2] for m in window) / 100) * PYEONG
    model = sum(total[m][0] * exp(flow[m]) for m in window) / sum(total[m][0] for m in window)
    return [exp(f) * actual / model for f in flow]


def series(level, total):
    """사이트용 [월, 건수, 평당가×10, 변화를 알려주는 거래 수, ...] (거래가 있는 달만)"""
    out = []
    for m, (n, _, _, linked) in enumerate(total):
        if n:
            out += [m, n, round(level[m] * 10), linked]
    return out


def to_cells(rows):
    return [(h, m, n, log(price / area)) for h, m, n, price, area in rows]


def nation_flow(rows_by_sgg, months):
    """전국 흐름. 시군구 추정의 밑바탕으로만 쓰므로 집 다섯 채 중 하나만 본다."""
    cells = [(h, m, n, log(p / a)) for rows in rows_by_sgg.values() for h, m, n, p, a in rows if h % 5 == 0]
    return solve(cells, months, [0.0] * months, PULL["nation"])


def district(rows, place, months, prior):
    """시군구 하나와 그 안의 읍면동·단지를 추정한다.

    rows = [(집, 월, 건수, 금액, 면적×100)], place = {집: (읍면동 코드, 단지 번호)}
    """
    flow = solve(to_cells(rows), months, prior, PULL["sgg"])
    total = totals(rows, months)
    result = {"level": scale(flow, total), "total": total, "emd": {}, "apt": {}}
    by_emd, by_apt, emd_flow = {}, {}, {}
    for r in rows:
        emd, apt = place[r[0]]
        by_emd.setdefault(emd, []).append(r)
        by_apt.setdefault((emd, apt), []).append(r)
    for emd, part in by_emd.items():
        emd_flow[emd] = solve(to_cells(part), months, flow, PULL["emd"]) if emd else flow
        if emd:
            t = totals(part, months)
            result["emd"][emd] = series(scale(emd_flow[emd], t), t)
    for (emd, apt), part in by_apt.items():
        t = totals(part, months)
        result["apt"][apt] = series(scale(solve(to_cells(part), months, emd_flow[emd], PULL["apt"]), t), t)
    result["sgg"] = series(result["level"], total)
    return result


def combine(parts, months):
    """시·시도·전국. 시군구들의 추이를 최근 12개월 거래 면적의 비율로 섞는다."""
    share = [sum(p["total"][m][2] for m in range(max(0, months - 12), months)) for p in parts]
    if not sum(share):
        share = [sum(t[2] for t in p["total"]) for p in parts]
    whole = sum(share)
    level = [sum(s * p["level"][m] for s, p in zip(share, parts)) / whole for m in range(months)]
    total = [[sum(p["total"][m][k] for p in parts) for k in range(4)] for m in range(months)]
    return series(level, total)
