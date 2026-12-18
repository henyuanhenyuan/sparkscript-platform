import test from "node:test";
import assert from "node:assert/strict";
import { savedVersions, compareVersions } from "../src/studio/versionDiff.ts";

const part = (id, speech, visual = "") => ({ id, label: "同名分镜", speech, visual });
const saved = (number, segments) => ({ number, segments });

test("matches stable ids and displays additions, removals and the exact saved text", () => {
  const before = saved(1, [part("a", " 保留。\n", "老画面"), part("b", "删除"), part("d", "前稿")]);
  const after = saved(2, [part("d", "修改"), part("c", "新增"), part("a", " 保留。\n", "")]);
  const changes = compareVersions(before, after);
  assert.deepEqual(changes.map(p => [p.id, p.kind]), [["d","changed"],["c","added"],["a","changed"],["b","removed"]]);
  assert.deepEqual(changes[0].fields,[{field:"speech",before:"前稿",after:"修改"}]);
  assert.deepEqual(changes[2].fields,[{field:"visual",before:"老画面",after:""}]);
  assert.equal(changes[1].fields[0].before, undefined);
  assert.equal(changes[3].fields[0].after, undefined);
});

test("handles missing snapshots, non-neighboring versions and duplicate or missing ids", () => {
  const after=saved(3,[part("a","最新")]);
  for(const previous of [saved(1,[part("a","初稿")]),saved(2,[]),saved(2,[{id:"a",speech:"缺画面"}]),
    saved(2,[part("a","甲"),part("a","乙")]),saved(2,[part("","甲")])]){
    assert.equal(compareVersions(previous,after),null);
  }
  assert.deepEqual(compareVersions(saved(2,after.segments),after),[]);
});

test("uses only real snapshots and the returned current document, preserves actual version metadata", () => {
  const current={version:3,segments:[part("a","当前")],updatedAt:"today"};
  assert.deepEqual(savedVersions([],current).map(v=>v.number),[3]);
  const versions=[saved(1,[part("a","甲")]),{...saved(3,[]), authorName:"作者"}, saved(2,[part("a","乙")])];
  const result=savedVersions(versions,current);
  assert.deepEqual(result.map(v=>v.number),[3,2,1]);
  assert.equal(result[0].authorName,"作者");
  assert.equal(result[0].segments[0].speech,"当前");
});
