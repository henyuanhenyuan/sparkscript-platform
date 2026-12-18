import type { Research, ResearchRun } from "./researchApi";

/** A mutation may already have scheduled its continuation within the same transaction. */
export function resumeSavedResearch(
  task: Research,
  continuedRun: ResearchRun | undefined,
  attach: (run: ResearchRun) => void,
  start: (task: Research, action: "continue") => Promise<void>,
) {
  if (continuedRun) {
    attach(continuedRun);
    return;
  }
  return start(task, "continue");
}
