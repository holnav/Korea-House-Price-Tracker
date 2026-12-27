#!/usr/bin/env python3
"""국토교통부 아파트 매매 실거래가를 월별 파일(data/trades/YYYYMM.csv.gz)로 모은다.

사용법:  python3 scripts/collect.py             (최근 달부터 2006년 1월까지, 필요한 달만)
        python3 scripts/collect.py --months 36  (최근 36개월까지만)

인증키는 환경변수 DATA_GO_KR_KEY 또는 프로젝트의 .env 파일에서 읽는다.
하루 호출 한도에 걸리면 받은 데까지 .cache/ 에 남기고 멈춘다. 다음 날 다시 실행하면 이어서 받는다.
월말에서 90일이 지난 뒤 받은 달은 확정으로 보고 다시 받지 않는다(신고 기한 30일 + 취소 반영 여유).
"""
import argparse
import http.client
import json
import shutil
import sys
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from common import (MANIFEST, ROOT, START, TRADES, env_value, load_regions, month_add, read_manifest,
                    settled, write_month)

BASE = "https://apis.data.go.kr/1613000/"
APIS = {
    "상세": "RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev",
    "기본": "RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
}
CACHE = ROOT / ".cache"
KST = timezone(timedelta(hours=9))
PAGE = 1000
PER_SECOND = 15  # 초당 호출 제한에 걸리지 않을 속도
ENOUGH = 12  # 한도에 걸려도 최근 이만큼이 있으면 사이트를 만들 수 있으므로 정상 종료한다


class Stop(Exception):
    """더 진행해도 소용없는 오류(한도 초과, 키 문제)."""


class NotAllowed(Stop):
    pass


class QuotaOver(Stop):
    pass


def read_key():
    key = env_value("DATA_GO_KR_KEY")
    if not key:
        sys.exit("인증키가 없습니다. .env 파일에 DATA_GO_KR_KEY=발급받은키 를 적어 주세요.")
    return key


def parse(body):
    root = ET.fromstring(body)
    code = root.findtext(".//resultCode") or root.findtext(".//returnReasonCode") or ""
    message = root.findtext(".//resultMsg") or root.findtext(".//returnAuthMsg") or ""
    if code.strip("0"):
        code = code.lstrip("0")
        if code == "22":
            raise QuotaOver("오늘 호출 한도를 다 썼습니다.")
        if code in ("20", "30", "31", "32"):
            raise NotAllowed(f"인증키를 쓸 수 없습니다 ({code} {message}).")
        raise RuntimeError(f"API 오류 {code} {message}")
    items = [{c.tag: (c.text or "").strip() for c in item} for item in root.iter("item")]
    return items, int(root.findtext(".//totalCount") or 0)


class Client:
    def __init__(self, key, api):
        self.key, self.api, self.calls = key, api, 0
        self.lock = threading.Lock()
        self.turn = 0.0  # 다음 호출을 해도 되는 시각
        self.local = threading.local()  # 스레드마다 연결 하나를 계속 쓴다

    def get(self, path):
        """(상태 코드, 본문). 해외에서는 연결을 새로 맺는 시간이 조회 시간보다 길어서 연결을 유지한다."""
        link = getattr(self.local, "link", None)
        if link is None:
            base = urllib.parse.urlsplit(BASE)
            kind = http.client.HTTPSConnection if base.scheme == "https" else http.client.HTTPConnection
            link = self.local.link = kind(base.netloc, timeout=30)
        try:
            link.request("GET", path)
            response = link.getresponse()
            return response.status, response.read()
        except (OSError, http.client.HTTPException):
            link.close()
            self.local.link = None
            raise

    def page(self, sgg, ym, no):
        path = urllib.parse.urlsplit(BASE).path + APIS[self.api] + "?" + urllib.parse.urlencode({
            "serviceKey": self.key, "LAWD_CD": sgg, "DEAL_YMD": ym, "pageNo": no, "numOfRows": PAGE})
        error = ""
        for attempt in range(4):
            if attempt:
                time.sleep(2 ** attempt)
            with self.lock:
                self.calls += 1
                self.turn = max(self.turn + 1 / PER_SECOND, time.monotonic())
                wait = self.turn - time.monotonic()
            time.sleep(max(0, wait))
            try:
                status, body = self.get(path)
                if status == 429:
                    if b"PER_SECOND" in body:  # 잠깐 쉬었다가 다시 부르면 된다
                        raise RuntimeError("초당 호출 제한")
                    raise QuotaOver("오늘 호출 한도를 다 썼습니다.")
                if status in (401, 403):
                    raise NotAllowed(f"인증키를 쓸 수 없습니다 (HTTP {status}).")
                if status == 200:
                    return parse(body)
                error = f"HTTP {status}"
            except (OSError, http.client.HTTPException, ET.ParseError, RuntimeError) as e:
                # 주소에 키가 들어 있으므로 예외 원문에서 키를 지운다
                error = (str(e) or type(e).__name__).replace(self.key, "***")
        raise RuntimeError(f"{sgg} {ym} 조회 실패: {error}")

    def month(self, sgg, ym):
        """한 시군구의 한 달 거래. 받은 것은 .cache 에 남겨 재실행 때 다시 부르지 않는다."""
        path = CACHE / ym / f"{sgg}.json"
        if path.exists():
            return json.loads(path.read_text())
        items, total = self.page(sgg, ym, 1)
        no = 1
        while len(items) < total:
            no += 1
            more, _ = self.page(sgg, ym, no)
            if not more:
                raise RuntimeError(f"{sgg} {ym}: {total}건 중 {len(items)}건만 받았습니다.")
            items += more
        # O = 계약 해제. 금액이나 면적이 빠진 거래는 평당가를 낼 수 없어 뺀다
        rows = [compact(i) for i in items if i.get("cdealType", "") != "O" and i.get("dealAmount") and i.get("excluUseAr")]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows, ensure_ascii=False))
        return rows


def compact(i):
    return [i.get("umdCd", ""), i.get("umdNm", ""), i.get("jibun", ""), i.get("aptSeq", ""), i.get("aptNm", ""),
            i.get("buildYear", ""), i["excluUseAr"], i["dealAmount"].replace(",", ""), int(i.get("dealDay") or 0)]


def choose_api(key, ym):
    """상세 API(단지 고유번호 포함)를 우선 쓰고, 활용신청이 안 돼 있으면 기본 API를 쓴다."""
    error = None
    for api in APIS:
        try:
            Client(key, api).page("11680", ym, 1)
            return api
        except NotAllowed as e:
            error = e
    raise error


def collect_month(client, ym, codes, pool):
    # 행정구역이 개편되면 API가 과거 거래도 새 코드로 돌려주므로 현재 코드만 조회한다
    return [[sgg, *r] for sgg, got in zip(codes, pool.map(lambda c: client.month(c, ym), codes)) for r in got]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=999)
    ap.add_argument("--minutes", type=float, default=0, help="이 시간이 지나면 받던 달까지만 받고 멈춘다(0이면 제한 없음)")
    args = ap.parse_args()

    codes = [s[0] for s in load_regions()["sgg"]]
    key = read_key()
    today = datetime.now(KST).date()
    this = f"{today:%Y%m}"
    manifest = read_manifest()

    # 어제 이전에 멈춘 최근 달의 캐시는 낡았을 수 있으므로 버린다
    stamp = CACHE / "date"
    if CACHE.exists() and (not stamp.exists() or stamp.read_text() != today.isoformat()):
        for ym in [month_add(this, -i) for i in range(5)]:
            shutil.rmtree(CACHE / ym, ignore_errors=True)
    CACHE.mkdir(exist_ok=True)
    stamp.write_text(today.isoformat())

    wanted = [ym for i in range(args.months) if (ym := month_add(this, -i)) >= START]
    todo = [ym for ym in wanted if not settled(ym, manifest)]
    print(f"받을 달 {len(todo)}개, 시군구 {len(codes)}개 (약 {len(todo) * len(codes):,}회 호출)")
    started = time.monotonic()
    try:
        client = Client(key, choose_api(key, month_add(this, -2)))
        print(f"{client.api} API 사용")
        with ThreadPoolExecutor(8) as pool:
            for ym in todo:
                # 이미 오늘 받은 달은 건너뛴다
                if manifest.get(ym) == today.isoformat() and (TRADES / f"{ym}.csv.gz").exists():
                    continue
                if args.minutes and time.monotonic() - started > args.minutes * 60:
                    raise QuotaOver(f"정해 둔 {args.minutes:g}분이 지났습니다.")
                rows = collect_month(client, ym, codes, pool)
                write_month(TRADES / f"{ym}.csv.gz", rows)
                manifest[ym] = today.isoformat()
                MANIFEST.write_text(json.dumps(dict(sorted(manifest.items())), indent=0))
                shutil.rmtree(CACHE / ym, ignore_errors=True)
                print(f"  {ym}: {len(rows):,}건", flush=True)
    except QuotaOver as e:
        left = sum(not (TRADES / f"{ym}.csv.gz").exists() for ym in wanted)
        print(f"{e} 남은 달 {left}개는 다음 날 같은 명령을 실행하면 이어서 받습니다.")
        if not all((TRADES / f"{ym}.csv.gz").exists() for ym in wanted[:ENOUGH]):
            sys.exit(2)
        return
    except (Stop, RuntimeError) as e:
        print(f"중단: {e}\n받은 데까지 저장했습니다. 나중에 같은 명령을 다시 실행하면 이어서 받습니다.", file=sys.stderr)
        sys.exit(2)
    print(f"완료. 호출 {client.calls:,}회")


if __name__ == "__main__":
    main()
