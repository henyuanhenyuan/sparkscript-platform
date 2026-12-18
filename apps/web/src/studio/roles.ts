import type { Session } from "../core/types";

export const roleNames = {
  boss: "BOSS",
  root: "ROOT",
  employee: "员工",
} as const;
export type Role = keyof typeof roleNames;
export function roleOf(roles: string[]): Role | undefined {
  const role = roles[0];
  return roles.length === 1 && Object.hasOwn(roleNames, role)
    ? (role as Role)
    : undefined;
}
export function roleLabel(roles: string[]) {
  const role = roleOf(roles);
  return role ? roleNames[role] : "未分配角色";
}
export function assignableRoles(session: Session): Role[] {
  const actor = roleOf(session.roles);
  return actor === "boss"
    ? ["boss", "root", "employee"]
    : actor === "root"
      ? ["root", "employee"]
      : [];
}
// Research tools may retrieve materials on the server. Staff-facing pages remain limited to the workflow.
const employeeActions = new Set([
  "task.read",
  "task.write",
  "task.judge",
  "script.read",
  "script.create",
  "script.business_review",
]);
export function can(session: Session, ...codes: string[]) {
  const role = roleOf(session.roles);
  return (
    !!role &&
    codes.some(
      (code) =>
        (role !== "employee" || employeeActions.has(code)) &&
        (session.permissions.includes(code) ||
          session.permissions.includes("*")),
    )
  );
}
