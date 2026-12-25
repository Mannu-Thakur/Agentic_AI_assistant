import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Sparkles, ArrowLeft, FileText,
  ShieldCheck, GitCompare, Layout, Lightbulb, History,
  Download, RefreshCw, Wand2, Code, AlertCircle, CheckCircle2
} from 'lucide-react';
import { useResumeStore } from '../store/resumeStore';
import { UploadStep } from '../components/resume/UploadStep';
import { JDStep } from '../components/resume/JDStep';
import { ResumeEditor } from '../components/resume/ResumeEditor';
import { ATSDashboard } from '../components/resume/ATSDashboard';
import { DiffViewer } from '../components/resume/DiffViewer';
import { LivePreview } from '../components/resume/LivePreview';
import { TemplateSelector } from '../components/resume/TemplateSelector';
import { VersionHistory } from '../components/resume/VersionHistory';
import { SuggestionsPanel } from '../components/resume/SuggestionsPanel';
import { ReviewStep } from '../components/resume/ReviewStep';
import { ExportPanel } from '../components/resume/ExportPanel';
import { LatexStudio } from '../components/resume/LatexStudio';

export default function ResumePage() {
  const navigate = useNavigate();
  const {
    step, setStep, activeTab, setActiveTab,
    atsScore, jdAnalysis, isTailoring, tailorResume, resetAll,
    showReviewModal, statusBanner, setStatusBanner,
  } = useResumeStore();
  const [tailorSection, setTailorSection] = useState('all');
  const [tailorStyle, setTailorStyle] = useState('rewrite');

  const handleTailorClick = async () => {
    try {
      await tailorResume(tailorSection, tailorStyle);
    } catch {
      // Error is already surfaced via statusBanner in resumeStore
    }
  };

  const atsBadgeClass = atsScore
    ? atsScore.overall >= 80
      ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-400'
      : atsScore.overall >= 60
      ? 'border-amber-500/30 bg-amber-500/10 text-amber-400'
      : 'border-rose-500/30 bg-rose-500/10 text-rose-400'
    : '';

  return (
    <div className="relative h-screen w-screen flex flex-col overflow-hidden bg-[#090a0f] text-foreground bg-dot-grid">
      {/* Ambient background light orbs */}
      <div className="glow-orb-violet top-[-10%] left-[-10%] w-[500px] h-[500px] opacity-30" />
      <div className="glow-orb-indigo bottom-[-15%] right-[-10%] w-[600px] h-[600px] opacity-25" />

      {/* ── Top Header Bar ── */}
      <header className="border-b border-white/10 backdrop-blur-xl bg-[#090a0f]/80 px-6 py-2.5 flex items-center justify-between sticky top-0 z-50 shrink-0">
        <div className="flex items-center space-x-3">
          <button
            onClick={() => navigate('/')}
            className="p-2 rounded-xl border border-white/10 bg-white/5 hover:bg-white/10 text-muted-foreground hover:text-foreground transition-all"
            title="Back to Workspace"
          >
            <ArrowLeft className="w-4 h-4" />
          </button>
          <div className="flex items-center space-x-2.5">
            <div className="w-7 h-7 rounded-lg bg-indigo-600 flex items-center justify-center text-white shadow-md shadow-indigo-600/30">
              <Sparkles className="w-3.5 h-3.5" />
            </div>
            <span className="font-bold text-sm tracking-tight text-zinc-100">
              AI Resume Builder
            </span>
            <span className="hidden md:inline-flex items-center space-x-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-amber-500/10 text-amber-400 border border-amber-500/20">
              <span className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-ping" />
              <span>BETA</span>
            </span>
          </div>
        </div>

        {/* Wizard Step Indicators */}
        <div className="hidden sm:flex items-center space-x-1 bg-zinc-900/80 p-1 rounded-xl border border-white/10 text-xs font-medium">
          <button
            onClick={() => setStep(1)}
            className={`flex items-center space-x-1.5 px-3 py-1 rounded-lg transition-all ${
              step === 1
                ? 'bg-indigo-600 text-white font-semibold shadow-sm'
                : 'text-zinc-400 hover:text-zinc-200 hover:bg-white/5'
            }`}
          >
            <span className="text-[11px] font-bold">1.</span>
            <span>Upload</span>
          </button>

          <span className="text-zinc-600 text-[10px]">/</span>

          <button
            onClick={() => setStep(2)}
            className={`flex items-center space-x-1.5 px-3 py-1 rounded-lg transition-all ${
              step === 2
                ? 'bg-indigo-600 text-white font-semibold shadow-sm'
                : 'text-zinc-400 hover:text-zinc-200 hover:bg-white/5'
            }`}
          >
            <span className="text-[11px] font-bold">2.</span>
            <span>Target Job</span>
          </button>

          <span className="text-zinc-600 text-[10px]">/</span>

          <button
            onClick={() => setStep(3)}
            className={`flex items-center space-x-1.5 px-3 py-1 rounded-lg transition-all ${
              step === 3
                ? 'bg-indigo-600 text-white font-semibold shadow-sm'
                : 'text-zinc-400 hover:text-zinc-200 hover:bg-white/5'
            }`}
          >
            <span className="text-[11px] font-bold">3.</span>
            <span>Review & Export</span>
          </button>
        </div>

        {/* Right Actions */}
        <div className="flex items-center space-x-2">
          {atsScore && step === 3 && (
            <div className={`flex items-center space-x-1.5 px-2.5 py-1 rounded-md border text-xs font-semibold ${atsBadgeClass}`}>
              <span>ATS: {atsScore.overall}%</span>
            </div>
          )}
          <button
            onClick={resetAll}
            className="p-2 rounded-xl border border-white/10 bg-white/5 hover:bg-white/10 text-xs font-medium text-zinc-400 hover:text-white transition-all"
            title="Reset All Data"
          >
            <RefreshCw className="w-4 h-4" />
          </button>
        </div>
      </header>

      {/* ── Main View Content (Scrollable Container) ── */}
      <div className="relative z-10 flex-1 min-h-0 overflow-y-auto custom-scrollbar flex flex-col">
        {step === 1 && <UploadStep />}
        {step === 2 && <JDStep />}
        {step === 3 && (
          <div className="flex-1 min-h-0 flex flex-col">
            {/* Step 3 Sub-Navigation Tabs & AI Tailor Actions */}
            <div className="border-b border-border bg-card/40 px-4 py-2 flex items-center justify-between gap-3 shrink-0 overflow-x-auto">
              <div className="flex items-center space-x-1 shrink-0">
                <button
                  onClick={() => setActiveTab('editor')}
                  className={`flex items-center space-x-1.5 px-3 py-1.5 rounded-xl text-xs font-medium whitespace-nowrap shrink-0 transition-all ${
                    activeTab === 'editor' ? 'bg-violet-600 text-white shadow' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  <FileText className="w-3.5 h-3.5" />
                  <span>Editor</span>
                </button>
                <button
                  onClick={() => setActiveTab('preview')}
                  className={`flex items-center space-x-1.5 px-3 py-1.5 rounded-xl text-xs font-medium whitespace-nowrap shrink-0 transition-all ${
                    activeTab === 'preview' ? 'bg-violet-600 text-white shadow' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  <Sparkles className="w-3.5 h-3.5" />
                  <span>Live Preview</span>
                </button>
                <button
                  onClick={() => setActiveTab('ats')}
                  className={`flex items-center space-x-1.5 px-3 py-1.5 rounded-xl text-xs font-medium whitespace-nowrap shrink-0 transition-all ${
                    activeTab === 'ats' ? 'bg-violet-600 text-white shadow' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  <ShieldCheck className="w-3.5 h-3.5" />
                  <span>ATS Score</span>
                </button>
                <button
                  onClick={() => setActiveTab('diff')}
                  className={`flex items-center space-x-1.5 px-3 py-1.5 rounded-xl text-xs font-medium whitespace-nowrap shrink-0 transition-all ${
                    activeTab === 'diff' ? 'bg-violet-600 text-white shadow' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  <GitCompare className="w-3.5 h-3.5" />
                  <span>Diff</span>
                </button>
                <button
                  onClick={() => setActiveTab('templates')}
                  className={`flex items-center space-x-1.5 px-3 py-1.5 rounded-xl text-xs font-medium whitespace-nowrap shrink-0 transition-all ${
                    activeTab === 'templates' ? 'bg-violet-600 text-white shadow' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  <Layout className="w-3.5 h-3.5" />
                  <span>Templates</span>
                </button>
                <button
                  onClick={() => setActiveTab('suggestions')}
                  className={`flex items-center space-x-1.5 px-3 py-1.5 rounded-xl text-xs font-medium whitespace-nowrap shrink-0 transition-all ${
                    activeTab === 'suggestions' ? 'bg-violet-600 text-white shadow' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  <Lightbulb className="w-3.5 h-3.5" />
                  <span>AI Tips</span>
                </button>
                <button
                  onClick={() => setActiveTab('versions')}
                  className={`flex items-center space-x-1.5 px-3 py-1.5 rounded-xl text-xs font-medium whitespace-nowrap shrink-0 transition-all ${
                    activeTab === 'versions' ? 'bg-violet-600 text-white shadow' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  <History className="w-3.5 h-3.5" />
                  <span>History</span>
                </button>
                <button
                  onClick={() => setActiveTab('export')}
                  className={`flex items-center space-x-1.5 px-3 py-1.5 rounded-xl text-xs font-medium whitespace-nowrap shrink-0 transition-all ${
                    activeTab === 'export' ? 'bg-violet-600 text-white shadow' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  <Download className="w-3.5 h-3.5" />
                  <span>Export</span>
                </button>
                <button
                  onClick={() => setActiveTab('latex')}
                  className={`flex items-center space-x-1.5 px-3 py-1.5 rounded-xl text-xs font-semibold whitespace-nowrap shrink-0 transition-all ${
                    activeTab === 'latex'
                      ? 'bg-gradient-to-r from-violet-600 to-indigo-600 text-white shadow-md shadow-violet-900/40 ring-1 ring-violet-400/40'
                      : 'text-violet-300 hover:text-white hover:bg-violet-500/10'
                  }`}
                >
                  <Code className="w-3.5 h-3.5 text-violet-400" />
                  <span>LaTeX Studio</span>
                </button>
              </div>

              {/* AI Tailor Controls & Action Button */}
              <div className="flex items-center space-x-1.5 shrink-0">
                {jdAnalysis && (
                  <>
                    <select
                      aria-label="Tailor section"
                      value={tailorSection}
                      onChange={(e) => setTailorSection(e.target.value)}
                      disabled={isTailoring}
                      className="px-2 py-1.5 rounded-lg border border-white/10 bg-zinc-900/90 text-xs text-zinc-200 focus:outline-none focus:border-violet-500"
                    >
                      <option value="all">All</option>
                      <option value="summary">Summary</option>
                      <option value="skills">Skills</option>
                      <option value="experience">Experience</option>
                      <option value="projects">Projects</option>
                    </select>
                    <select
                      aria-label="Tailor style"
                      value={tailorStyle}
                      onChange={(e) => setTailorStyle(e.target.value)}
                      disabled={isTailoring}
                      className="px-2 py-1.5 rounded-lg border border-white/10 bg-zinc-900/90 text-xs text-zinc-200 focus:outline-none focus:border-violet-500"
                    >
                      <option value="rewrite">Rewrite</option>
                      <option value="shorten">Shorten</option>
                      <option value="expand">Expand</option>
                      <option value="quantify">Quantify</option>
                      <option value="technical_tone">Technical</option>
                      <option value="leadership_tone">Leadership</option>
                      <option value="star_format">STAR</option>
                    </select>
                  </>
                )}
                <button
                  onClick={() => void handleTailorClick()}
                  disabled={isTailoring || !jdAnalysis}
                  title={!jdAnalysis ? 'Add and analyze a job description before tailoring.' : undefined}
                  aria-describedby={!jdAnalysis ? 'resume-tailor-requirement' : undefined}
                  className="flex items-center space-x-2 px-3.5 py-1.5 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 hover:from-violet-500 hover:to-indigo-500 text-white text-xs font-semibold whitespace-nowrap shadow-lg shadow-violet-600/25 disabled:opacity-50 transition-all"
                >
                  {isTailoring ? (
                    <>
                      <div className="w-3.5 h-3.5 border-2 border-white border-t-transparent rounded-full animate-spin" />
                      <span>Tailoring...</span>
                    </>
                  ) : (
                    <>
                      <Wand2 className="w-3.5 h-3.5" />
                      <span>{jdAnalysis ? 'AI Tailor Resume' : 'Add JD to Tailor'}</span>
                    </>
                  )}
                </button>
                {!jdAnalysis && (
                  <span id="resume-tailor-requirement" className="sr-only">
                    Open Target Job and analyze a job description to enable AI tailoring.
                  </span>
                )}
              </div>
            </div>

            {/* Inline Status Banner */}
            {statusBanner && (
              <div
                role={statusBanner.type === 'error' ? 'alert' : 'status'}
                className={`px-6 py-2 text-xs font-medium flex items-center justify-between border-b shrink-0 ${
                  statusBanner.type === 'error'
                    ? 'bg-rose-500/10 border-rose-500/20 text-rose-300'
                    : statusBanner.type === 'success'
                    ? 'bg-emerald-500/10 border-emerald-500/20 text-emerald-300'
                    : 'bg-indigo-500/10 border-indigo-500/20 text-indigo-300'
                }`}
              >
                <div className="flex items-center space-x-2">
                  {statusBanner.type === 'success' ? (
                    <CheckCircle2 className="w-4 h-4 shrink-0 text-emerald-400" />
                  ) : (
                    <AlertCircle className="w-4 h-4 shrink-0" />
                  )}
                  <span>{statusBanner.text}</span>
                </div>
                <button
                  onClick={() => setStatusBanner(null)}
                  className="opacity-70 hover:opacity-100 font-bold px-1"
                  aria-label="Dismiss banner"
                >
                  ×
                </button>
              </div>
            )}

            {/* Step 3 Active Tab View */}
            <div className="flex-1 min-h-0 overflow-y-auto flex flex-col">
              {activeTab === 'editor' && <ResumeEditor />}
              {activeTab === 'preview' && <LivePreview />}
              {activeTab === 'ats' && <ATSDashboard />}
              {activeTab === 'diff' && <DiffViewer />}
              {activeTab === 'templates' && <TemplateSelector />}
              {activeTab === 'suggestions' && <SuggestionsPanel />}
              {activeTab === 'versions' && <VersionHistory />}
              {activeTab === 'export' && <ExportPanel />}
              {activeTab === 'latex' && <LatexStudio />}
            </div>
          </div>
        )}
      </div>

      {showReviewModal && <ReviewStep />}
    </div>
  );
}
