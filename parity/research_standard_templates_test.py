"""Check library download permissions, source rows, media order and editable columns."""
import csv
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/api"))
from app.api import research, research_worksheets
from app.core import auth
from app.core.errors import ApiError
from app.core.scripts.standard_scripts import ROOT, get_standard_script, list_standard_scripts


class StandardTemplatesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.include_router(research.router, prefix="/api")
        app.include_router(research_worksheets.router, prefix="/api")

        @app.exception_handler(ApiError)
        async def failure(_, exc):
            return JSONResponse({"error": exc.message}, status_code=exc.status)

        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        self.actor = auth.CurrentUser("id", "user@example.test", "验收编辑", ["employee"])

    async def download(self, key):
        return await self.client.get("/api/research/standard-scripts/" + key + "/template.csv")

    async def test_task_read_precedes_even_unknown_template_lookup(self):
        for key in ("mask-trial", "missing"):
            self.assertEqual((await self.download(key)).status_code, 401)
            with patch.object(auth, "current_user", AsyncMock(return_value=self.actor)), \
                    patch.object(auth.rbac, "permits", return_value=False) as permits:
                self.assertEqual((await self.download(key)).status_code, 403)
                permits.assert_called_once_with("employee", "task.read")

    async def test_ten_downloads_keep_source_order_and_blank_fill_fields(self):
        summaries = list_standard_scripts()
        self.assertEqual(len(summaries), 10)
        totals = [0, 0, 0]
        with patch.object(auth, "current_user", AsyncMock(return_value=self.actor)), \
                patch.object(auth.rbac, "permits", return_value=True):
            self.assertEqual((await self.download("missing")).status_code, 404)
            for item in summaries:
                key = item["id"]
                response = await self.download(key)
                self.assertEqual(response.status_code, 200, key)
                self.assertIn("text/csv", response.headers["content-type"])
                disposition = unquote(response.headers["content-disposition"])
                self.assertTrue(disposition.startswith("attachment;"))
                self.assertIn(item["title"], disposition)
                self.assertIn("private", response.headers["cache-control"])
                self.assertEqual(response.content, (ROOT / "templates" / (key + ".csv")).read_bytes())
                self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))
                rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"), newline="")))
                expected = [r for r in get_standard_script(key)["lines"] if r["kind"] in ("image", "speech", "direction")]
                self.assertEqual(len(rows), len(expected))
                for i, (row, source) in enumerate(zip(rows, expected), 1):
                    self.assertEqual(int(row["制作顺序"]), i)
                    self.assertEqual(int(row["原稿段号"]), source["paragraph"])
                    self.assertEqual(row["标准原文（供对照）"], source["original"])
                    self.assertEqual(row["参考帧文件名（顺序）"].splitlines(), source["images"])
                    self.assertTrue(row["本行套写任务"].strip())
                    for column in ("本期口播", "本期画面或制作备注", "本期证据或链接", "本期确认（状态／署名／日期）"):
                        self.assertEqual(row[column], "")
                    totals[0] += 1
                    totals[1] += source["kind"] == "speech"
                    totals[2] += len(source["images"])
        self.assertEqual(totals, [263, 182, 108])

    async def test_operating_worksheets_are_downloadable_and_permission_gated(self):
        base = "/api/research/worksheets/"
        self.assertEqual((await self.client.get(base + "sampling.csv")).status_code, 401)
        with patch.object(auth, "current_user", AsyncMock(return_value=self.actor)), \
                patch.object(auth.rbac, "permits", return_value=False):
            self.assertEqual((await self.client.get(base + "sampling.csv")).status_code, 403)
        sheets = {"sampling": "样本视频ID", "gmv-quotes": "完整口播原文", "search-receipts": "实际查询词",
                  "benchmark-decisions": "采用或移除", "script-feedback": "复核状态"}
        with patch.object(auth, "current_user", AsyncMock(return_value=self.actor)), \
                patch.object(auth.rbac, "permits", return_value=True):
            self.assertEqual((await self.client.get(base + "missing.csv")).status_code, 404)
            for sheet, field in sheets.items():
                with self.subTest(sheet=sheet):
                    response = await self.client.get(base + sheet + ".csv")
                    self.assertEqual(response.status_code, 200)
                    self.assertIn("text/csv", response.headers["content-type"])
                    self.assertTrue(response.headers["content-disposition"].startswith("attachment;"))
                    columns = next(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
                    self.assertIn(field, columns)


if __name__ == "__main__":
    unittest.main()