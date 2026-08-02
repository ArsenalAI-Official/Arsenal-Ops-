import { useQuery } from '@tanstack/react-query';
import {
  FileText,
  Download,
  RefreshCw,
  Loader2,
  ChevronDown,
  ChevronRight,
  Pencil,
  Trash2,
} from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import type { PrdAnalysisResponse, PrdAnalysisUpdate } from '@/client';
import { Button } from '@/components/ui/button';
import { API_BASE_URL } from '@/config/api';
import { useAuth } from '@/contexts/AuthContext';
import { apiFetch, ApiError } from '@/lib/api';
import GenerateRoadmapModal from '../modals/GenerateRoadmapModal';
import PRDAnalysisForm from './prd/PRDAnalysisForm';
import PRDAnalysisView from './prd/PRDAnalysisView';
import { countAnalysisSections } from './prd/prdDraft';

interface RoadmapTemplateMeta {
  id: number;
  project_id: number;
  start_date: string;
  end_date: string;
  sprint_weeks: number;
  milestone_count: number;
  epic_count: number;
  task_count: number;
  created_at: string;
  updated_at: string;
}

interface PRDAnalysisSectionProps {
  prdAnalysis: PrdAnalysisResponse;
  projectId: number;
  projectName: string;
  /** Same Overview-write gate as the other sections — drives the inline Edit
   *  affordance. Backend enforces `require_project_admin` on
   *  `PUT /api/prd/projects/{id}/analysis`. */
  isCurrentUserAdmin: boolean;
  onSaveAnalysis: (updates: PrdAnalysisUpdate) => Promise<void>;
  isSavingAnalysis: boolean;
  /** Deletes the saved analysis, removing this whole section. Owns its own
   *  confirmation prompt (page-level, via the themed confirm dialog). */
  onDeleteAnalysis: () => void;
}

async function downloadSavedRoadmap(projectId: number): Promise<void> {
  const token = localStorage.getItem('token');
  const res = await fetch(
    `${API_BASE_URL}/api/prd/projects/${projectId}/roadmap-template/download`,
    {
      method: 'GET',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    },
  );
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const json = await res.json();
      detail = json.detail ?? detail;
    } catch {
      // Non-JSON error body — fall back to statusText.
    }
    throw new ApiError(res.status, detail);
  }
  const disposition = res.headers.get('Content-Disposition') ?? '';
  const match = /filename="?([^"]+)"?/.exec(disposition);
  const filename = match?.[1] ?? 'roadmap_template.xlsx';
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

const PRDAnalysisSection = ({
  prdAnalysis,
  projectId,
  projectName,
  isCurrentUserAdmin,
  onSaveAnalysis,
  isSavingAnalysis,
  onDeleteAnalysis,
}: PRDAnalysisSectionProps) => {
  const [roadmapModalOpen, setRoadmapModalOpen] = useState(false);
  const [downloading, setDownloading] = useState(false);
  // Collapsed by default: the full analysis is long enough to bury the Team and
  // Links sections below it on the Overview tab.
  const [isExpanded, setIsExpanded] = useState(false);
  const [isEditing, setIsEditing] = useState(false);
  // Roadmap (re)generation is gated on `project.ai.write`. Reading the saved
  // analysis stays available to anyone with overview/PRD read access.
  const { can } = useAuth();
  const canWriteAI = can('project.ai.write');

  // Mirrors the ProjectInfoSection defense: if admin is revoked mid-edit the
  // form disappears even though `isEditing` is still true.
  const effectiveIsEditing = isEditing && isCurrentUserAdmin;

  const templateQuery = useQuery<RoadmapTemplateMeta | null>({
    queryKey: ['roadmapTemplate', projectId],
    queryFn: async () => {
      try {
        return await apiFetch<RoadmapTemplateMeta>(
          `/api/prd/projects/${projectId}/roadmap-template`,
        );
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) return null;
        throw err;
      }
    },
  });

  const template = templateQuery.data;
  const templateLoading = templateQuery.isLoading;

  const handleDownload = async () => {
    setDownloading(true);
    try {
      await downloadSavedRoadmap(projectId);
    } catch (err) {
      const detail = err instanceof ApiError ? err.message : 'Failed to download roadmap template';
      toast.error(detail);
    } finally {
      setDownloading(false);
    }
  };

  const counts = countAnalysisSections(prdAnalysis);
  const collapsedSummary = [
    `${counts.features} feature${counts.features === 1 ? '' : 's'}`,
    `${counts.requirements} requirement${counts.requirements === 1 ? '' : 's'}`,
    `${counts.risks} risk${counts.risks === 1 ? '' : 's'}`,
    `${counts.phases} phase${counts.phases === 1 ? '' : 's'}`,
  ].join(' · ');

  const startEditing = () => {
    setIsExpanded(true);
    setIsEditing(true);
  };

  return (
    <div className="bg-[rgba(255,255,255,0.02)] border border-[rgba(255,255,255,0.05)] rounded-2xl p-5">
      <div className="flex items-center justify-between gap-3">
        <button
          type="button"
          onClick={() => setIsExpanded((open) => !open)}
          aria-expanded={isExpanded}
          className="flex items-center gap-3 flex-1 min-w-0 text-left"
        >
          <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-[#E0B954] to-[#B8872A] flex items-center justify-center shrink-0">
            <FileText className="w-5 h-5 text-white" />
          </div>
          <div className="min-w-0">
            <h3 className="font-semibold text-white">Project Overview</h3>
            <p className="text-xs text-[#737373] truncate">
              {isExpanded ? 'Generated from PRD' : collapsedSummary}
            </p>
          </div>
          {isExpanded ? (
            <ChevronDown className="w-4 h-4 text-[#737373] shrink-0" />
          ) : (
            <ChevronRight className="w-4 h-4 text-[#737373] shrink-0" />
          )}
        </button>
        {isCurrentUserAdmin && !effectiveIsEditing && (
          <div className="flex items-center gap-1 shrink-0">
            <Button
              variant="ghost"
              size="sm"
              onClick={startEditing}
              className="text-[#737373] hover:text-white"
            >
              <Pencil className="w-4 h-4 mr-2" />
              Edit
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={onDeleteAnalysis}
              className="text-[#737373] hover:text-[#F87171]"
            >
              <Trash2 className="w-4 h-4 mr-2" />
              Delete
            </Button>
          </div>
        )}
      </div>

      {isExpanded && (
        <div className="mt-4">
          {effectiveIsEditing ? (
            <PRDAnalysisForm
              prdAnalysis={prdAnalysis}
              isSaving={isSavingAnalysis}
              onCancel={() => setIsEditing(false)}
              onSave={async (updates) => {
                await onSaveAnalysis(updates);
                setIsEditing(false);
              }}
            />
          ) : (
            <PRDAnalysisView prdAnalysis={prdAnalysis} />
          )}
        </div>
      )}

      {/* Roadmap template — saved card OR generate button. Stays visible while
          the analysis is collapsed (it's a one-line entry point, and hiding it
          would bury the only Download path). Suppressed entirely when there's
          no template AND the user lacks AI write, otherwise the wrapper would
          render as an orphan top border. */}
      {(templateLoading || template || canWriteAI) && (
        <div className="mt-5 pt-4 border-t border-[rgba(255,255,255,0.05)]">
          {templateLoading ? (
            <div className="flex items-center gap-2 text-xs text-[#737373]">
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
              Loading roadmap template…
            </div>
          ) : template ? (
            <div className="flex items-start justify-between gap-4">
              <div>
                <p className="text-sm font-medium text-white">Roadmap template</p>
                <p className="text-xs text-[#737373]">
                  {template.start_date} → {template.end_date} · {template.milestone_count} milestone
                  {template.milestone_count === 1 ? '' : 's'}, {template.epic_count} epic
                  {template.epic_count === 1 ? '' : 's'}, {template.task_count} task
                  {template.task_count === 1 ? '' : 's'}
                </p>
                <p className="text-[11px] text-[#525252] mt-0.5">
                  Last generated{' '}
                  {new Date(template.updated_at).toLocaleString(undefined, {
                    dateStyle: 'medium',
                    timeStyle: 'short',
                  })}
                </p>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                {canWriteAI && (
                  <Button
                    onClick={() => setRoadmapModalOpen(true)}
                    className="bg-[#E0B954] hover:bg-[#C79E3B] text-black"
                  >
                    <RefreshCw className="w-4 h-4 mr-1" />
                    Regenerate
                  </Button>
                )}
                <Button
                  onClick={handleDownload}
                  disabled={downloading}
                  className="bg-[#E0B954] hover:bg-[#C79E3B] text-black"
                >
                  {downloading ? (
                    <>
                      <Loader2 className="w-4 h-4 mr-1 animate-spin" />
                      Downloading…
                    </>
                  ) : (
                    <>
                      <Download className="w-4 h-4 mr-1" />
                      Download
                    </>
                  )}
                </Button>
              </div>
            </div>
          ) : (
            canWriteAI && (
              <div className="flex items-center justify-between gap-4">
                <div>
                  <p className="text-sm font-medium text-white">Roadmap template</p>
                  <p className="text-xs text-[#737373]">
                    Download an editable Excel roadmap based on this PRD, then re-upload via the
                    roadmap importer.
                  </p>
                </div>
                <Button
                  onClick={() => setRoadmapModalOpen(true)}
                  className="bg-[#E0B954] hover:bg-[#C79E3B] text-black shrink-0"
                >
                  <Download className="w-4 h-4 mr-1" />
                  Generate roadmap
                </Button>
              </div>
            )
          )}
        </div>
      )}

      <GenerateRoadmapModal
        open={roadmapModalOpen}
        onOpenChange={setRoadmapModalOpen}
        projectId={projectId}
        projectName={projectName}
        existingTemplate={
          template
            ? {
                start_date: template.start_date,
                end_date: template.end_date,
                sprint_weeks: template.sprint_weeks,
              }
            : null
        }
      />
    </div>
  );
};

export default PRDAnalysisSection;
