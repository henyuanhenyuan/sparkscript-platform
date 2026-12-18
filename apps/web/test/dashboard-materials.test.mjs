import assert from "node:assert/strict";
import test from "node:test";
import { dashboardEvidence, dashboardNext } from "../src/studio/dashboardResearch.ts";

const task = {
  id:"task-1", category:"眼部护理", productName:"涂抹眼膜", step:"benchmarks", acceptedIds:[], candidateCount:3, benchmarks:[],
  buyin:[{ id:"g1", title:"本期视频", transcript:"这款可以在睡前厚敷。", url:"https://example.org/evidence"}],
  points:[{label:"适合厚敷", evidence:[{videoId:"g1",field:"transcript",quote:"这款可以在睡前厚敷。"}]}],
};
test("task product and attributed evidence resolve to a work link", () => {
  assert.deepEqual(dashboardEvidence(task).map(e=>e.url),["https://example.org/evidence"]);
  assert.equal(dashboardNext(task).label,"检索与筛选对标");
});
test("an untraceable quote is not listed", () => {
  assert.deepEqual(dashboardEvidence({...task,buyin:[]}),[]);
});
test("a new task has a safe next step",()=>{
  assert.match(dashboardNext({...task,step:"discovery",discovery:{total:0}}).detail,/0 条/);
});
