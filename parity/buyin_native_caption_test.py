"""An author's ellipsis inside a complete official caption must not block a board."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))
from app.core import buyin_native as native, buyin_setup as setup, buyin_setup_store as store
from app.core import buyin_snapshots
from app.core.research import sources as sources


class OfficialCaptionPunctuation(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows PowerShell bridge")
    def test_internal_ellipsis_is_kept_but_a_truncated_ending_is_rejected(self):
        cases = [
            ("我勒个头发丝眉笔…此笔一出给到一个夯爆！#眉笔推荐", True),
            ("慢慢来...新手也可以画好眉 #画眉教程", True),
            ("完整标题 #眉笔", True),
            ("原文没有显示完整…", False),
            ("原文没有显示完整...", False),
        ]
        values = base64.b64encode(json.dumps(cases).encode()).decode()
        path = str(native.SCRIPT).replace("'", "''")
        command = (
            "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
            "$tokens=$null; $errors=$null; "
            "$ast=[Management.Automation.Language.Parser]::ParseInput([IO.File]::ReadAllText('" + path
            + "',[Text.Encoding]::UTF8),[ref]$tokens,[ref]$errors); if($errors.Count){throw 'Syntax error'}; "
            "foreach($name in @('Stop-Bridge','Convert-VideoCaption')) { "
            "$fn=$ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name},$true); "
            ". ([scriptblock]::Create($fn.Extent.Text)) }; "
            "$cases=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + values + "'))|ConvertFrom-Json; "
            "$results=@(foreach($case in $cases){try { "
            "$caption=Convert-VideoCaption ($case[0]+' 视频发布时间 2026/11/18'); "
            "@{accepted=$true;description=$caption.Description;publishedAt=$caption.PublishedAt} "
            "} catch { @{accepted=$false;code=$_.Exception.Data['bridgeCode']} }}); "
            "[Console]::Write(($results|ConvertTo-Json -Compress))"
        )
        result = subprocess.run(
            [str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
             "-NoProfile", "-NonInteractive", "-EncodedCommand",
             base64.b64encode(command.encode("utf-16-le")).decode()],
            capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        outcomes = json.loads(result.stdout.decode("utf-8-sig"))
        for (caption, accepted), outcome in zip(cases, outcomes, strict=True):
            with self.subTest(caption=caption):
                self.assertEqual(outcome["accepted"], accepted)
                if accepted:
                    self.assertEqual(outcome["description"], caption)
                    self.assertEqual(outcome["publishedAt"], "2026-11-18")
                else:
                    self.assertEqual(outcome["code"], "incomplete_caption")


class NativeBoardAvailability(unittest.IsolatedAsyncioTestCase):
    async def test_native_window_offers_settlement_and_explains_the_missing_gmv_source(self):
        task = {"id": "task", "productUrl": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=84711"}
        state = {"bridgeMode": "native", "taskId": "task", "sku": "84711", "status": "waiting", "loginVerified": True}
        with patch.object(sources.settings, "buyin_browser_mode", "existing"), \
                patch.object(sources, "get_connection", AsyncMock(return_value=None)), \
                patch.object(buyin_snapshots, "pending_snapshot", return_value=None), \
                patch.object(store, "get", return_value=state), patch.object(setup, "worker_alive", return_value=True):
            default = await sources.buyin_status(task)
            self.assertEqual(default.get("rankingMetric"), "settlement")
            self.assertTrue(default["authenticated"])
            self.assertFalse(default["ready"])
            gmv = await sources.buyin_status({**task, "requestedRankingMetric": "gmv"})
            self.assertEqual(gmv.get("rankingMetric"), "gmv")
            self.assertFalse(gmv["ready"])
            self.assertIn("结算金额榜", gmv["reason"])
            self.assertIn("导入", gmv["reason"])


if __name__ == "__main__":
    unittest.main()