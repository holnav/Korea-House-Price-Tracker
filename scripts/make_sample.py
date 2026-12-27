#!/usr/bin/env python3
"""화면 확인용 가짜 거래 데이터를 data/sample/ 에 만든다. 실제 시세와 아무 관계가 없다."""
import math
import random
import sys
from datetime import datetime

from common import SAMPLE, load_regions, month_add, write_month


def main():
    rnd = random.Random(7)
    regions = load_regions()
    this = f"{datetime.now():%Y%m}"
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 36  # 만들 개월 수
    months = [month_add(this, i - count + 1) for i in range(count)]
    rows = {ym: [] for ym in months}
    sido_base = {s[0]: rnd.uniform(1100, 2600) for s in regions["sido"]}
    sgg_base = {s[0]: sido_base[s[0][:2]] * rnd.uniform(0.6, 1.7) for s in regions["sgg"]}
    trend = {s[0]: (rnd.uniform(-0.004, 0.008), rnd.uniform(0, 6.28)) for s in regions["sgg"]}
    for code, name, sgg, _ in regions["emd"]:
        if rnd.random() < 0.35:
            continue  # 아파트 거래가 없는 읍면동
        slope, phase = trend[sgg]
        emd_base = sgg_base[sgg] * rnd.uniform(0.8, 1.25)
        for k in range(1, rnd.randint(1, 6) + 1):
            base, rate = emd_base * rnd.uniform(0.75, 1.3), rnd.choice([0.05, 0.2, 0.5, 1.2])
            sizes = rnd.sample([39.9, 49.8, 59.9, 74.7, 84.9, 101.8, 114.9], 3)
            built, jibun = str(rnd.randint(1985, 2025)), str(rnd.randint(1, 999))
            for i, ym in enumerate(months):
                for _ in range(int(rnd.expovariate(1 / rate))):
                    area = rnd.choice(sizes)
                    unit = base * (1 + slope * i + 0.03 * math.sin(i / 5 + phase)) * rnd.gauss(1, 0.04)
                    rows[ym].append([sgg, code[5:] + "00", name, jibun, f"S{code}-{k}", f"샘플 {name} {k}단지",
                                     built, area, round(unit * area / 3.305785 / 50) * 50, rnd.randint(1, 28)])
    for ym, r in rows.items():
        write_month(SAMPLE / f"{ym}.csv.gz", r)
    print(f"가짜 거래 {sum(map(len, rows.values())):,}건을 data/sample/ 에 만들었습니다.")


if __name__ == "__main__":
    main()
