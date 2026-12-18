"""The production team's original blank operating worksheets."""
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

from app.core import auth
from app.core.errors import ApiError

router = APIRouter(prefix="/research/worksheets", tags=["research worksheets"],
                   dependencies=[Depends(auth.require_permission("task.read"))])
DIRECTORY = Path(__file__).resolve().parents[1] / "research_worksheets"
TITLES = {"sampling":"01 商品采样", "gmv-quotes":"02 成交榜与逐句卖点",
          "search-receipts":"03 搜索执行回执", "benchmark-decisions":"04 候选取舍与补位",
          "script-feedback":"05 脚本反馈与版本"}


@router.get("/{sheet}.csv", response_class=FileResponse)
async def worksheet(sheet: str):
    if sheet not in TITLES:
        raise ApiError(404, "没有这份研究操作表。")
    return FileResponse(DIRECTORY / (sheet + ".csv"), media_type="text/csv", filename=TITLES[sheet]+".csv",
                        headers={"Cache-Control":"private, max-age=3600"})
