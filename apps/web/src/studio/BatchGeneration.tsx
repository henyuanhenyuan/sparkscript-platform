import type { Session } from "../core/types";
import type { Research } from "./researchApi";
import { ScriptCandidates } from "./ScriptCandidates";
import type { Save } from "./SourceVideos";

export function GenerationControls({
  task,
  session,
  busy,
  save,
  stageReady,
  analysisHref,
  benchmarksHref,
  generateCandidates,
  rewriteCandidate,
  adoptCandidate,
}: {
  task: Research;
  session: Session;
  busy: boolean;
  save: Save;
  stageReady: boolean;
  analysisHref: string;
  benchmarksHref: string;
  generateCandidates: (count: number, benchmarkIds: string[]) => void;
  rewriteCandidate: (candidateId: string, reason: string) => void;
  adoptCandidate: (candidateId: string) => void;
}) {
  return (
    <ScriptCandidates
      task={task}
      session={session}
      busy={busy}
      save={save}
      stageReady={stageReady}
      analysisHref={analysisHref}
      benchmarksHref={benchmarksHref}
      generateCandidates={generateCandidates}
      rewriteCandidate={rewriteCandidate}
      adoptCandidate={adoptCandidate}
    />
  );
}
