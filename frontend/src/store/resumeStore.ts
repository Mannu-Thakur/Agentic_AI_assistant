import { create } from 'zustand';
import {
  ResumeData, JDAnalysis, ATSScoreBreakdown,
  ResumeVersion, TemplateType, DiffResponse
} from '../types/resume';
import { resumeApi } from '../services/resumeApi';

export const createEmptyResume = (): ResumeData => ({
  personal: {
    name: '',
    email: '',
    phone: '',
    location: '',
    linkedin: '',
    github: '',
    website: '',
    portfolio: '',
  },
  headline: '',
  summary: '',
  skills: [
    { category: 'Technical Skills', skills: [] },
  ],
  experience: [],
  projects: [],
  education: [],
  certifications: [],
  achievements: [],
  languages: [],
});

let _atsTimer: ReturnType<typeof setTimeout> | null = null;
let _atsRequestSeq = 0;
let _versionSeq = 0;

interface ResumeStatusBanner {
  type: 'info' | 'success' | 'error';
  text: string;
}

interface ResumeState {
  // Step & Tab management
  step: 1 | 2 | 3;
  activeTab: 'editor' | 'preview' | 'diff' | 'ats' | 'suggestions' | 'versions' | 'templates' | 'export' | 'latex';

  // Data
  currentResume: ResumeData;
  originalResume: ResumeData | null;
  jdText: string;
  jdAnalysis: JDAnalysis | null;
  atsScore: ATSScoreBreakdown | null;
  diffResult: DiffResponse | null;
  versions: ResumeVersion[];
  selectedTemplate: TemplateType;
  lastTailorMeta: { changesSummary: string[]; modelUsed: string } | null;
  statusBanner: ResumeStatusBanner | null;

  // Loading states
  isAnalyzingResume: boolean;
  isAnalyzingJD: boolean;
  isTailoring: boolean;
  isComputingATS: boolean;
  isApplyingSuggestion: boolean;
  parseConfidence: number;
  lowConfidenceFields: string[];
  sectionConfidences: Record<string, number>;
  parsingMethod: string;
  resumeLayout: string;
  showReviewModal: boolean;

  // Actions
  setStep: (step: 1 | 2 | 3) => void;
  setActiveTab: (tab: ResumeState['activeTab']) => void;
  setTemplate: (template: TemplateType) => void;
  setJdText: (text: string) => void;
  setStatusBanner: (banner: ResumeStatusBanner | null) => void;
  setShowReviewModal: (show: boolean) => void;
  updateResume: (updater: (prev: ResumeData) => ResumeData) => void;
  setResumeData: (data: ResumeData) => void;

  // Async actions
  uploadAndParseResume: (file: File) => Promise<void>;
  analyzeJD: (jdText: string) => Promise<void>;
  tailorResume: (section?: string, style?: string) => Promise<{ changesSummary: string[]; modelUsed: string } | undefined>;
  recomputeATS: () => Promise<void>;
  computeDiff: () => Promise<void>;
  applySuggestion: (type: string) => Promise<string[]>;
  pushVersion: (label: string, description: string) => void;
  restoreVersion: (versionId: string) => void;
  resetAll: () => void;
}

const cloneResume = (r: ResumeData): ResumeData => JSON.parse(JSON.stringify(r));

export const useResumeStore = create<ResumeState>((set, get) => {
  const scheduleRecomputeATS = () => {
    if (_atsTimer) clearTimeout(_atsTimer);
    _atsTimer = setTimeout(() => {
      _atsTimer = null;
      void get().recomputeATS();
    }, 250);
  };

  return {
    step: 1,
    activeTab: 'editor',
    currentResume: createEmptyResume(),
    originalResume: null,
    jdText: '',
    jdAnalysis: null,
    atsScore: null,
    diffResult: null,
    versions: [],
    selectedTemplate: 'modern',
    lastTailorMeta: null,
    statusBanner: null,

    isAnalyzingResume: false,
    isAnalyzingJD: false,
    isTailoring: false,
    isComputingATS: false,
    isApplyingSuggestion: false,
    parseConfidence: 1.0,
    lowConfidenceFields: [],
    sectionConfidences: {},
    parsingMethod: '',
    resumeLayout: '',
    showReviewModal: false,

    setStep: (step) => set({ step }),
    setActiveTab: (tab) => set({ activeTab: tab }),
    setTemplate: (template) => set({ selectedTemplate: template }),
    setJdText: (jdText) => set({ jdText }),
    setStatusBanner: (statusBanner) => set({ statusBanner }),
    setShowReviewModal: (show) => set({ showReviewModal: show }),

    updateResume: (updater) => {
      const next = updater(get().currentResume);
      set({ currentResume: next });
      scheduleRecomputeATS();
    },

    setResumeData: (data) => {
      set({ currentResume: data });
      scheduleRecomputeATS();
    },

    uploadAndParseResume: async (file) => {
      set({ isAnalyzingResume: true, statusBanner: null });
      try {
        const res = await resumeApi.analyzeResume(file);
        set({
          currentResume: res.resume,
          originalResume: cloneResume(res.resume),
          diffResult: null,
          versions: [],
          atsScore: null,
          lastTailorMeta: null,
          parseConfidence: res.parse_confidence,
          lowConfidenceFields: res.low_confidence_fields,
          sectionConfidences: res.section_confidences || {},
          parsingMethod: res.parsing_method || '',
          resumeLayout: res.resume_layout || '',
          showReviewModal: true,
        });

        await get().recomputeATS();
        get().pushVersion('Original Resume', `Parsed from ${file.name}`);
      } catch (err: any) {
        const message = err?.message || 'Failed to parse resume. Please try again.';
        console.error('[Store] uploadAndParseResume failed:', err);
        throw new Error(message);
      } finally {
        set({ isAnalyzingResume: false });
      }
    },

    analyzeJD: async (jdText) => {
      set({ isAnalyzingJD: true, jdText, statusBanner: null });
      try {
        const res = await resumeApi.analyzeJD(jdText);
        set({ jdAnalysis: res.jd_analysis, step: 3, activeTab: 'editor' });
        await get().recomputeATS();
        set({
          statusBanner: {
            type: 'success',
            text: `Job description analyzed (${res.keyword_count} keywords extracted). Ready to tailor!`,
          },
        });
      } catch (err: any) {
        const message = err?.message || 'Failed to analyze job description. Please try again.';
        console.error('[Store] analyzeJD failed:', err);
        throw new Error(message);
      } finally {
        set({ isAnalyzingJD: false });
      }
    },

    tailorResume: async (section = 'all', style = 'rewrite') => {
      const { currentResume, jdAnalysis, originalResume } = get();
      if (!jdAnalysis) return undefined;

      // Ensure Diff works even if the user started from scratch without uploading a file
      const baseline = originalResume || cloneResume(currentResume);
      if (!originalResume) {
        set({ originalResume: baseline });
      }

      set({ isTailoring: true, statusBanner: null });
      try {
        const res = await resumeApi.tailorResume({
          resume: currentResume,
          jd_analysis: jdAnalysis,
          section,
          style,
        });

        const updated = res.tailored_resume;
        const meta = { changesSummary: res.changes_summary, modelUsed: res.model_used };
        set({ currentResume: updated, lastTailorMeta: meta });
        await get().recomputeATS();
        get().pushVersion(`AI Tailored (${section} · ${style})`, res.changes_summary.join(', '));
        await get().computeDiff();

        const isFallback = res.model_used === 'rule-based-fallback';
        set({
          activeTab: 'preview',
          statusBanner: {
            type: isFallback ? 'info' : 'success',
            text: isFallback
              ? `Tailored using deterministic keyword alignment (no active LLM key). ${res.changes_summary.join(' ')}`
              : `${res.changes_summary.join(' ')} (Model: ${res.model_used})`,
          },
        });
        return meta;
      } catch (err: any) {
        const message = err?.message || 'Failed to tailor resume. Please try again.';
        console.error('[Store] tailorResume failed:', err);
        set({ statusBanner: { type: 'error', text: message } });
        throw new Error(message);
      } finally {
        set({ isTailoring: false });
      }
    },

    recomputeATS: async () => {
      if (_atsTimer) {
        clearTimeout(_atsTimer);
        _atsTimer = null;
      }
      const seq = ++_atsRequestSeq;
      const { currentResume, jdAnalysis } = get();
      set({ isComputingATS: true });
      try {
        const res = await resumeApi.computeATS({
          resume: currentResume,
          jd_analysis: jdAnalysis || undefined,
        });
        if (seq === _atsRequestSeq) {
          set({ atsScore: res.score });
        }
      } catch {
        // Non-blocking
      } finally {
        if (seq === _atsRequestSeq) {
          set({ isComputingATS: false });
        }
      }
    },

    computeDiff: async () => {
      const { originalResume, currentResume } = get();
      if (!originalResume) return;

      try {
        const res = await resumeApi.computeDiff({
          original: originalResume,
          tailored: currentResume,
        });
        set({ diffResult: res });
      } catch {
        // Non-blocking
      }
    },

    applySuggestion: async (type) => {
      const { currentResume, jdAnalysis, originalResume } = get();
      if (!originalResume) {
        set({ originalResume: cloneResume(currentResume) });
      }

      set({ isApplyingSuggestion: true });
      try {
        const res = await resumeApi.applySuggestion({
          resume: currentResume,
          suggestion_type: type,
          jd_analysis: jdAnalysis || undefined,
        });
        set({ currentResume: res.updated_resume });
        await get().recomputeATS();
        get().pushVersion(`Suggestion: ${type.replace(/_/g, ' ')}`, res.changes.join(', '));
        await get().computeDiff();
        return res.changes;
      } catch (err: any) {
        const message = err?.message || 'Failed to apply suggestion. Please try again.';
        console.error('[Store] applySuggestion failed:', err);
        throw new Error(message);
      } finally {
        set({ isApplyingSuggestion: false });
      }
    },

    pushVersion: (label, description) => {
      const { currentResume, atsScore, versions } = get();
      _versionSeq += 1;
      const newVer: ResumeVersion = {
        version_id: `v_${Date.now()}_${_versionSeq}`,
        label,
        resume: cloneResume(currentResume),
        ats_score: atsScore || undefined,
        created_at: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
        description,
      };
      set({ versions: [newVer, ...versions] });
    },

    restoreVersion: (versionId) => {
      const ver = get().versions.find((v) => v.version_id === versionId);
      if (ver) {
        set({
          currentResume: cloneResume(ver.resume),
          statusBanner: { type: 'info', text: `Restored version "${ver.label}".` },
        });
        void (async () => {
          await get().recomputeATS();
          await get().computeDiff();
        })();
      }
    },

    resetAll: () => {
      if (_atsTimer) {
        clearTimeout(_atsTimer);
        _atsTimer = null;
      }
      _atsRequestSeq += 1;
      set({
        step: 1,
        activeTab: 'editor',
        currentResume: createEmptyResume(),
        originalResume: null,
        jdText: '',
        jdAnalysis: null,
        atsScore: null,
        diffResult: null,
        versions: [],
        selectedTemplate: 'modern',
        lastTailorMeta: null,
        statusBanner: null,
        parseConfidence: 1.0,
        lowConfidenceFields: [],
        sectionConfidences: {},
        parsingMethod: '',
        resumeLayout: '',
        showReviewModal: false,
      });
    },
  };
});
