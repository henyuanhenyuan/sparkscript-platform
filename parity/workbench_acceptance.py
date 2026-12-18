"""Browser acceptance against the real API and a disposable, migrated database.

Run after building the web app. WORKBENCH_BROWSER_DIST can select another build.
Third-party sources are loopback fixtures; account and content writes use test data.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import date
import os
from pathlib import Path
import re
import secrets
import socket
import sys
from urllib.parse import urlencode
import uuid

import asyncpg
from fastapi import Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from playwright.async_api import async_playwright, expect
from sqlalchemy.engine import make_url
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
DIST = Path(os.getenv("WORKBENCH_BROWSER_DIST", ROOT / "apps/web/dist")).resolve()
sys.path.insert(0, str(ROOT / "services/api"))

from app.core.config import settings


async def check_workspace(origin):
    async with async_playwright() as playwright:
        options = {"channel": "msedge"} if os.name == "nt" else {}
        browser = await playwright.chromium.launch(headless=True, **options)
        context = await browser.new_context(base_url=origin, viewport={"width": 1440, "height": 960})

        async def isolated(route):
            if route.request.url.startswith(origin + "/"):
                await route.continue_()
            else:
                await route.abort()

        await context.route("**/*", isolated)
        page = await context.new_page()
        page.set_default_timeout(12_000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        headers = {"Origin": origin}

        async def request(method, path, data=None, status=None):
            response = await context.request.fetch(path, method=method, data=data, headers=headers)
            if status is None:
                assert response.ok, (method, path, response.status, (await response.text())[:350])
            else:
                assert response.status == status, (method, path, response.status)
            return response

        async def json_get(path):
            return await (await request("GET", path)).json()

        def button(name, scope=page):
            return scope.get_by_role("button", name=name, exact=True)

        async def nav(label, heading=None):
            link = page.locator(".sidebar nav").get_by_role("link", name=label, exact=True)
            await link.click()
            await expect(link).to_have_attribute("aria-current", "page")
            await expect(page.get_by_role("heading", name=heading or label, exact=True)).to_be_visible()

        async def login(email, password):
            await page.get_by_label("邮箱", exact=True).fill(email)
            await page.get_by_label("密码", exact=True).fill(password)
            await button("登录").click()

        async def add_entry(tab, button_name, title_field, fields):
            await nav(tab)
            await button(button_name).click()
            editor = page.locator("form.editor")
            for label, value in fields.items():
                await editor.get_by_label(label, exact=True).fill(value)
            await button("保存", editor).click()
            target = page.locator(".library-record-row").filter(has_text=fields[title_field])
            await expect(target).to_have_count(1)
            return target

        async def delete_selected(title):
            await page.get_by_label("选择 " + title, exact=True).check()
            await page.get_by_role("button", name=re.compile(r"^删除所选")).click()
            dialog = page.get_by_role("dialog")
            await button("取消", dialog).click()
            await expect(page.get_by_label("选择 " + title, exact=True)).to_be_checked()
            await page.get_by_role("button", name=re.compile(r"^删除所选")).click()
            await button("确认删除", dialog).click()
            await expect(page.get_by_text("已删除 1 条资料。", exact=True)).to_be_visible()
            await expect(page.get_by_text(title, exact=True)).to_have_count(0)

        try:
            await page.goto(origin + "/login")
            await login(settings.admin_email, "incorrect-acceptance-password")
            await expect(page.get_by_role("alert")).to_contain_text("邮箱或密码不正确")
            await login(settings.admin_email, settings.admin_password)
            await expect(page.get_by_role("heading", name="研究总览", exact=True)).to_be_visible()
            await expect(page.locator(".sidebar nav a")).to_have_count(9)
            for days in (7, 90, 30):
                async with page.expect_response(lambda r: f"/api/research-dashboard?days={days}" in r.url) as read:
                    await page.get_by_label("看板统计范围", exact=True).select_option(str(days))
                dashboard = await (await read.value).json()
                assert dashboard["days"] == days and len(dashboard["trend"]) == days
                await expect(page.get_by_text(dashboard["from"] + " — " + dashboard["to"] + " · 上海时间")).to_be_visible()
            await expect(page.get_by_text("可参考的标准成稿", exact=True)).to_have_count(0)
            await expect(page.get_by_text("全部标准成稿", exact=False)).to_have_count(0)
            print("PASS login, sidebar entries, dashboard periods and no standard scripts on overview", flush=True)

            product = "验收保温杯"
            await nav("商品研究")
            await page.get_by_role("link", name="查看历史任务", exact=True).click()
            await expect(page.get_by_role("heading", name="历史任务", exact=True)).to_be_visible()
            await expect(page.get_by_text("暂无历史任务", exact=True)).to_be_visible()
            await page.locator("main").get_by_role("link", name="商品研究", exact=True).click()
            await page.get_by_label("商品链接（选填）", exact=True).fill("https://example.test/thermos")
            await page.get_by_text("设置品类、样本与对标数量", exact=True).click()
            await page.get_by_label("商品名称", exact=True).fill(product)
            await page.get_by_label("商品品类（选填）", exact=True).fill("杯具")
            await page.get_by_label("均衡样本目标（偶数）", exact=True).fill("2")
            await page.get_by_label("对标候选数", exact=True).fill("1")
            async with page.expect_response(lambda r: r.url.endswith("/runs") and r.request.method == "POST") as started:
                await button("创建并开始研究").click()
            run_response = await started.value
            assert run_response.status == 202, await run_response.text()
            await expect(page.get_by_role("heading", name=product, exact=True)).to_be_visible()
            task_id = page.url.split("/research/")[1].split("?")[0]
            recent = {}
            for _ in range(40):
                run_info = await json_get(f"/api/research/{task_id}/runs/active")
                recent = run_info.get("recent") or {}
                if not run_info.get("run") and recent:
                    break
                await asyncio.sleep(.15)
            assert recent and recent["status"] == "completed", recent
            report = await json_get(f"/api/research/{task_id}/source-report/discovery")
            if not report.get("searchSucceeded"):
                task = await json_get(f"/api/research/{task_id}")
                raise AssertionError((recent, task.get("flow"), report))
            await nav("商品研究")
            await page.get_by_label("搜索研究记录", exact=True).fill(product)
            await page.get_by_role("link", name=re.compile(product)).first.click()
            await expect(page.get_by_role("heading", name=product, exact=True)).to_be_visible()
            await page.reload()
            await expect(page.get_by_role("heading", name=product, exact=True)).to_be_visible()
            print("PASS create/start research, real SSE completion, saved receipt, list search and reopen", flush=True)

            await nav("脚本库")
            await page.get_by_role("link", name="新建脚本", exact=True).click()
            await page.get_by_label("脚本标题", exact=True).fill("验收脚本")
            await page.get_by_label("所属商品", exact=True).fill(product)
            await page.get_by_label("段落名称", exact=True).first.fill("开头")
            await page.get_by_label("文案", exact=True).first.fill("展示杯盖硅胶圈。")
            await button("创建脚本").click()
            await expect(page.get_by_role("heading", name="验收脚本", exact=True)).to_be_visible()
            await page.get_by_role("link", name="编辑脚本", exact=True).click()
            await page.get_by_label("脚本标题", exact=True).fill("验收脚本第二版")
            await button("保存修改").click()
            await expect(page.get_by_role("heading", name="验收脚本第二版", exact=True)).to_be_visible()
            script_id = page.url.split("/knowledge/scripts/")[1].split("?")[0]
            assert (await json_get(f"/api/scripts/{script_id}"))["script"]["version"] == 2
            await nav("脚本库")
            await page.get_by_label("搜索资料", exact=True).fill("杯盖硅胶圈")
            await expect(page.get_by_text("验收脚本第二版", exact=True)).to_be_visible()
            await delete_selected("验收脚本第二版")

            creator = await add_entry("达人库", "新增达人", "达人名称", {
                "达人名称": "验收达人", "创作风格": "自然口播", "达人简介": "擅长杯具展示"})
            await creator.locator("summary").click()
            await creator.get_by_label("手动风格标签", exact=True).fill("近景展示")
            await button("添加标签", creator).click()
            await button("移除风格标签 近景展示", creator).click()
            await expect(button("移除风格标签 近景展示", creator)).to_have_count(0)
            await button("根据已保存风格推荐", creator).click()
            await expect(creator.get_by_text("自然口播", exact=True)).to_be_visible()
            await button("采用建议", creator).click()
            await expect(button("移除风格标签 自然讲解", creator)).to_be_visible()
            await button("编辑", creator).click()
            editor = page.locator("form.editor")
            await editor.locator('select[name="status"]').select_option("archived")
            await button("保存", editor).click()
            await expect(page.get_by_text("验收达人", exact=True)).to_have_count(0)
            await page.get_by_label("归档状态", exact=True).select_option("archived")
            await expect(creator.get_by_text("验收达人", exact=True)).to_be_visible()
            await delete_selected("验收达人")

            memory = await add_entry("团队记忆", "新增记忆", "标题", {
                "标题": "验收饮具偏好", "记忆内容": "杯盖硅胶圈需正面近拍。"})
            await nav("记忆设置")
            await button("重建索引").click()
            await expect(page.get_by_text(re.compile(r"已处理 \d+ 份资料，更新 \d+ 个向量"))).to_be_visible(timeout=30_000)
            await page.get_by_label("搜索资料", exact=True).fill("杯盖硅胶圈")
            await button("语义检索").click()
            await expect(page.get_by_text("验收饮具偏好", exact=True)).to_be_visible()
            await button("返回关键词结果").click()
            await page.get_by_label("搜索资料", exact=True).fill("")
            await memory.locator("summary").click()
            await button("归档", memory).click()
            await expect(memory).to_have_count(0)
            await page.get_by_label("归档状态", exact=True).select_option("archived")
            await memory.locator("summary").click()
            await button("恢复", memory).click()
            await expect(memory).to_have_count(0)
            await page.get_by_label("归档状态", exact=True).select_option("active")
            await delete_selected("验收饮具偏好")

            hook = await add_entry("爆款开头库", "新增开头", "标题", {
                "标题": "验收开头", "原视频链接": "https://example.test/video", "来源商品": product,
                "开头原句": "杯盖是这样开的。"})
            await hook.locator("summary").click()
            await button("编辑", hook).click()
            await editor.get_by_role("textbox", name="开头原句", exact=True).fill("从这个角度看杯盖。")
            await button("保存", editor).click()
            await expect(hook.locator(".verbatim")).to_have_text("从这个角度看杯盖。")
            await delete_selected("验收开头")
            print("PASS four libraries: real forms, revision, archive, restore, search, reindex and selected deletion", flush=True)

            await nav("商品研究")
            remove_research = button("删除研究记录 " + product)
            await remove_research.click()
            await button("取消", page.get_by_role("dialog")).click()
            await expect(remove_research).to_be_visible()
            await remove_research.click()
            await button("确认删除", page.get_by_role("dialog")).click()
            await expect(page.get_by_text("已删除研究记录。", exact=True)).to_be_visible()
            await request("GET", f"/api/research/{task_id}", status=404)

            await nav("接口", "HTTP 与数据源")
            await button("添加接口").click()
            await page.get_by_label("连接标识", exact=True).fill("audit-http")
            await page.get_by_label("显示名称", exact=True).fill("验收 HTTP")
            await page.get_by_label("服务根地址", exact=True).fill(origin + "/fixture/http")
            await button("保存连接").click()
            await expect(page.get_by_text("接口配置已保存。", exact=True)).to_be_visible()
            await page.reload()
            await expect(page.get_by_text("验收 HTTP", exact=True)).to_be_visible()
            http_card = page.locator("details.asset").filter(has_text="验收 HTTP")
            await http_card.locator("summary").click()
            await button("测试连接", http_card).click()
            await expect(page.get_by_text("验收 HTTP · 接口已响应。", exact=True)).to_be_visible()
            await page.get_by_role("link", name="MCP 连接", exact=True).click()
            await expect(page.get_by_role("heading", name="MCP 连接", exact=True)).to_be_visible()
            await page.get_by_role("link", name="Skill 管理", exact=True).click()
            await expect(page.get_by_role("heading", name="Skill 管理", exact=True)).to_be_visible()
            await button("添加 Skill").click()
            await page.get_by_label("名称", exact=True).fill("验收技能")
            await page.get_by_label("执行指令", exact=True).fill("只使用事实依据。")
            await button("保存", page.locator("form.editor")).click()
            await expect(page.get_by_text("验收技能", exact=True)).to_be_visible()
            await page.reload()
            await expect(page.get_by_text("验收技能", exact=True)).to_be_visible()
            await page.get_by_role("link", name="模型设置", exact=True).click()
            await expect(page.locator("article.model-card, .model-embedding")).to_have_count(3)
            await expect(page.get_by_label("API Key", exact=True)).to_have_attribute("type", "password")
            print("PASS real settings routes, HTTP probe and Skill persistence", flush=True)

            await nav("账号管理")
            boss_password = secrets.token_urlsafe(24)
            await button("修改我的密码").click()
            await page.get_by_label("当前密码", exact=True).fill("incorrect-acceptance-password")
            await page.get_by_label("新密码（至少 12 位）", exact=True).fill(boss_password)
            await button("更新密码").click()
            await expect(page.get_by_text("当前密码不正确。", exact=True)).to_be_visible()
            await page.get_by_label("当前密码", exact=True).fill(settings.admin_password)
            await button("更新密码").click()
            await expect(page.get_by_text("密码已更新。", exact=True)).to_be_visible()

            email = "audit-employee@example.test"
            password = secrets.token_urlsafe(24)
            await button("添加成员").click()
            await page.get_by_label("姓名", exact=True).fill("验收员工")
            await page.get_by_label("邮箱", exact=True).fill(email)
            await page.get_by_label("初始密码（至少 12 位）", exact=True).fill(password)
            await button("保存成员").click()
            await expect(page.get_by_text("验收员工", exact=True)).to_be_visible()
            member = page.get_by_role("row").filter(has_text=email)
            reset_password = secrets.token_urlsafe(24)
            await button("编辑", member).click()
            await page.get_by_label("姓名", exact=True).fill("验收成员")
            await page.get_by_label("重置密码（选填）", exact=True).fill(reset_password)
            await page.locator('select[name="role"]').select_option("root")
            await page.get_by_label("允许登录", exact=True).uncheck()
            await button("保存成员").click()
            await expect(member).to_contain_text("验收成员")
            await expect(member).to_contain_text("ROOT")
            await expect(member).to_contain_text("已停用")
            await button("退出账号").click()
            await expect(page.get_by_role("heading", name="登录工作台")).to_be_visible()
            await login(email, reset_password)
            await expect(page.get_by_role("alert")).to_contain_text("邮箱或密码不正确")
            await login(settings.admin_email, boss_password)
            await button("编辑", member).click()
            await page.locator('select[name="role"]').select_option("employee")
            await page.get_by_label("允许登录", exact=True).check()
            await button("保存成员").click()
            await expect(member).to_contain_text("已启用")
            await button("退出账号").click()
            await expect(page.get_by_role("heading", name="登录工作台")).to_be_visible()
            await login(email, password)
            await expect(page.get_by_role("alert")).to_contain_text("邮箱或密码不正确")
            await login(email, reset_password)
            await expect(page.get_by_text("当前角色无权访问此页", exact=True)).to_be_visible()
            await expect(page.locator(".sidebar nav a")).to_have_count(3)
            for endpoint in ("/api/users", "/api/integrations", "/api/research-model", "/api/memories", "/api/hooks"):
                await request("GET", endpoint, status=403)
            await nav("商品研究")
            await expect(button("创建并开始研究")).to_be_visible()
            await button("退出账号").click()
            await login(settings.admin_email, boss_password)
            await nav("账号管理")
            await button("删除", member).click()
            await button("取消", member).click()
            await expect(member).to_be_visible()
            await button("删除", member).click()
            await button("确认删除", member).click()
            await expect(member).to_have_count(0)
            assert not errors, errors
            print("PASS member CRUD, password change/reset, access settings, logout and permissions", flush=True)
        finally:
            await context.close()
            await browser.close()


async def serve(listener):
    from app.core import creator_styles, knowledge_sync, llm
    from app.core.research import runs as research_runs
    from app.core.scripts import review_runs as script_review_runs
    from app.core.db import engine
    from app.core.rbac import init_rbac
    from app.core.seed import ensure_admin, seed_rbac
    from app.main import app

    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    settings.research_source_url = settings.research_trusted_bridge_url = origin + "/fixture"

    async def embed(texts, **_kwargs):
        return [[1.0] + [0.0] * 1023 for _ in texts]

    async def recommend(style):
        assert "自然口播" in style
        return [{"label": "自然讲解", "source": "ai", "evidence": "自然口播"}]

    llm.embed = embed
    creator_styles.recommend = recommend

    @asynccontextmanager
    async def lifespan(_):
        await init_rbac()
        await seed_rbac()
        await ensure_admin()
        try:
            yield
        finally:
            await research_runs.shutdown()
            await script_review_runs.shutdown()
            await knowledge_sync.stop()
            await llm.close_client()
            await engine.dispose()

    app.router.lifespan_context = lifespan

    @app.post("/fixture/collect/discovery")
    async def discovery(request: Request):
        body = await request.json()
        query = body.get("query") or body.get("productName") or "验收采样"
        search_url = origin + "/fixture/search?" + urlencode({"q": query})
        return {"sourceUrl": origin + "/fixture/collect/discovery", "productUrl": body["productUrl"], "rows": [],
                "searchSucceeded": True, "searches": [{"query": query, "searchUrl": search_url,
                                                        "observedOn": date.today().isoformat(),
                                                        "candidates": 0, "provider": "verification"}]}

    @app.head("/fixture/http")
    async def http_probe():
        return Response(status_code=204)

    app.mount("/assets", StaticFiles(directory=DIST / "assets"))

    @app.get("/{path:path}")
    async def frontend(path: str):
        return FileResponse(DIST / "index.html")

    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, timeout_graceful_shutdown=5))
    running = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        for _ in range(200):
            if server.started or running.done():
                break
            await asyncio.sleep(.05)
        assert server.started, "Verification server did not start"
        await check_workspace(origin)
    finally:
        server.should_exit = True
        await running


async def main():
    assert (DIST / "index.html").is_file(), f"Build the web app first: {DIST}"
    original = make_url(settings.database_url)
    database = "workbench_browser_" + uuid.uuid4().hex
    assert original.database != database
    connection = await asyncpg.connect(host=original.host, port=original.port or 5432, user=original.username,
                                       password=original.password, database=original.database)
    try:
        await connection.execute(f'CREATE DATABASE "{database}"')
        settings.database_url = original.set(database=database).render_as_string(hide_password=False)
        process = await asyncio.create_subprocess_exec(sys.executable, "-m", "alembic", "upgrade", "head",
            cwd=ROOT / "services/api", env={**os.environ, "DATABASE_URL": settings.database_url},
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, errors = await process.communicate()
        assert not process.returncode, errors.decode(errors="replace")
        settings.session_secret = secrets.token_urlsafe(48)
        settings.admin_email = "audit-boss@example.test"
        settings.admin_password = secrets.token_urlsafe(24)
        settings.admin_name = "验收管理员"
        settings.research_bridge_token = ""
        settings.rpa_local_autostart = False
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            await serve(listener)
    finally:
        await connection.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
        await connection.close()


if __name__ == "__main__":
    asyncio.run(main())