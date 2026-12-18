"""Reduce login accounts to one fixed role and archive the superseded policies."""

from alembic import op

revision = "0015_fixed_roles"
down_revision = "0014_research_dashboard"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE TABLE rbac_roles_before_0015 AS TABLE roles")
    op.execute("CREATE TABLE rbac_rules_before_0015 AS TABLE casbin_rule")
    op.execute("ALTER TABLE users ADD COLUMN role text NOT NULL DEFAULT 'employee' CHECK(role IN ('boss','root','employee'))")
    op.execute("""
        UPDATE users u SET role=assigned.role FROM (
            SELECT v0, CASE WHEN bool_or(v1='owner') THEN 'boss'
                            WHEN bool_or(v1='admin') THEN 'root' ELSE 'employee' END AS role
            FROM casbin_rule WHERE ptype='g' GROUP BY v0
        ) assigned WHERE assigned.v0='user:' || u.id
    """)
    op.execute("CREATE INDEX users_active_role ON users(role) WHERE is_active")
    op.execute("CREATE TABLE rbac_users_before_0015 AS SELECT id,role FROM users")
    op.execute("DELETE FROM casbin_rule")
    op.execute("DELETE FROM roles")
    op.execute("ALTER TABLE roles ADD CONSTRAINT fixed_role_names CHECK (name IN ('boss','root','employee') AND builtin)")


def downgrade():
    op.execute("ALTER TABLE roles DROP CONSTRAINT fixed_role_names")
    op.execute("DELETE FROM roles")
    op.execute("INSERT INTO roles SELECT * FROM rbac_roles_before_0015")
    op.execute("DELETE FROM casbin_rule")
    op.execute("""
        INSERT INTO casbin_rule(ptype,v0,v1,v2,v3,v4,v5)
        SELECT r.ptype,r.v0,r.v1,r.v2,r.v3,r.v4,r.v5 FROM rbac_rules_before_0015 r
        WHERE r.ptype<>'g' OR r.v0 NOT LIKE 'user:%' OR EXISTS (
            SELECT 1 FROM users u JOIN rbac_users_before_0015 old ON old.id=u.id
            WHERE r.v0='user:' || u.id AND u.role=old.role
        )
    """)
    op.execute("""
        INSERT INTO casbin_rule(ptype,v0,v1)
        SELECT 'g','user:'||u.id, CASE u.role WHEN 'boss' THEN 'owner' WHEN 'root' THEN 'admin' ELSE 'member' END
        FROM users u WHERE NOT EXISTS (
            SELECT 1 FROM casbin_rule r WHERE r.ptype='g' AND r.v0='user:' || u.id)
    """)
    op.execute("DELETE FROM permissions WHERE code IN ('legacy.workflow','knowledge.apply')")
    op.execute("ALTER TABLE users DROP COLUMN role")
    for name in ("rbac_users_before_0015","rbac_roles_before_0015","rbac_rules_before_0015"):
        op.execute("DROP TABLE " + name)
