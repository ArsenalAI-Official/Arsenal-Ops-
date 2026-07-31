// Pure conversions between the saved PRD analysis (AI-produced, nullable
// everywhere) and the editor's flat draft. No render — these are the rules the
// Project Overview editor relies on, so they're pinned directly.
import { describe, expect, it } from 'vitest';
import type { PrdAnalysisResponse } from '@/client';
import { countAnalysisSections, draftToUpdate, splitList, toDraft } from './prdDraft';

const analysis: PrdAnalysisResponse = {
  id: 7,
  project_id: 1,
  summary: 'Ship the thing.',
  key_features: ['Auth', 'Reporting'],
  technical_requirements: ['Postgres 15'],
  recommended_tools: { backend: ['FastAPI', 'SQLAlchemy'], frontend: ['React'] },
  cost_analysis: {
    infrastructure: {
      monthly: '$450/month',
      annual: '$5,400/year',
      breakdown: [{ item: 'Render', cost: '$200' }],
    },
    development: { total: '$80,000', breakdown: [] },
    total_estimated: '$85,400',
  },
  risks: [{ risk: 'Scope creep', impact: 'High', mitigation: 'Fixed sprint scope' }],
  timeline: [{ phase: 'Discovery', duration: '2 weeks', tasks: ['Interviews', 'Audit'] }],
};

describe('splitList', () => {
  it('trims entries and drops empty ones', () => {
    expect(splitList(' a , b ,, c ')).toEqual(['a', 'b', 'c']);
  });

  it('returns an empty array for a blank input', () => {
    expect(splitList('   ')).toEqual([]);
  });
});

describe('toDraft', () => {
  it('flattens the nested analysis into always-defined form fields', () => {
    const draft = toDraft(analysis);

    expect(draft.summary).toBe('Ship the thing.');
    expect(draft.keyFeatures).toEqual(['Auth', 'Reporting']);
    expect(draft.recommendedTools).toEqual([
      { category: 'backend', tools: 'FastAPI, SQLAlchemy' },
      { category: 'frontend', tools: 'React' },
    ]);
    expect(draft.infraMonthly).toBe('$450/month');
    expect(draft.infraBreakdown).toEqual([{ item: 'Render', cost: '$200' }]);
    expect(draft.timeline).toEqual([
      { phase: 'Discovery', duration: '2 weeks', tasks: 'Interviews, Audit' },
    ]);
  });

  it('substitutes empty strings for every null the API can return', () => {
    const draft = toDraft({
      id: 1,
      project_id: 1,
      summary: null,
      key_features: [],
      technical_requirements: [],
      recommended_tools: {},
      cost_analysis: null,
      risks: [{ risk: null, impact: null, mitigation: null }],
      timeline: [{ phase: null, duration: null, tasks: null }],
    });

    expect(draft.summary).toBe('');
    expect(draft.infraMonthly).toBe('');
    expect(draft.infraAnnual).toBe('');
    expect(draft.infraBreakdown).toEqual([]);
    expect(draft.risks).toEqual([{ risk: '', impact: '', mitigation: '' }]);
    expect(draft.timeline).toEqual([{ phase: '', duration: '', tasks: '' }]);
  });

  it('copies list fields rather than aliasing the response arrays', () => {
    const draft = toDraft(analysis);
    draft.keyFeatures.push('Injected');

    expect(analysis.key_features).toEqual(['Auth', 'Reporting']);
  });
});

describe('draftToUpdate', () => {
  it('round-trips an untouched draft back to the same values', () => {
    const update = draftToUpdate(toDraft(analysis), analysis);

    expect(update.summary).toBe('Ship the thing.');
    expect(update.key_features).toEqual(['Auth', 'Reporting']);
    expect(update.recommended_tools).toEqual({
      backend: ['FastAPI', 'SQLAlchemy'],
      frontend: ['React'],
    });
    expect(update.risks).toEqual([
      { risk: 'Scope creep', impact: 'High', mitigation: 'Fixed sprint scope' },
    ]);
    expect(update.timeline).toEqual([
      { phase: 'Discovery', duration: '2 weeks', tasks: ['Interviews', 'Audit'] },
    ]);
  });

  it('preserves the cost_analysis branches the editor does not expose', () => {
    const draft = toDraft(analysis);
    const update = draftToUpdate({ ...draft, infraMonthly: '$500/month' }, analysis);

    expect(update.cost_analysis?.infrastructure?.monthly).toBe('$500/month');
    // development + total_estimated aren't editable, but the backend replaces
    // the whole JSON column — they must be carried over, not dropped.
    expect(update.cost_analysis?.development).toEqual({ total: '$80,000', breakdown: [] });
    expect(update.cost_analysis?.total_estimated).toBe('$85,400');
  });

  it('drops blank rows the user emptied out instead of saving them', () => {
    const draft = toDraft(analysis);
    const update = draftToUpdate(
      {
        ...draft,
        keyFeatures: ['Auth', '   '],
        technicalRequirements: [''],
        recommendedTools: [...draft.recommendedTools, { category: '  ', tools: 'ignored' }],
        infraBreakdown: [...draft.infraBreakdown, { item: '', cost: '' }],
        risks: [...draft.risks, { risk: '', impact: 'High', mitigation: 'x' }],
        timeline: [...draft.timeline, { phase: '', duration: '1 week', tasks: 'a' }],
      },
      analysis,
    );

    expect(update.key_features).toEqual(['Auth']);
    expect(update.technical_requirements).toEqual([]);
    expect(Object.keys(update.recommended_tools ?? {})).toEqual(['backend', 'frontend']);
    expect(update.cost_analysis?.infrastructure?.breakdown).toHaveLength(1);
    expect(update.risks).toHaveLength(1);
    expect(update.timeline).toHaveLength(1);
  });

  it('trims whitespace on every saved value', () => {
    const update = draftToUpdate(
      {
        summary: '  padded summary  ',
        keyFeatures: ['  Auth  '],
        technicalRequirements: ['  Postgres  '],
        recommendedTools: [{ category: '  backend  ', tools: ' FastAPI , SQLAlchemy ' }],
        infraMonthly: ' $450 ',
        infraAnnual: ' $5,400 ',
        infraBreakdown: [{ item: ' Render ', cost: ' $200 ' }],
        risks: [{ risk: ' Creep ', impact: ' High ', mitigation: ' Scope ' }],
        timeline: [{ phase: ' Discovery ', duration: ' 2 weeks ', tasks: ' Interviews , Audit ' }],
      },
      analysis,
    );

    expect(update.summary).toBe('padded summary');
    expect(update.key_features).toEqual(['Auth']);
    expect(update.recommended_tools).toEqual({ backend: ['FastAPI', 'SQLAlchemy'] });
    expect(update.cost_analysis?.infrastructure?.monthly).toBe('$450');
    expect(update.cost_analysis?.infrastructure?.breakdown).toEqual([
      { item: 'Render', cost: '$200' },
    ]);
    expect(update.risks).toEqual([{ risk: 'Creep', impact: 'High', mitigation: 'Scope' }]);
    expect(update.timeline).toEqual([
      { phase: 'Discovery', duration: '2 weeks', tasks: ['Interviews', 'Audit'] },
    ]);
  });
});

describe('countAnalysisSections', () => {
  it('counts each populated sub-section for the collapsed header line', () => {
    expect(countAnalysisSections(analysis)).toEqual({
      features: 2,
      requirements: 1,
      risks: 1,
      phases: 1,
    });
  });
});
