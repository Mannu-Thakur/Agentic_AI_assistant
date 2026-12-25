import React from 'react';
import { useResumeStore } from '../../store/resumeStore';
import { TemplateType } from '../../types/resume';

const formatDateRange = (start: string, end: string, isCurrent?: boolean) => {
  const s = (start || '').trim();
  const e = (isCurrent && !end?.trim()) ? 'Present' : (end || '').trim();
  if (s && e) return `${s} – ${e}`;
  if (s) return isCurrent ? `${s} – Present` : s;
  return e;
};

const stripScheme = (url: string) => url.replace(/^https?:\/\//i, '');

export const LivePreview: React.FC = () => {
  const { currentResume, selectedTemplate } = useResumeStore();
  const p = currentResume.personal;

  // Template styling classes — explicit readable colors for BOTH light and dark templates
  const getTemplateStyles = (tpl: TemplateType) => {
    switch (tpl) {
      case 'classic_ats':
        return {
          container: 'bg-white text-gray-900 font-serif p-10 shadow-2xl max-w-[800px] mx-auto min-h-[1050px]',
          name: 'text-2xl font-bold uppercase tracking-wide text-black border-b-2 border-black pb-1',
          headline: 'text-xs text-gray-700 font-medium italic',
          contact: 'text-gray-700',
          sectionHeader: 'text-sm font-bold uppercase border-b border-gray-400 pb-0.5 mt-4 mb-2 text-black',
          subhead: 'text-sm font-bold text-gray-900',
          subCompany: 'text-gray-700',
          bodyText: 'text-gray-800',
          mutedText: 'text-gray-600',
          labelText: 'text-gray-900',
          accentText: 'text-gray-700',
        };
      case 'minimal':
        return {
          container: 'bg-white text-gray-800 font-sans p-12 shadow-2xl max-w-[800px] mx-auto min-h-[1050px]',
          name: 'text-3xl font-light tracking-tight text-gray-900',
          headline: 'text-xs text-gray-500 font-medium',
          contact: 'text-gray-500',
          sectionHeader: 'text-xs font-semibold tracking-widest uppercase text-gray-500 mt-6 mb-3',
          subhead: 'text-sm font-semibold text-gray-900',
          subCompany: 'text-gray-600',
          bodyText: 'text-gray-700',
          mutedText: 'text-gray-500',
          labelText: 'text-gray-900',
          accentText: 'text-gray-600',
        };
      case 'executive':
        return {
          container: 'bg-slate-900 text-slate-100 font-sans p-10 shadow-2xl max-w-[800px] mx-auto min-h-[1050px]',
          name: 'text-3xl font-extrabold text-amber-400 tracking-tight',
          headline: 'text-xs text-amber-200 font-medium tracking-wide uppercase',
          contact: 'text-slate-300',
          sectionHeader: 'text-xs font-bold uppercase tracking-wider text-amber-400 border-b border-amber-500/30 pb-1 mt-6 mb-3',
          subhead: 'text-sm font-bold text-white',
          subCompany: 'text-slate-300',
          bodyText: 'text-slate-200',
          mutedText: 'text-slate-400',
          labelText: 'text-amber-300',
          accentText: 'text-amber-300',
        };
      case 'developer':
        return {
          container: 'bg-zinc-950 text-zinc-200 font-mono p-8 shadow-2xl max-w-[800px] mx-auto min-h-[1050px] border border-zinc-800',
          name: 'text-2xl font-bold text-emerald-400',
          headline: 'text-xs text-emerald-300 font-medium',
          contact: 'text-zinc-400',
          sectionHeader: 'text-xs font-bold text-emerald-400 border-b border-emerald-500/30 pb-1 mt-5 mb-2',
          subhead: 'text-sm font-bold text-zinc-100',
          subCompany: 'text-zinc-300',
          bodyText: 'text-zinc-300',
          mutedText: 'text-zinc-400',
          labelText: 'text-emerald-300',
          accentText: 'text-cyan-400',
        };
      case 'academic':
        return {
          container: 'bg-amber-50/90 text-gray-900 font-serif p-12 shadow-2xl max-w-[800px] mx-auto min-h-[1050px]',
          name: 'text-2xl font-normal text-purple-950 border-b border-purple-900/30 pb-2',
          headline: 'text-xs text-purple-800 font-medium italic',
          contact: 'text-gray-700',
          sectionHeader: 'text-xs font-bold uppercase tracking-widest text-purple-900 mt-6 mb-2',
          subhead: 'text-sm font-bold text-gray-900',
          subCompany: 'text-gray-700',
          bodyText: 'text-gray-800',
          mutedText: 'text-gray-600',
          labelText: 'text-purple-950',
          accentText: 'text-purple-800',
        };
      case 'modern':
      default:
        return {
          container: 'bg-white text-gray-900 font-sans p-10 shadow-2xl max-w-[800px] mx-auto min-h-[1050px] border border-gray-200',
          name: 'text-3xl font-extrabold text-violet-700 tracking-tight',
          headline: 'text-xs text-indigo-600 font-medium',
          contact: 'text-gray-600',
          sectionHeader: 'text-xs font-bold uppercase tracking-wider text-violet-700 border-b-2 border-violet-600 pb-1 mt-6 mb-3',
          subhead: 'text-sm font-bold text-gray-900',
          subCompany: 'text-gray-700',
          bodyText: 'text-gray-700',
          mutedText: 'text-gray-500',
          labelText: 'text-gray-900',
          accentText: 'text-violet-600',
        };
    }
  };

  const st = getTemplateStyles(selectedTemplate);
  const nonEmptySkills = currentResume.skills.filter((sg) => sg.skills.some((s) => s.trim()));
  const contactItems = [
    p.email,
    p.phone,
    p.location,
    p.linkedin ? stripScheme(p.linkedin) : '',
    p.github ? stripScheme(p.github) : '',
    p.website ? stripScheme(p.website) : '',
    p.portfolio && p.portfolio !== p.website ? stripScheme(p.portfolio) : '',
  ].filter(Boolean);

  return (
    <div className="p-6 overflow-y-auto max-h-[calc(100vh-140px)] custom-scrollbar bg-card/20">
      <div className={st.container}>
        {/* Header */}
        <div className="space-y-1">
          <h1 className={st.name}>{p.name || 'Your Full Name'}</h1>
          {currentResume.headline && (
            <p className={st.headline}>{currentResume.headline}</p>
          )}
          {contactItems.length > 0 && (
            <div className={`flex flex-wrap gap-x-2 gap-y-1 text-[11px] pt-1 ${st.contact}`}>
              {contactItems.map((item, i) => (
                <React.Fragment key={i}>
                  {i > 0 && <span>•</span>}
                  <span>{item}</span>
                </React.Fragment>
              ))}
            </div>
          )}
        </div>

        {/* Summary */}
        {currentResume.summary && (
          <div>
            <h2 className={st.sectionHeader}>Professional Summary</h2>
            <p className={`text-xs leading-relaxed whitespace-pre-wrap ${st.bodyText}`}>{currentResume.summary}</p>
          </div>
        )}

        {/* Skills */}
        {nonEmptySkills.length > 0 && (
          <div>
            <h2 className={st.sectionHeader}>Skills</h2>
            <div className="space-y-1 text-xs">
              {nonEmptySkills.map((sg, idx) => (
                <div key={idx} className="flex flex-wrap gap-x-2">
                  <span className={`font-semibold min-w-[120px] ${st.labelText}`}>{sg.category}:</span>
                  <span className={st.bodyText}>{sg.skills.filter((s) => s.trim()).join(', ')}</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Experience */}
        {currentResume.experience.length > 0 && (
          <div>
            <h2 className={st.sectionHeader}>Work Experience</h2>
            <div className="space-y-4">
              {currentResume.experience.map((exp, idx) => {
                const dateLabel = formatDateRange(exp.start_date, exp.end_date, exp.is_current);
                return (
                  <div key={exp.id || idx} className="space-y-1">
                    <div className="flex justify-between items-baseline gap-2">
                      <span className={st.subhead}>
                        {exp.role}
                        {exp.company && (
                          <>
                            {' — '}
                            <span className={`font-semibold ${st.subCompany}`}>{exp.company}</span>
                          </>
                        )}
                        {exp.location && <span className={`font-normal text-[11px] ${st.mutedText}`}> ({exp.location})</span>}
                      </span>
                      {dateLabel && (
                        <span className={`text-[11px] font-mono shrink-0 ${st.mutedText}`}>{dateLabel}</span>
                      )}
                    </div>
                    {exp.bullets.filter((b) => b.trim()).length > 0 && (
                      <ul className={`list-disc list-inside text-xs space-y-1 ${st.bodyText}`}>
                        {exp.bullets.filter((b) => b.trim()).map((b, bIdx) => (
                          <li key={bIdx} className="leading-relaxed">{b}</li>
                        ))}
                      </ul>
                    )}
                    {exp.technologies && exp.technologies.length > 0 && (
                      <p className={`text-[11px] ${st.accentText}`}>
                        Tech: {exp.technologies.join(', ')}
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Projects */}
        {currentResume.projects.length > 0 && (
          <div>
            <h2 className={st.sectionHeader}>Projects</h2>
            <div className="space-y-3">
              {currentResume.projects.map((proj, idx) => {
                const projLink = proj.link || proj.url || proj.github_url;
                return (
                  <div key={proj.id || idx} className="space-y-1 text-xs">
                    <div className="flex justify-between items-baseline gap-2">
                      <span className={st.subhead}>
                        {proj.name}
                        {projLink && (
                          <span className={`ml-2 text-[10px] font-normal ${st.mutedText}`}>
                            ({stripScheme(projLink)})
                          </span>
                        )}
                      </span>
                      {proj.technologies.length > 0 && (
                        <span className={`text-[10px] shrink-0 ${st.accentText}`}>{proj.technologies.join(', ')}</span>
                      )}
                    </div>
                    {proj.description && <p className={st.bodyText}>{proj.description}</p>}
                    {proj.bullets.filter((b) => b.trim()).length > 0 && (
                      <ul className={`list-disc list-inside space-y-0.5 ${st.bodyText}`}>
                        {proj.bullets.filter((b) => b.trim()).map((b, bIdx) => (
                          <li key={bIdx}>{b}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Education */}
        {currentResume.education.length > 0 && (
          <div>
            <h2 className={st.sectionHeader}>Education</h2>
            <div className="space-y-2">
              {currentResume.education.map((edu, idx) => {
                const dateLabel = formatDateRange(edu.start_date, edu.end_date);
                return (
                  <div key={edu.id || idx} className="flex justify-between items-baseline gap-2 text-xs">
                    <div>
                      {edu.institution && <span className={st.subhead}>{edu.institution}</span>}
                      {(edu.degree || edu.field_of_study || edu.gpa || edu.honors) && (
                        <span className={st.bodyText}>
                          {edu.institution ? ' — ' : ''}
                          {edu.degree}
                          {edu.field_of_study ? ` in ${edu.field_of_study}` : ''}
                          {edu.gpa ? ` (GPA: ${edu.gpa})` : ''}
                          {edu.honors ? ` · ${edu.honors}` : ''}
                        </span>
                      )}
                    </div>
                    {dateLabel && (
                      <span className={`text-[11px] font-mono shrink-0 ${st.mutedText}`}>{dateLabel}</span>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Achievements */}
        {currentResume.achievements && currentResume.achievements.length > 0 && (
          <div>
            <h2 className={st.sectionHeader}>Achievements</h2>
            <ul className={`list-disc list-inside text-xs space-y-1 ${st.bodyText}`}>
              {currentResume.achievements.map((ach, idx) => {
                const title = (ach.title || '').trim();
                const desc = (ach.description || '').trim();
                const showTitlePrefix =
                  Boolean(title) &&
                  desc !== title &&
                  !desc.toLowerCase().startsWith(`${title.toLowerCase()}:`);
                return (
                  <li key={ach.id || idx} className="leading-relaxed">
                    {showTitlePrefix ? (
                      <span className={`font-semibold ${st.labelText}`}>{title}: </span>
                    ) : null}
                    <span>{desc || title}</span>
                    {ach.date && <span className={`ml-1 text-[10px] ${st.mutedText}`}>({ach.date})</span>}
                  </li>
                );
              })}
            </ul>
          </div>
        )}

        {/* Certifications */}
        {currentResume.certifications && currentResume.certifications.length > 0 && (
          <div>
            <h2 className={st.sectionHeader}>Certifications</h2>
            <div className={`space-y-1 text-xs ${st.bodyText}`}>
              {currentResume.certifications.map((cert, idx) => (
                <div key={cert.id || idx}>
                  <span className={`font-semibold ${st.labelText}`}>{cert.name}</span>
                  {cert.issuer && <span> — {cert.issuer}</span>}
                  {cert.date && <span className={`font-mono ${st.mutedText}`}> ({cert.date})</span>}
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Languages */}
        {currentResume.languages && currentResume.languages.length > 0 && (
          <div>
            <h2 className={st.sectionHeader}>Languages</h2>
            <div className={`text-xs flex flex-wrap gap-x-4 gap-y-1 ${st.bodyText}`}>
              {currentResume.languages.map((lang, idx) => (
                <span key={idx}>
                  <span className={`font-medium ${st.labelText}`}>{lang.language}</span>
                  {lang.proficiency && <span className={st.mutedText}> ({lang.proficiency})</span>}
                </span>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
