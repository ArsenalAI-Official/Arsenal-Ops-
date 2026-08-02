import {
  Target,
  Wrench,
  Zap,
  DollarSign,
  AlertTriangle,
  Calendar,
  Plus,
  Trash2,
} from 'lucide-react';
import { useState } from 'react';
import type { PrdAnalysisResponse } from '@/client';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { draftToUpdate, toDraft } from './prdDraft';
import type {
  CostItemDraft,
  PrdAnalysisDraft,
  RiskDraft,
  TimelinePhaseDraft,
  ToolCategoryDraft,
} from './prdDraft';
import StringListEditor from './StringListEditor';

interface PRDAnalysisFormProps {
  prdAnalysis: PrdAnalysisResponse;
  isSaving: boolean;
  onCancel: () => void;
  /** Rejects when the save fails, which keeps the form open with the draft
   *  intact — the error toast is raised by the page-level mutation. */
  onSave: (updates: ReturnType<typeof draftToUpdate>) => Promise<void>;
}

const INPUT_CLASS =
  'bg-[rgba(255,255,255,0.025)] border-[rgba(255,255,255,0.07)] text-[#F4F6FF] rounded-xl';
const SUB_LABEL_CLASS = 'text-xs font-medium text-[#737373] block mb-1.5';
const HEADING_CLASS = 'text-sm font-medium text-[#a3a3a3] mb-2 flex items-center gap-2';

const EMPTY_TOOL: ToolCategoryDraft = { category: '', tools: '' };
const EMPTY_COST: CostItemDraft = { item: '', cost: '' };
const EMPTY_RISK: RiskDraft = { risk: '', impact: '', mitigation: '' };
const EMPTY_PHASE: TimelinePhaseDraft = { phase: '', duration: '', tasks: '' };

/** Immutably patch one row of a draft list. */
const patchRow = <T,>(rows: T[], index: number, patch: Partial<T>): T[] =>
  rows.map((row, i) => (i === index ? { ...row, ...patch } : row));

const PRDAnalysisForm = ({ prdAnalysis, isSaving, onCancel, onSave }: PRDAnalysisFormProps) => {
  // Seeded once from the saved analysis — a later refetch must not stomp on
  // in-progress edits. Cancel/save both unmount the form, so remounting is
  // what re-seeds it.
  const [draft, setDraft] = useState<PrdAnalysisDraft>(() => toDraft(prdAnalysis));

  const patch = (updates: Partial<PrdAnalysisDraft>) => setDraft((d) => ({ ...d, ...updates }));

  const handleSave = async () => {
    try {
      await onSave(draftToUpdate(draft, prdAnalysis));
    } catch {
      // Save failed — the mutation already toasted. Keep the form open so the
      // user doesn't lose the draft.
    }
  };

  return (
    <div className="space-y-5">
      <div>
        <label htmlFor="prd-summary">
          <span className={SUB_LABEL_CLASS}>Summary</span>
          <Textarea
            id="prd-summary"
            value={draft.summary}
            onChange={(e) => patch({ summary: e.target.value })}
            placeholder="One-paragraph summary of the project"
            className={`${INPUT_CLASS} min-h-[100px]`}
          />
        </label>
      </div>

      <StringListEditor
        label="Key Features"
        icon={<Target className="w-4 h-4 text-[#E0B954]" />}
        values={draft.keyFeatures}
        onChange={(keyFeatures) => patch({ keyFeatures })}
        placeholder="e.g., Role-based access control"
        addLabel="Add feature"
      />

      <StringListEditor
        label="Technical Requirements"
        icon={<Wrench className="w-4 h-4 text-[#E0B954]" />}
        values={draft.technicalRequirements}
        onChange={(technicalRequirements) => patch({ technicalRequirements })}
        placeholder="e.g., Postgres 15 with row-level security"
        addLabel="Add requirement"
      />

      {/* Recommended tools — one row per category, tools comma-separated */}
      <div>
        <h4 className={HEADING_CLASS}>
          <Zap className="w-4 h-4 text-[#F59E0B]" />
          Recommended Tools
        </h4>
        <div className="space-y-2">
          {draft.recommendedTools.map((row, idx) => (
            <div key={idx} className="flex items-start gap-2">
              <Input
                value={row.category}
                onChange={(e) =>
                  patch({
                    recommendedTools: patchRow(draft.recommendedTools, idx, {
                      category: e.target.value,
                    }),
                  })
                }
                placeholder="Category"
                className={`${INPUT_CLASS} max-w-[180px]`}
              />
              <Input
                value={row.tools}
                onChange={(e) =>
                  patch({
                    recommendedTools: patchRow(draft.recommendedTools, idx, {
                      tools: e.target.value,
                    }),
                  })
                }
                placeholder="Comma-separated tools"
                className={INPUT_CLASS}
              />
              <Button
                variant="ghost"
                size="sm"
                aria-label={`Remove tool category ${idx + 1}`}
                onClick={() =>
                  patch({ recommendedTools: draft.recommendedTools.filter((_, i) => i !== idx) })
                }
                className="text-[#737373] hover:text-[#F87171] shrink-0"
              >
                <Trash2 className="w-4 h-4" />
              </Button>
            </div>
          ))}
        </div>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => patch({ recommendedTools: [...draft.recommendedTools, EMPTY_TOOL] })}
          className="text-[#E0B954] mt-2"
        >
          <Plus className="w-4 h-4 mr-1" />
          Add category
        </Button>
      </div>

      {/* Infrastructure cost */}
      <div>
        <h4 className={HEADING_CLASS}>
          <DollarSign className="w-4 h-4 text-[#E0B954]" />
          Infrastructure Cost Analysis
        </h4>
        <div className="grid grid-cols-2 gap-3 mb-2">
          <div>
            <label htmlFor="prd-infra-monthly">
              <span className={SUB_LABEL_CLASS}>Monthly</span>
              <Input
                id="prd-infra-monthly"
                value={draft.infraMonthly}
                onChange={(e) => patch({ infraMonthly: e.target.value })}
                placeholder="e.g., $450/month"
                className={INPUT_CLASS}
              />
            </label>
          </div>
          <div>
            <label htmlFor="prd-infra-annual">
              <span className={SUB_LABEL_CLASS}>Annual</span>
              <Input
                id="prd-infra-annual"
                value={draft.infraAnnual}
                onChange={(e) => patch({ infraAnnual: e.target.value })}
                placeholder="e.g., $5,400/year"
                className={INPUT_CLASS}
              />
            </label>
          </div>
        </div>
        <div className="space-y-2">
          {draft.infraBreakdown.map((row, idx) => (
            <div key={idx} className="flex items-start gap-2">
              <Input
                value={row.item}
                onChange={(e) =>
                  patch({
                    infraBreakdown: patchRow(draft.infraBreakdown, idx, { item: e.target.value }),
                  })
                }
                placeholder="Line item"
                className={INPUT_CLASS}
              />
              <Input
                value={row.cost}
                onChange={(e) =>
                  patch({
                    infraBreakdown: patchRow(draft.infraBreakdown, idx, { cost: e.target.value }),
                  })
                }
                placeholder="Cost"
                className={`${INPUT_CLASS} max-w-[160px]`}
              />
              <Button
                variant="ghost"
                size="sm"
                aria-label={`Remove cost line ${idx + 1}`}
                onClick={() =>
                  patch({ infraBreakdown: draft.infraBreakdown.filter((_, i) => i !== idx) })
                }
                className="text-[#737373] hover:text-[#F87171] shrink-0"
              >
                <Trash2 className="w-4 h-4" />
              </Button>
            </div>
          ))}
        </div>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => patch({ infraBreakdown: [...draft.infraBreakdown, EMPTY_COST] })}
          className="text-[#E0B954] mt-2"
        >
          <Plus className="w-4 h-4 mr-1" />
          Add cost line
        </Button>
      </div>

      {/* Risks */}
      <div>
        <h4 className={HEADING_CLASS}>
          <AlertTriangle className="w-4 h-4 text-[#F59E0B]" />
          Initial Risk Assessment
        </h4>
        <div className="space-y-3">
          {draft.risks.map((row, idx) => (
            <div
              key={idx}
              className="bg-[rgba(255,255,255,0.02)] border border-[rgba(255,255,255,0.05)] rounded-xl p-3 space-y-2"
            >
              <div className="flex items-start gap-2">
                <Input
                  value={row.risk}
                  onChange={(e) =>
                    patch({ risks: patchRow(draft.risks, idx, { risk: e.target.value }) })
                  }
                  placeholder="Risk"
                  className={INPUT_CLASS}
                />
                <Input
                  value={row.impact}
                  onChange={(e) =>
                    patch({ risks: patchRow(draft.risks, idx, { impact: e.target.value }) })
                  }
                  placeholder="Impact (e.g., High)"
                  className={`${INPUT_CLASS} max-w-[180px]`}
                />
                <Button
                  variant="ghost"
                  size="sm"
                  aria-label={`Remove risk ${idx + 1}`}
                  onClick={() => patch({ risks: draft.risks.filter((_, i) => i !== idx) })}
                  className="text-[#737373] hover:text-[#F87171] shrink-0"
                >
                  <Trash2 className="w-4 h-4" />
                </Button>
              </div>
              <Input
                value={row.mitigation}
                onChange={(e) =>
                  patch({ risks: patchRow(draft.risks, idx, { mitigation: e.target.value }) })
                }
                placeholder="Mitigation"
                className={INPUT_CLASS}
              />
            </div>
          ))}
        </div>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => patch({ risks: [...draft.risks, EMPTY_RISK] })}
          className="text-[#E0B954] mt-2"
        >
          <Plus className="w-4 h-4 mr-1" />
          Add risk
        </Button>
      </div>

      {/* Timeline */}
      <div>
        <h4 className={HEADING_CLASS}>
          <Calendar className="w-4 h-4 text-[#E0B954]" />
          Project Timeline
        </h4>
        <div className="space-y-3">
          {draft.timeline.map((row, idx) => (
            <div
              key={idx}
              className="bg-[rgba(255,255,255,0.02)] border border-[rgba(255,255,255,0.05)] rounded-xl p-3 space-y-2"
            >
              <div className="flex items-start gap-2">
                <Input
                  value={row.phase}
                  onChange={(e) =>
                    patch({ timeline: patchRow(draft.timeline, idx, { phase: e.target.value }) })
                  }
                  placeholder="Phase name"
                  className={INPUT_CLASS}
                />
                <Input
                  value={row.duration}
                  onChange={(e) =>
                    patch({ timeline: patchRow(draft.timeline, idx, { duration: e.target.value }) })
                  }
                  placeholder="Duration (e.g., 3 weeks)"
                  className={`${INPUT_CLASS} max-w-[200px]`}
                />
                <Button
                  variant="ghost"
                  size="sm"
                  aria-label={`Remove phase ${idx + 1}`}
                  onClick={() => patch({ timeline: draft.timeline.filter((_, i) => i !== idx) })}
                  className="text-[#737373] hover:text-[#F87171] shrink-0"
                >
                  <Trash2 className="w-4 h-4" />
                </Button>
              </div>
              <Input
                value={row.tasks}
                onChange={(e) =>
                  patch({ timeline: patchRow(draft.timeline, idx, { tasks: e.target.value }) })
                }
                placeholder="Comma-separated tasks"
                className={INPUT_CLASS}
              />
            </div>
          ))}
        </div>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => patch({ timeline: [...draft.timeline, EMPTY_PHASE] })}
          className="text-[#E0B954] mt-2"
        >
          <Plus className="w-4 h-4 mr-1" />
          Add phase
        </Button>
      </div>

      <div className="flex justify-end gap-2 pt-2 border-t border-[rgba(255,255,255,0.05)]">
        <Button
          variant="ghost"
          size="sm"
          onClick={onCancel}
          disabled={isSaving}
          className="text-[#737373] hover:text-white"
        >
          Cancel
        </Button>
        <Button
          size="sm"
          onClick={handleSave}
          disabled={isSaving}
          className="bg-[#E0B954] hover:bg-[#C79E3B] text-black"
        >
          {isSaving ? 'Saving…' : 'Save changes'}
        </Button>
      </div>
    </div>
  );
};

export default PRDAnalysisForm;
