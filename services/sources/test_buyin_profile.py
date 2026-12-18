import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from buyin import read_report
from buyin_browser import launch_options
from buyin_profile import PROJECT_ROOT, auth_directory, profile, task_sku

TEMPLATE="https://buyin.jinritemai.com/dashboard?product_id={productId}"
PRODUCT="https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123"
STATE={"cookies":[{"name":"test","value":"fixture","domain":".jinritemai.com","expires":-1}],"origins":[]}


class ProfileTests(unittest.TestCase):
    def test_relative_private_directory_is_independent_of_service_working_directory(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{"BUYIN_AUTH_DIR":"./var/buyin"}):
            original=Path.cwd()
            try:
                os.chdir(tmp)
                self.assertEqual(auth_directory().resolve(),(PROJECT_ROOT/"var"/"buyin").resolve())
            finally:
                os.chdir(original)

    def test_active_profile_changes_are_immediate_and_pair_credentials_and_template(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{"BUYIN_AUTH_DIR":tmp,"RPA_BUYIN_URL":"","RPA_BUYIN_STATE":""}):
            root=Path(tmp)
            self.assertFalse(profile().capabilities()["ready"])
            active=root/"profiles"/"run1"
            active.mkdir(parents=True)
            (active/"report-url.txt").write_text(TEMPLATE)
            (active/"storage-state.json").write_text(json.dumps(STATE))
            pointer=root/"active.json"
            pointer.write_text(json.dumps({"profile":"run1"}))
            flags = profile().capabilities()
            self.assertTrue(flags["ready"] and flags["hasSession"] and flags["hasTemplate"])
            self.assertFalse(flags["hasProductBinding"])
            pointer.write_text(json.dumps({"profile":"../run1"}))
            self.assertFalse(profile().capabilities()["ready"])
            pointer.write_text(json.dumps({"profile":"run1"}))
            (active/"storage-state.json").write_text(json.dumps({"cookies":[dict(STATE["cookies"][0],expires=1)]}))
            self.assertFalse(profile().capabilities()["hasSession"])
            (active/"report-url.txt").write_text(TEMPLATE.replace("buyin.jinritemai.com","unrelated.test"))
            self.assertFalse(profile().capabilities()["hasTemplate"])

    def test_edge_choice_and_report_launch_use_the_same_verified_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            edge=folder/"Microsoft/Edge/Application/msedge.exe"
            edge.parent.mkdir(parents=True)
            edge.touch()
            state=folder/"state.json"
            state.write_text(json.dumps(STATE))
            chromium=MagicMock(executable_path=str(folder/"chromium"))
            page=chromium.launch.return_value.new_context.return_value.new_page.return_value
            page.url=TEMPLATE.replace("{productId}","123")
            client=MagicMock()
            client.__enter__.return_value.chromium=chromium
            with patch.dict(os.environ,{"ProgramFiles(x86)":tmp,"PROGRAMFILES":"","LOCALAPPDATA":"","RPA_BUYIN_URL":TEMPLATE,"RPA_BUYIN_STATE":str(state)}), \
                    patch("buyin_browser.sys.platform","win32"), patch("playwright.sync_api.sync_playwright",return_value=client), \
                    patch("buyin_scope.verify_report",return_value={"productId":"123","reportUrl":page.url}), patch("buyin.extract_rows",return_value=[]):
                read_report({"productUrl":PRODUCT})
                chromium.launch.assert_called_once_with(channel="msedge",executable_path=str(edge))
                chromium.launch.return_value.new_context.assert_called_once_with(storage_state=str(state),locale="zh-CN")
            bundle=folder/"chromium"
            bundle.touch()
            with patch("buyin_browser.sys.platform","linux"):
                self.assertEqual(launch_options(SimpleNamespace(executable_path=str(bundle))),{"executable_path":str(bundle)})
                self.assertIsNone(launch_options(SimpleNamespace(executable_path=str(folder/"absent"))))

    def test_saved_login_can_exist_without_report_and_fixed_report_matches_one_official_sku(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{"BUYIN_AUTH_DIR":tmp,"RPA_BUYIN_URL":"","RPA_BUYIN_STATE":""}):
            root = Path(tmp)
            session = root/"sessions"/"operator"
            session.mkdir(parents=True)
            (session/"storage-state.json").write_text("opaque test contents")
            (root/"login.json").write_text(json.dumps({"profile":"operator","actor":"test"}))
            with patch("buyin_profile._state_ready", return_value=False):
                self.assertTrue(profile().capabilities("123")["hasSession"])
                self.assertFalse(profile().capabilities("123")["ready"])
            active = root/"profiles"/"bound"
            active.mkdir(parents=True)
            (active/"storage-state.json").write_text("opaque test contents")
            (active/"report-binding.json").write_text(json.dumps({"mode":"product","productId":"123",
                "reportUrl":"https://buyin.jinritemai.com/report"}))
            (root/"active.json").write_text(json.dumps({"profile":"bound"}))
            for sku in (None, "321", "1234"):
                self.assertFalse(profile().capabilities(sku)["ready"])
            flags = profile().capabilities("123")
            self.assertTrue(flags["ready"] and flags["hasProductBinding"] and flags["productMatches"])
            self.assertIsNone(task_sku({"productUrl":"https://unrelated.test/ecommerce/?id=123","resolvedUrl":PRODUCT}))
            self.assertIsNone(task_sku({"productUrl":PRODUCT,"resolvedUrl":PRODUCT+"4"}))
            share = "https://www.iesdouyin.com/share/video/456/"
            self.assertIsNone(task_sku({"productUrl": share}))
            self.assertEqual(task_sku({"productUrl": share, "resolvedUrl": PRODUCT}), "123")
            self.assertIsNone(task_sku({"productUrl": share.replace("/video/", "/account/"), "resolvedUrl": PRODUCT}))
            with self.assertRaisesRegex(Exception,"其他商品"):
                read_report({"productUrl":PRODUCT+"4"})
