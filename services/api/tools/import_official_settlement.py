"""Stage an operator-captured official settlement snapshot for the ordinary authenticated collection route."""
import argparse
import asyncio
import json
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from app.core import buyin_official_rows as originals
from app.core import buyin_setup_store as store, buyin_snapshots
from app.core.research import store as research_store
from app.core.buyin_product_entry import find_promotion, promotion_page
from app.core.db import engine
from app.core.errors import ApiError
from app.core.research.evidence import ingest
from app.core.research.sources import buyin_sku


def read_export(path):
    if path.stat().st_size>6*1024**2:
        raise ValueError("文件超过6MB")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def caption(value):
    return "".join(unicodedata.normalize("NFKC",value).split())


def confirm_links(rows, previous, witnesses):
    """Match an existing authorized observation or independent work metadata to each exported link."""
    originals.reconcile_links(previous,rows)
    old={(r.get("sourceSnapshotId"),r["settlementRank"]):r for r in previous}
    for row in rows:
        link=row.get("url")
        same=old.get((row["sourceSnapshotId"],row["settlementRank"]),{})
        matches={originals.work_url(w["url"]) for w in witnesses
                 if w.get("url") and w.get("author")==row["author"]
                 and str(w.get("date","")).replace("/","-")==row["publishedAt"]
                 and isinstance(w.get("description"),str) and caption(w["description"])==caption(row["description"])}
        if link and link!=originals.work_url(same.get("url")) and matches!={link}:
            raise ValueError(f"第 {row['settlementRank']} 名新链接需要作品实读的作者、日期及完整原文作交叉核对，可先保留空链接")
        if not link and len(matches)==1:
            row["url"]=matches.pop()
            row["linkStatus"]="verified"


async def run(args):
    binding=read_export(args.file)
    if binding.get("evidenceType")!=originals.KIND or binding.get("mediaType")!="视频":
        raise ValueError("请选择完整的官方视频结算榜采集快照")
    task=await research_store.read(args.task_id)
    sku=buyin_sku(task)
    promotion=await find_promotion(task["id"],sku)
    if not sku or not promotion or binding.get("promotionId")!=promotion or binding.get("reportUrl")!=promotion_page(promotion):
        raise ValueError("采集页与当前商品已核验的官方推广详情地址不一致")
    key,rows=originals.read_capture(binding,sku)
    confirm_links(rows,task.get("settlement") or [],read_export(args.work_details) if args.work_details else [])
    binding["rows"]=rows
    report={"sourceUrl":binding["reportUrl"],"productUrl":task["productUrl"],"rows":rows,"rankingMetric":"settlement"}
    captured=datetime.fromisoformat(binding["observedAt"])
    ingest(task,"buyin",report,observed_on=captured.astimezone(originals.CHINA).date(),official_rows=True)
    token=originals.digest([key,[r["url"] for r in rows]])[:32]
    print(f"官方原行 10 条，已核作品 {sum(bool(r['url']) for r in rows)}/10，快照 {key}")
    if args.check:
        return
    folder=store.directory()
    store.private_dir(folder)
    with store.lock(folder):
        pointer=buyin_snapshots.task_folder(folder,task["id"])/"current-settlement.json"
        latest=store.get(pointer)
        if latest.get("sourceSnapshotId") and latest.get("sourceSnapshotId")!=key and latest.get("capturedAt") and datetime.fromisoformat(latest["capturedAt"])>=captured:
            raise ValueError("已经存在更新的正式原行快照，请核对观察时间")
        if latest.get("id")==token:
            print("相同原行与链接已经登记")
            return
        if latest.get("sourceSnapshotId")==key:
            staged=store.get(pointer.parent/(latest["id"]+".json"))["rows"]
            originals.reconcile_links(staged,rows)
            token=originals.digest([key,[r["url"] for r in rows]])[:32]
            if latest.get("id")==token:
                print("相同原行与链接已经登记")
                return
        metadata=buyin_snapshots.publish_snapshot(folder,{"runId":token,"taskId":task["id"],"sku":sku},binding)
        if not metadata:
            raise ValueError("官方快照未通过校验")
    print("快照已登记，可通过当前研究任务的「读取结算榜」采集")


async def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-id",required=True)
    parser.add_argument("--file",type=Path,required=True)
    parser.add_argument("--work-details",type=Path,help="可选独立作品核对记录，每项含 url、author、description、date")
    parser.add_argument("--check",action="store_true",help="只读校验文件及当前任务")
    try:
        await run(parser.parse_args())
    finally:
        await engine.dispose()


if __name__=="__main__":
    try:
        asyncio.run(main())
    except (KeyError,ValueError,TypeError,ApiError,OSError) as exc:
        raise SystemExit(getattr(exc,"message",str(exc)))