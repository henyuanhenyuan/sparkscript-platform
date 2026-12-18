import uuid

from sqlalchemy import text

from app.core import rbac
from app.core.config import settings
from app.core.db import session_factory
from app.core.security import hash_password

PERMISSIONS = [
    ("session.read", "读取自己的会话", "会话"),
    ("user.read", "查看用户", "用户"),
    ("user.manage", "管理用户", "用户"),
    ("role.read", "查看角色", "角色"),
    ("legacy.workflow", "访问旧版创作管理入口", "产品任务"),
    ("knowledge.apply", "应用业务知识撰写脚本", "知识"),
    ("script.read", "查看脚本", "脚本"),
    ("script.create", "新建脚本", "脚本"),
    ("script.business_review", "审核业务脚本与请求重写", "脚本"),
    ("library.delete", "删除资料库条目", "资料库"),
    ("script.approve", "确认定稿", "脚本"),
    ("script.reject", "否决或撤销否决", "脚本"),
    ("script.retry", "重试自动改稿", "脚本"),
    ("script.sentences", "切换逐句与锁定句子", "脚本"),
    ("feedback.submit", "提交反馈", "反馈"),
    ("feedback.edit_own", "修改自己的草稿", "反馈"),
    ("review.submit", "提交复核", "反馈"),
    ("task.read", "查看产品任务", "产品任务"),
    ("task.write", "编辑产品任务", "产品任务"),
    ("task.delete", "删除商品研究记录", "产品任务"),
    ("task.judge", "保存对标判断", "产品任务"),
    ("task.attach_hooks", "关联开头库", "产品任务"),
    ("hook.read", "查看开头库", "开头库"),
    ("hook.write", "编辑开头库", "开头库"),
    ("hook.attach", "加入产品任务", "开头库"),
    ("export.run", "导出资料", "导出"),
    ("knowledge.read", "检索知识库", "知识"),
    ("knowledge.manage", "重建知识库索引", "知识"),
    ("memory.read", "查看团队记忆", "记忆"),
    ("memory.write", "编辑团队记忆", "记忆"),
    ("audit.read", "查看审计", "运营"),
    ("mcp.invoke", "AI 工具调用", "服务"),
    ("mcp.manage", "登记 MCP 服务", "服务"),
    ("rpa.invoke", "影刃 RPA 入站调用", "服务"),
    ("skill.read", "查看写作技能", "技能"),
    ("skill.manage", "编辑写作技能", "技能"),
    ("creator.read", "查看达人库", "达人"),
    ("creator.write", "编辑达人库", "达人"),
    ("collection.read", "查看收集库", "收集"),
    ("collection.write", "编辑收集库", "收集"),
    ("assistant.read", "使用智能问答", "问答"),
    ("collection.ingest", "影刀采集入库", "服务"),
    ("rewrite.claim", "领取改稿任务", "服务"),
    ("metrics.read", "查看指标", "运维"),
]

BUILTIN_ROLES = {
    "boss": ("BOSS · 超级管理员", ["*"]),
    "root": ("ROOT · 业务与账号管理", [code for code, _, _ in PERMISSIONS]),
    "employee": ("员工 · 商品研究与脚本", ["session.read","task.read","task.write","task.judge",
                                        "script.read","script.create","script.business_review","knowledge.apply"]),
}


async def seed_rbac() -> None:
    async with session_factory.begin() as session:
        await session.execute(text("SELECT pg_advisory_xact_lock(712043, 15)"))
        await session.execute(text("""
            INSERT INTO permissions (code, description, group_name) VALUES (:code, :description, :group_name)
            ON CONFLICT (code) DO UPDATE SET description=EXCLUDED.description,group_name=EXCLUDED.group_name
        """), [{"code": code, "description": label, "group_name": group} for code, label, group in PERMISSIONS])
        await session.execute(text("""
            INSERT INTO roles (name,description,builtin) VALUES (:name,:description,true)
            ON CONFLICT (name) DO UPDATE SET description=EXCLUDED.description,builtin=true
        """), [{"name": role, "description": description} for role,(description, _) in BUILTIN_ROLES.items()])
        await session.execute(text("DELETE FROM casbin_rule"))
        await session.execute(text("INSERT INTO casbin_rule(ptype,v0,v1,v2) VALUES ('p',:role,:code,'access')"),
                              [{"role": role, "code": code} for role,(_, codes) in BUILTIN_ROLES.items() for code in codes])
    await rbac.reload()


async def ensure_admin() -> None:
    async with session_factory.begin() as session:
        await session.execute(text("SELECT pg_advisory_xact_lock(712043, 15)"))
        exists = (await session.execute(text("SELECT EXISTS(SELECT 1 FROM users WHERE role='boss' AND is_active)"))).scalar_one()
        if exists:
            return
        email = settings.admin_email.strip().lower()
        if not email or len(settings.admin_password) < 12:
            raise RuntimeError("没有可登录的 BOSS。请设置新的 ADMIN_EMAIL 和至少 12 位的 ADMIN_PASSWORD 后重启。")
        if (await session.execute(text("SELECT id FROM users WHERE lower(email)=:email"), {"email":email})).first():
            raise RuntimeError("需要恢复 BOSS。请将 ADMIN_EMAIL 设为一个未占用的受控邮箱并设置新密码后重启。既有账号将保留。")
        await session.execute(text("""
            INSERT INTO users (id,email,name,password_hash,role) VALUES (:id,:email,:name,:password_hash,'boss')
        """), {"id": str(uuid.uuid4()), "email": email, "name": settings.admin_name,
               "password_hash": hash_password(settings.admin_password)})
