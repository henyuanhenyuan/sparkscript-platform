import assert from "node:assert/strict";
import test from "node:test";
import { assignableRoles, can, roleLabel } from "../src/studio/roles.ts";

test("account management offers only the roles the actor can assign", () => {
  assert.deepEqual(assignableRoles({ roles: ["boss"] }), [
    "boss",
    "root",
    "employee",
  ]);
  assert.deepEqual(assignableRoles({ roles: ["root"] }), ["root", "employee"]);
  assert.deepEqual(assignableRoles({ roles: ["employee"] }), []);
  assert.deepEqual(
    ["boss", "root", "employee"].map((role) => roleLabel([role])),
    ["BOSS", "ROOT", "员工"],
  );
});

test("employee workflow remains available while administration and knowledge management stay hidden", () => {
  const employee = { roles: ["employee"], permissions: ["*"] };
  for (const action of [
    "task.read",
    "task.write",
    "task.judge",
    "script.read",
    "script.create",
    "script.business_review",
  ]) {
    assert.equal(can(employee, action), true, action);
  }
  for (const action of [
    "creator.read",
    "hook.read",
    "memory.read",
    "knowledge.read",
    "knowledge.manage",
    "skill.read",
    "mcp.manage",
    "user.manage",
    "script.approve",
  ]) {
    assert.equal(can(employee, action), false, action);
  }
});

test("roles never confer an operation missing from the current session", () => {
  assert.equal(
    can({ roles: ["root"], permissions: ["task.read"] }, "user.manage"),
    false,
  );
  assert.equal(
    can({ roles: ["employee"], permissions: [] }, "task.write"),
    false,
  );
  for (const roles of [[], ["owner"], ["root", "employee"]]) {
    assert.equal(can({ roles, permissions: ["*"] }, "task.read"), false);
  }
});
