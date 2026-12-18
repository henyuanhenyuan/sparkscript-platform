import { useState, type FormEvent } from "react";
import { KeyRound, Plus } from "lucide-react";
import * as client from "../core/api";
import type { AdminUser, Session } from "../core/types";
import {
  assignableRoles,
  roleLabel,
  roleNames,
  roleOf,
  type Role,
} from "./roles";
import {
  Empty,
  Field,
  fmtDate,
  Header,
  Loading,
  Problem,
  useAction,
  value,
  type LoadResult,
} from "./shared";

export function AccountSettings({ session, result }: {
  session: Session;
  result: LoadResult<{ users: AdminUser[] }>;
}) {
  const action = useAction(),
    choices = assignableRoles(session);
  const [edit, setEdit] = useState<string | null>(null),
    [password, setPassword] = useState(false),
    [note, setNote] = useState(""),
    [removing, setRemoving] = useState<string | null>(null),
    [selectedRole, setSelectedRole] = useState<Role>("employee");
  const target = result.data?.users.find((u) => u.id === edit);
  const promotingBoss =
    !!target && roleOf(target.roles) !== "boss" && selectedRole === "boss";
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget),
      name = value(f, "name"),
      role = value(f, "role") as Role;
    const secret = String(f.get("password") || "");
    await action.run(async () => {
      if (
        !choices.includes(role) ||
        (target && !choices.includes(roleOf(target.roles)!))
      )
        throw Error("当前角色无权修改该账号。");
      if (target)
        await client.updateUser(target.id, {
          name,
          roles: [role],
          ...(secret ? { password: secret } : {}),
          ...(target.id !== session.user?.id
            ? { is_active: f.has("isActive") }
            : {}),
        });
      else
        await client.createUser({
          email: value(f, "email"),
          name,
          password: secret,
          roles: [role],
        });
      if (
        target?.id === session.user?.id &&
        (role !== roleOf(session.roles) || name !== session.name)
      ) {
        window.location.replace(
          role === "employee" ? "/" : "/settings/accounts",
        );
        return;
      }
      setEdit(null);
      setNote("账号设置已保存。");
      result.reload();
    });
  }
  return (
    <>
      <Header
        title="账号管理"
        detail="按角色分配账号权限，维护成员的访问状态。"
        action={
          <button
            className="primary"
            onClick={() => {
              action.clear();
              setNote("");
              setEdit(":new");
              setRemoving(null);
              setSelectedRole("employee");
              setPassword(false);
            }}
          >
            <Plus size={16} />
            添加成员
          </button>
        }
      />
      <section className="glass sheet">
        <div className="section-head">
          <h2>
            团队成员 <small>{result.data?.users.length ?? "—"}</small>
          </h2>
          <button
            onClick={() => {
              action.clear();
              setNote("");
              setPassword(!password);
              setEdit(null);
            }}
          >
            <KeyRound size={14} />
            修改我的密码
          </button>
        </div>
        {password && (
          <form
            className="editor"
            onSubmit={(e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              action.run(async () => {
                await client.changePassword({
                  currentPassword: String(f.get("current")),
                  newPassword: String(f.get("new")),
                });
                setNote("密码已更新。");
                setPassword(false);
              });
            }}
          >
            <div className="form-grid">
              <Field label="当前密码">
                <input
                  name="current"
                  type="password"
                  autoComplete="current-password"
                  required
                />
              </Field>
              <Field label="新密码（至少 12 位）">
                <input
                  name="new"
                  type="password"
                  autoComplete="new-password"
                  minLength={12}
                  maxLength={128}
                  required
                />
              </Field>
            </div>
            <button disabled={action.pending}>更新密码</button>
          </form>
        )}
        {edit && (
          <form key={edit} onSubmit={submit} className="editor">
            <h3>{target ? "编辑成员" : "新成员"}</h3>
            <div className="form-grid">
              <Field label="姓名">
                <input
                  name="name"
                  required
                  maxLength={40}
                  defaultValue={target?.name}
                />
              </Field>
              <Field label="邮箱">
                <input
                  name="email"
                  required
                  type="email"
                  disabled={!!target}
                  defaultValue={target?.email}
                />
              </Field>
              <Field
                label={
                  promotingBoss
                    ? "晋升 BOSS 的新密码（至少 12 位，须与旧密码不同）"
                    : target
                      ? "重置密码（选填）"
                      : "初始密码（至少 12 位）"
                }
              >
                <input
                  name="password"
                  type="password"
                  minLength={12}
                  maxLength={128}
                  required={!target || promotingBoss}
                  autoComplete="new-password"
                />
              </Field>
              <Field label="账号角色">
                <select
                  name="role"
                  value={selectedRole}
                  onChange={(e) => setSelectedRole(e.target.value as Role)}
                >
                  {choices.map((r) => (
                    <option key={r} value={r}>
                      {roleNames[r]}
                    </option>
                  ))}
                </select>
              </Field>
              {target && target.id !== session.user?.id && (
                <label className="checkline">
                  <input
                    type="checkbox"
                    name="isActive"
                    defaultChecked={target.isActive}
                  />
                  允许登录
                </label>
              )}
            </div>
            <div className="actions">
              <button className="primary" disabled={action.pending}>
                保存成员
              </button>
              <button type="button" onClick={() => setEdit(null)}>
                取消
              </button>
            </div>
          </form>
        )}
        <Problem text={action.error} />
        {note && (
          <p className="success" role="status">
            {note}
          </p>
        )}
        {result.error ? (
          <Problem text={result.error} retry={result.reload} />
        ) : !result.data ? (
          <Loading />
        ) : !result.data.users.length ? (
          <Empty title="暂无可管理的成员" />
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>成员</th>
                  <th>角色</th>
                  <th>访问状态</th>
                  <th>最近登录</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {result.data.users.map((u) => (
                  <tr key={u.id}>
                    <td>
                      <b>{u.name}</b>
                      <small>{u.email}</small>
                    </td>
                    <td>{roleLabel(u.roles)}</td>
                    <td>{u.isActive ? "已启用" : "已停用"}</td>
                    <td>{fmtDate(u.lastLoginAt || "")}</td>
                    <td>
                      {choices.includes(roleOf(u.roles)!) ? (
                        <div className="actions">
                          <button
                            onClick={() => {
                              action.clear();
                              setNote("");
                              setEdit(u.id);
                              setSelectedRole(roleOf(u.roles) || "employee");
                              setRemoving(null);
                              setPassword(false);
                            }}
                          >
                            编辑
                          </button>
                          {u.id !== session.user?.id && (
                            <button
                              disabled={action.pending}
                              onClick={() => setRemoving(u.id)}
                            >
                              删除
                            </button>
                          )}
                        </div>
                      ) : (
                        <small>只读</small>
                      )}
                      {removing === u.id && (
                        <div className="inline-confirm">
                          <span>确认删除「{u.name}」的账号？</span>
                          <button onClick={() => setRemoving(null)}>
                            取消
                          </button>
                          <button
                            disabled={action.pending}
                            onClick={() =>
                              action.run(async () => {
                                await client.deleteUser(u.id);
                                setRemoving(null);
                                if (edit === u.id) setEdit(null);
                                setNote("账号已删除。");
                                result.reload();
                              })
                            }
                          >
                            确认删除
                          </button>
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
