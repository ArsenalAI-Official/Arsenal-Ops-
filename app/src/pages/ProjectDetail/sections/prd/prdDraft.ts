/**
 * Draft model for the "Project Overview" (PRD analysis) editor, plus the pure
 * conversions between it and the wire shapes.
 *
 * The saved analysis is AI-produced JSON with several nested shapes. Editing it
 * directly would mean a form full of `string | null | undefined` unions, so the
 * editor works on a flattened, always-defined draft and converts on save.
 * Both directions live here (no React) so they can be unit-tested.
 */
import type { PrdAnalysisResponse, PrdAnalysisUpdate } from '@/client';

export interface ToolCategoryDraft {
  category: string;
  /** Comma-separated tool names — one input per category beats a nested
   *  add/remove tree for what is usually 2-4 short strings. */
  tools: string;
}

export interface CostItemDraft {
  item: string;
  cost: string;
}

export interface RiskDraft {
  risk: string;
  impact: string;
  mitigation: string;
}

export interface TimelinePhaseDraft {
  phase: string;
  duration: string;
  /** Comma-separated task names, same rationale as ToolCategoryDraft.tools. */
  tasks: string;
}

export interface PrdAnalysisDraft {
  summary: string;
  keyFeatures: string[];
  technicalRequirements: string[];
  recommendedTools: ToolCategoryDraft[];
  infraMonthly: string;
  infraAnnual: string;
  infraBreakdown: CostItemDraft[];
  risks: RiskDraft[];
  timeline: TimelinePhaseDraft[];
}

/** Split a comma-separated input into trimmed, non-empty values. */
export const splitList = (value: string): string[] =>
  value
    .split(',')
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);

const joinList = (values: readonly string[] | null | undefined): string =>
  (values ?? []).join(', ');

export const toDraft = (analysis: PrdAnalysisResponse): PrdAnalysisDraft => ({
  summary: analysis.summary ?? '',
  keyFeatures: [...(analysis.key_features ?? [])],
  technicalRequirements: [...(analysis.technical_requirements ?? [])],
  recommendedTools: Object.entries(analysis.recommended_tools ?? {}).map(([category, tools]) => ({
    category,
    tools: joinList(tools),
  })),
  infraMonthly: analysis.cost_analysis?.infrastructure?.monthly ?? '',
  infraAnnual: analysis.cost_analysis?.infrastructure?.annual ?? '',
  infraBreakdown: (analysis.cost_analysis?.infrastructure?.breakdown ?? []).map((entry) => ({
    item: entry.item ?? '',
    cost: entry.cost ?? '',
  })),
  risks: (analysis.risks ?? []).map((entry) => ({
    risk: entry.risk ?? '',
    impact: entry.impact ?? '',
    mitigation: entry.mitigation ?? '',
  })),
  timeline: (analysis.timeline ?? []).map((phase) => ({
    phase: phase.phase ?? '',
    duration: phase.duration ?? '',
    tasks: joinList(phase.tasks),
  })),
});

/**
 * Build the PUT payload. Rows the user emptied out are dropped rather than
 * saved as blanks, and the parts of `cost_analysis` the editor doesn't expose
 * (`development`, `total_estimated`) are carried over from `analysis` — the
 * backend replaces the whole JSON column, so anything omitted here is lost.
 */
export const draftToUpdate = (
  draft: PrdAnalysisDraft,
  analysis: PrdAnalysisResponse,
): PrdAnalysisUpdate => {
  const recommendedTools: Record<string, string[]> = {};
  draft.recommendedTools.forEach(({ category, tools }) => {
    const name = category.trim();
    if (name.length === 0) return;
    recommendedTools[name] = splitList(tools);
  });

  return {
    summary: draft.summary.trim(),
    key_features: draft.keyFeatures.map((f) => f.trim()).filter((f) => f.length > 0),
    technical_requirements: draft.technicalRequirements
      .map((r) => r.trim())
      .filter((r) => r.length > 0),
    recommended_tools: recommendedTools,
    cost_analysis: {
      ...(analysis.cost_analysis ?? {}),
      infrastructure: {
        monthly: draft.infraMonthly.trim(),
        annual: draft.infraAnnual.trim(),
        breakdown: draft.infraBreakdown
          .filter(({ item, cost }) => item.trim().length > 0 || cost.trim().length > 0)
          .map(({ item, cost }) => ({ item: item.trim(), cost: cost.trim() })),
      },
    },
    risks: draft.risks
      .filter(({ risk }) => risk.trim().length > 0)
      .map(({ risk, impact, mitigation }) => ({
        risk: risk.trim(),
        impact: impact.trim(),
        mitigation: mitigation.trim(),
      })),
    timeline: draft.timeline
      .filter(({ phase }) => phase.trim().length > 0)
      .map(({ phase, duration, tasks }) => ({
        phase: phase.trim(),
        duration: duration.trim(),
        tasks: splitList(tasks),
      })),
  };
};

/** Count of populated sub-sections — drives the collapsed-state summary line. */
export const countAnalysisSections = (analysis: PrdAnalysisResponse) => ({
  features: analysis.key_features?.length ?? 0,
  requirements: analysis.technical_requirements?.length ?? 0,
  risks: analysis.risks?.length ?? 0,
  phases: analysis.timeline?.length ?? 0,
});
