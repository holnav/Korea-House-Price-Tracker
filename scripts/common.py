"""수집·집계 스크립트가 함께 쓰는 것들."""
import csv
import gzip
import io
import json
import os
import re
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GEO = ROOT / "site" / "data" / "geo"
APT_GEO = GEO / "apt"                # 단지 땅 모양 (시군구별)
TRADES = ROOT / "data" / "trades"    # 실거래 (월별 csv.gz)
MANIFEST = TRADES / "manifest.json"  # 달마다 마지막으로 받은 날짜
SAMPLE = ROOT / "data" / "sample"    # 가짜 데이터
START = "200601"                      # 국토교통부 실거래가가 시작되는 달
SETTLE_DAYS = 90                     # 월말에서 이만큼 지나 받은 달은 확정으로 본다

FIELDS = ["sgg", "umd_code", "umd", "jibun", "apt_seq", "name", "built", "area", "price", "day"]


def load_regions():
    path = GEO / "regions.json"
    if not path.exists():
        raise SystemExit("경계 파일이 없습니다. 먼저 scripts/build_geo.py 를 실행하세요.")
    return json.loads(path.read_text())


class EmdFinder:
    """실거래의 법정동 코드·이름을 지도의 읍면동 코드로 바꾼다."""

    def __init__(self, regions):
        self.codes = {e[0] for e in regions["emd"]}
        self.by_name = {}
        for code, name, sgg, _ in regions["emd"]:
            # 이름이 겹치면 시군구 코드와 앞자리가 같은 쪽(출장소 코드가 아닌 쪽)을 쓴다.
            if (sgg, name) not in self.by_name or code.startswith(sgg):
                self.by_name[sgg, name] = code

    def find(self, sgg, umd_code, umd):
        code = sgg + umd_code[:3]
        if len(umd_code) == 5 and code in self.codes:
            return code
        words = umd.split()  # "남해읍 북변리" → "남해읍"
        return self.by_name.get((sgg, words[0])) if words else None


def env_value(name):
    """환경변수나 .env 파일에서 값을 읽는다. 없으면 빈 문자열."""
    value = os.environ.get(name, "")
    env = ROOT / ".env"
    if not value and env.exists():
        for line in env.read_text().splitlines():
            key, _, rest = line.partition("=")
            if key.strip() == name:
                value = rest.strip().strip("\"'")
    return urllib.parse.unquote(value)


def pnu_of(sgg, umd_code, jibun):
    """필지고유번호 19자리. 지번이 정식 번호가 아니면(신축 블록 번호 등) 빈 문자열."""
    m = re.fullmatch(r"(산)?(\d{1,4})(?:-(\d{1,4}))?", jibun)
    if not m or len(umd_code) != 5:
        return ""
    return f"{sgg}{umd_code}{2 if m[1] else 1}{int(m[2]):04d}{int(m[3] or 0):04d}"


def month_add(ym, n):
    i = int(ym[:4]) * 12 + int(ym[4:]) - 1 + n
    return f"{i // 12}{i % 12 + 1:02d}"


def read_manifest():
    return json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}


def settled(ym, manifest):
    nxt = month_add(ym, 1)
    due = date(int(nxt[:4]), int(nxt[4:]), 1) + timedelta(days=SETTLE_DAYS)
    return (TRADES / f"{ym}.csv.gz").exists() and manifest.get(ym, "") >= due.isoformat()


def write_month(path, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(FIELDS)
    w.writerows(sorted(rows))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(gzip.compress(buf.getvalue().encode(), 9, mtime=0))
    tmp.replace(path)


def read_month(path):
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        rows = csv.reader(f)
        next(rows)
        yield from rows
