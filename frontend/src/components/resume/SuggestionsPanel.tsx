import React, { useState } from 'react';
import { Lightbulb, Sparkles, Zap, CheckCircle2, ArrowRight, AlertCircle } from 'lucide-react';
import { useResumeStore } from '../../store/resumeStore';

const SUGGESTIONS = [
  { id: 'add_achievements', title: 'Add Quantified Metrics', desc: 'Improve wording of achievements already present in your resume', badge: 'High Impact', icon: Zap },
  { id: 'improve_action_verbs', title: 'Strong Action Verbs', desc: 'Replace passive phrases like "helped with" with "Spearheaded", "Engineered", "Reduced"', badge: 'ATS Boost', icon: Sparkles },
  { id: 'add_missing_skills', title: 'Add Missing JD Skills', desc: 'Extract missing skills evidenced in your experience and add them to Skills', badge: 'Keyword Gap', icon: Lightbulb },
  { id: 'improve_ats', title: 'Optimize for ATS Systems', desc: 'Align vocabulary and skill ordering with automated resume screeners', badge: 'ATS Safe', icon: CheckCircle2 },
  { id: 'reduce_to_one_page', title: 'Condense to 1 Page', desc: 'Trim low-impact bullets to fit cleanly on a single page', badge: 'Formatting', icon: Zap },
  { id: 'improve_technical_wording', title: 'Technical Depth Upgrade', desc: 'Use proper engineering terminology, system architecture keywords', badge: 'Technical', icon: Sparkles },
  { id: 'improve_leadership_wording', title: 'Leadership & Ownership', desc: 'Highlight cross-functional impact, team leadership, project ownership', badge: 'Management', icon: Lightbulb },
  { id: 'remove_repetition', title: 'Eliminate Repetitive Words', desc: 'Remove duplicate skills/bullets and vary repetitive phrasing', badge: 'Clarity', icon: CheckCircle2 },
];

export const SuggestionsPanel: React.FC = () => {
  const { applySuggestion, isApplyingSuggestion } = useResumeStore();
  const [activeId, setActiveId] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{ type: 'success' | 'error'; text: string } | null>(null);

  const handleApply = async (type: string) => {
    setActiveId(type);
    setFeedback(null);
    try {
      const changes = await applySuggestion(type);
      setFeedback({ type: 'success', text: changes.join(' ') || 'Enhancement applied.' });
    } catch (err: any) {
      setFeedback({ type: 'error', text: err.message || 'Failed to apply suggestion.' });
    } finally {
      setActiveId(null);
    }
  };

  return (
    <div className="space-y-6 p-6 max-w-4xl mx-auto overflow-y-auto max-h-[calc(100vh-140px)] custom-scrollbar">
      <div className="space-y-1">
        <h3 className="font-semibold text-lg flex items-center space-x-2 text-foreground">
          <Lightbulb className="w-5 h-5 text-amber-400" />
          <span>One-Click AI Resume Enhancements</span>
        </h3>
        <p className="text-xs text-muted-foreground">
          Select any suggestion to apply improvements specifically targeted to that aspect.
        </p>
      </div>

      {feedback && (
        <div
          role={feedback.type === 'error' ? 'alert' : 'status'}
          className={`flex items-start space-x-2.5 px-4 py-3 rounded-2xl border text-xs ${
            feedback.type === 'error'
              ? 'border-rose-500/30 bg-rose-500/10 text-rose-300'
              : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
          }`}
        >
          {feedback.type === 'error' ? (
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5 text-rose-400" />
          ) : (
            <CheckCircle2 className="w-4 h-4 shrink-0 mt-0.5 text-emerald-400" />
          )}
          <span className="flex-1 leading-relaxed">{feedback.text}</span>
          <button
            onClick={() => setFeedback(null)}
            className="opacity-70 hover:opacity-100 font-bold px-1"
            aria-label="Dismiss message"
          >
            ×
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {SUGGESTIONS.map((sug) => {
          const IconComp = sug.icon;
          const isRunningThis = isApplyingSuggestion && activeId === sug.id;
          return (
            <div
              key={sug.id}
              className="p-5 rounded-2xl border border-border bg-card/60 space-y-3 hover:border-violet-500/40 transition-all flex flex-col justify-between"
            >
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <div className="flex items-center space-x-2 text-violet-400">
                    <IconComp className="w-4 h-4" />
                    <h4 className="font-semibold text-sm text-foreground">{sug.title}</h4>
                  </div>
                  <span className="px-2 py-0.5 rounded text-[10px] bg-violet-500/10 text-violet-300 font-medium border border-violet-500/20">
                    {sug.badge}
                  </span>
                </div>
                <p className="text-xs text-muted-foreground leading-relaxed">{sug.desc}</p>
              </div>

              <button
                onClick={() => void handleApply(sug.id)}
                disabled={isApplyingSuggestion}
                className="flex items-center justify-center space-x-1.5 w-full py-2 rounded-xl bg-secondary hover:bg-violet-600 hover:text-white text-xs font-medium transition-all disabled:opacity-50"
              >
                {isRunningThis ? (
                  <>
                    <div className="w-3.5 h-3.5 border-2 border-current border-t-transparent rounded-full animate-spin" />
                    <span>Applying...</span>
                  </>
                ) : (
                  <>
                    <span>Apply Enhancement</span>
                    <ArrowRight className="w-3.5 h-3.5" />
                  </>
                )}
              </button>
            </div>
          );
        })}
      </div>
    </div>
  );
};
