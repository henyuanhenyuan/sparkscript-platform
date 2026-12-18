"""Tab ownership checks run in Windows PowerShell before any tab may be closed."""
import base64
import json
import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt", "Windows native browser")
class NewWorkTabOwnership(unittest.TestCase):
    def test_only_one_new_tab_with_all_original_tabs_preserved_is_owned(self):
        cases = [(["a", "b"], ["a", "b", "c"], "c"),
                 (["a", "b"], ["a", "b"], None),
                 (["a", "b"], ["a", "c"], None),
                 (["a"], ["a", "b", "c"], None)]
        encoded = base64.b64encode(json.dumps(cases).encode()).decode()
        bridge = str(ROOT / "services/sources/buyin_native.ps1").replace("'", "''")
        links = str(ROOT / "services/sources/buyin_work_links.ps1").replace("'", "''")
        command = ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
                   "foreach($entry in @(@('" + bridge + "','Stop-Bridge'),@('" + links + "','Select-NewWorkTabId'))){ "
                   "$tokens=$null;$errors=$null;$ast=[Management.Automation.Language.Parser]::ParseInput([IO.File]::ReadAllText($entry[0],[Text.Encoding]::UTF8),[ref]$tokens,[ref]$errors);"
                   "if($errors.Count){throw 'Syntax error'};$name=$entry[1];"
                   "$fn=$ast.Find({param($n)$n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name},$true);"
                   ". ([scriptblock]::Create($fn.Extent.Text))};"
                   "$cases=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + encoded + "'))|ConvertFrom-Json;"
                   "$out=@(foreach($case in $cases){try{Select-NewWorkTabId $case[0] $case[1]}catch{$null}});"
                   "[Console]::Write((@{values=$out}|ConvertTo-Json -Compress))")
        result = subprocess.run([str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                                 "-NoProfile", "-NonInteractive", "-EncodedCommand", base64.b64encode(command.encode("utf-16-le")).decode()],
                                capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(json.loads(result.stdout.decode("utf-8-sig"))["values"], ["c", None, None, None])
