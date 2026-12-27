#!/usr/bin/env python3
"""새로 확정되어 저장소에 커밋할 월별 파일을 출력한다(GitHub Actions용). 없으면 아무것도 출력하지 않는다."""
import subprocess

from common import MANIFEST, ROOT, TRADES, read_manifest, settled

manifest = read_manifest()
files = [str((TRADES / f"{ym}.csv.gz").relative_to(ROOT)) for ym in manifest if settled(ym, manifest)]
if files:
    changed = subprocess.run(["git", "status", "--porcelain", "--", *files], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout
    names = [line[3:] for line in changed.splitlines()]
    if "data/trades/" in names:  # 폴더 전체가 아직 커밋되지 않은 경우
        names = files
    if names:
        print("\n".join([*names, str(MANIFEST.relative_to(ROOT))]))
