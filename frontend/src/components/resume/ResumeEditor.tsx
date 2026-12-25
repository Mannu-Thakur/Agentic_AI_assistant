import React, { useState, useEffect } from 'react';
import {
  User, Briefcase, Code, Globe, Plus, Trash2,
  FolderGit2, GraduationCap, Award, Trophy, Languages as LangIcon
} from 'lucide-react';
import { useResumeStore } from '../../store/resumeStore';

/** Input for comma-separated values that never swallows trailing commas or spaces while typing. */
const CommaListInput: React.FC<{
  value: string[];
  onChange: (next: string[]) => void;
  placeholder?: string;
  className?: string;
}> = ({ value, onChange, placeholder, className }) => {
  const joined = value.join(', ');
  const [draft, setDraft] = useState(joined);

  useEffect(() => {
    const parsedDraft = draft.split(',').map((s) => s.trim()).filter(Boolean);
    if (parsedDraft.join('\0') !== value.join('\0')) {
      setDraft(joined);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [joined]);

  return (
    <input
      type="text"
      value={draft}
      onChange={(e) => {
        const raw = e.target.value;
        setDraft(raw);
        const list = raw.split(',').map((s) => s.trim()).filter(Boolean);
        onChange(list);
      }}
      onBlur={() => setDraft(value.join(', '))}
      placeholder={placeholder}
      className={className}
    />
  );
};

export const ResumeEditor: React.FC = () => {
  const { currentResume, updateResume } = useResumeStore();

  const updatePersonal = (field: string, val: string) => {
    updateResume((prev) => ({
      ...prev,
      personal: { ...prev.personal, [field]: val },
    }));
  };

  // ── Experience helpers ──
  const updateExperience = (index: number, field: string, val: any) => {
    updateResume((prev) => {
      const exp = [...prev.experience];
      exp[index] = { ...exp[index], [field]: val };
      return { ...prev, experience: exp };
    });
  };

  const addExperience = () => {
    updateResume((prev) => ({
      ...prev,
      experience: [
        ...prev.experience,
        {
          id: `exp_${Date.now()}`,
          company: '',
          role: '',
          location: '',
          start_date: '',
          end_date: 'Present',
          is_current: true,
          bullets: [''],
          technologies: [],
        },
      ],
    }));
  };

  const removeExperience = (index: number) => {
    updateResume((prev) => ({
      ...prev,
      experience: prev.experience.filter((_, i) => i !== index),
    }));
  };

  const updateExpBullet = (expIndex: number, bulletIndex: number, val: string) => {
    updateResume((prev) => {
      const exp = [...prev.experience];
      const bullets = [...exp[expIndex].bullets];
      bullets[bulletIndex] = val;
      exp[expIndex] = { ...exp[expIndex], bullets };
      return { ...prev, experience: exp };
    });
  };

  const addExpBullet = (expIndex: number) => {
    updateResume((prev) => {
      const exp = [...prev.experience];
      exp[expIndex] = { ...exp[expIndex], bullets: [...exp[expIndex].bullets, ''] };
      return { ...prev, experience: exp };
    });
  };

  const removeExpBullet = (expIndex: number, bulletIndex: number) => {
    updateResume((prev) => {
      const exp = [...prev.experience];
      exp[expIndex] = {
        ...exp[expIndex],
        bullets: exp[expIndex].bullets.filter((_, i) => i !== bulletIndex),
      };
      return { ...prev, experience: exp };
    });
  };

  // ── Skills helpers ──
  const updateSkillCategory = (catIndex: number, val: string) => {
    updateResume((prev) => {
      const skills = [...prev.skills];
      skills[catIndex] = { ...skills[catIndex], category: val };
      return { ...prev, skills };
    });
  };

  const updateSkillList = (catIndex: number, list: string[]) => {
    updateResume((prev) => {
      const skills = [...prev.skills];
      skills[catIndex] = { ...skills[catIndex], skills: list };
      return { ...prev, skills };
    });
  };

  const addSkillGroup = () => {
    updateResume((prev) => ({
      ...prev,
      skills: [...prev.skills, { category: 'Tools & Frameworks', skills: [] }],
    }));
  };

  const removeSkillGroup = (catIndex: number) => {
    updateResume((prev) => ({
      ...prev,
      skills: prev.skills.filter((_, i) => i !== catIndex),
    }));
  };

  // ── Projects helpers ──
  const updateProject = (idx: number, field: string, val: any) => {
    updateResume((prev) => {
      const projects = [...prev.projects];
      projects[idx] = { ...projects[idx], [field]: val };
      return { ...prev, projects };
    });
  };

  const addProject = () => {
    updateResume((prev) => ({
      ...prev,
      projects: [
        ...prev.projects,
        {
          id: `proj_${Date.now()}`,
          name: '',
          description: '',
          technologies: [],
          url: '',
          github_url: '',
          bullets: [''],
          start_date: '',
          end_date: '',
        },
      ],
    }));
  };

  const removeProject = (idx: number) => {
    updateResume((prev) => ({
      ...prev,
      projects: prev.projects.filter((_, i) => i !== idx),
    }));
  };

  const updateProjectBullet = (pIdx: number, bIdx: number, val: string) => {
    updateResume((prev) => {
      const projects = [...prev.projects];
      const bullets = [...projects[pIdx].bullets];
      bullets[bIdx] = val;
      projects[pIdx] = { ...projects[pIdx], bullets };
      return { ...prev, projects };
    });
  };

  const addProjectBullet = (pIdx: number) => {
    updateResume((prev) => {
      const projects = [...prev.projects];
      projects[pIdx] = { ...projects[pIdx], bullets: [...projects[pIdx].bullets, ''] };
      return { ...prev, projects };
    });
  };

  const removeProjectBullet = (pIdx: number, bIdx: number) => {
    updateResume((prev) => {
      const projects = [...prev.projects];
      projects[pIdx] = { ...projects[pIdx], bullets: projects[pIdx].bullets.filter((_, i) => i !== bIdx) };
      return { ...prev, projects };
    });
  };

  // ── Education helpers ──
  const updateEducation = (idx: number, field: string, val: any) => {
    updateResume((prev) => {
      const education = [...prev.education];
      education[idx] = { ...education[idx], [field]: val };
      return { ...prev, education };
    });
  };

  const addEducation = () => {
    updateResume((prev) => ({
      ...prev,
      education: [
        ...prev.education,
        {
          id: `edu_${Date.now()}`,
          institution: '',
          degree: '',
          field_of_study: '',
          location: '',
          start_date: '',
          end_date: '',
          gpa: '',
          honors: '',
          relevant_courses: [],
        },
      ],
    }));
  };

  const removeEducation = (idx: number) => {
    updateResume((prev) => ({
      ...prev,
      education: prev.education.filter((_, i) => i !== idx),
    }));
  };

  // ── Certifications helpers ──
  const updateCert = (idx: number, field: string, val: string) => {
    updateResume((prev) => {
      const certifications = [...prev.certifications];
      certifications[idx] = { ...certifications[idx], [field]: val };
      return { ...prev, certifications };
    });
  };

  const addCert = () => {
    updateResume((prev) => ({
      ...prev,
      certifications: [
        ...prev.certifications,
        { id: `cert_${Date.now()}`, name: '', issuer: '', date: '', url: '', expiry: '' },
      ],
    }));
  };

  const removeCert = (idx: number) => {
    updateResume((prev) => ({
      ...prev,
      certifications: prev.certifications.filter((_, i) => i !== idx),
    }));
  };

  // ── Achievements helpers ──
  const updateAch = (idx: number, field: string, val: string) => {
    updateResume((prev) => {
      const achievements = [...prev.achievements];
      achievements[idx] = { ...achievements[idx], [field]: val };
      return { ...prev, achievements };
    });
  };

  const addAch = () => {
    updateResume((prev) => ({
      ...prev,
      achievements: [
        ...prev.achievements,
        { id: `ach_${Date.now()}`, title: '', description: '', date: '' },
      ],
    }));
  };

  const removeAch = (idx: number) => {
    updateResume((prev) => ({
      ...prev,
      achievements: prev.achievements.filter((_, i) => i !== idx),
    }));
  };

  // ── Languages helpers ──
  const updateLang = (idx: number, field: 'language' | 'proficiency', val: string) => {
    updateResume((prev) => {
      const languages = [...prev.languages];
      languages[idx] = { ...languages[idx], [field]: val };
      return { ...prev, languages };
    });
  };

  const addLang = () => {
    updateResume((prev) => ({
      ...prev,
      languages: [...prev.languages, { language: '', proficiency: 'Professional' }],
    }));
  };

  const removeLang = (idx: number) => {
    updateResume((prev) => ({
      ...prev,
      languages: prev.languages.filter((_, i) => i !== idx),
    }));
  };

  const inputCls = 'w-full p-2.5 rounded-xl border border-border bg-background text-foreground focus:outline-none focus:ring-1 focus:ring-violet-500';
  const smallInputCls = 'w-full p-2 rounded-lg border border-border bg-background text-foreground focus:outline-none focus:ring-1 focus:ring-violet-500';

  return (
    <div className="space-y-8 p-6 max-w-4xl mx-auto overflow-y-auto max-h-[calc(100vh-140px)] custom-scrollbar">
      {/* Personal Information */}
      <div className="p-6 rounded-2xl border border-border bg-card/60 space-y-4">
        <h3 className="font-semibold text-lg flex items-center space-x-2 text-violet-400">
          <User className="w-5 h-5" />
          <span>Personal Information</span>
        </h3>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-xs">
          <div>
            <label className="block text-muted-foreground mb-1">Full Name</label>
            <input type="text" value={currentResume.personal.name} onChange={(e) => updatePersonal('name', e.target.value)} className={inputCls} />
          </div>
          <div>
            <label className="block text-muted-foreground mb-1">Target Headline</label>
            <input
              type="text"
              placeholder="e.g. Senior Full Stack AI Engineer"
              value={currentResume.headline}
              onChange={(e) => updateResume((prev) => ({ ...prev, headline: e.target.value }))}
              className={inputCls}
            />
          </div>
          <div>
            <label className="block text-muted-foreground mb-1">Email</label>
            <input type="email" value={currentResume.personal.email} onChange={(e) => updatePersonal('email', e.target.value)} className={inputCls} />
          </div>
          <div>
            <label className="block text-muted-foreground mb-1">Phone</label>
            <input type="text" value={currentResume.personal.phone} onChange={(e) => updatePersonal('phone', e.target.value)} className={inputCls} />
          </div>
          <div>
            <label className="block text-muted-foreground mb-1">Location</label>
            <input type="text" value={currentResume.personal.location} onChange={(e) => updatePersonal('location', e.target.value)} className={inputCls} />
          </div>
          <div>
            <label className="block text-muted-foreground mb-1">LinkedIn URL</label>
            <input type="text" value={currentResume.personal.linkedin} onChange={(e) => updatePersonal('linkedin', e.target.value)} className={inputCls} />
          </div>
          <div>
            <label className="block text-muted-foreground mb-1">GitHub URL</label>
            <input type="text" value={currentResume.personal.github} onChange={(e) => updatePersonal('github', e.target.value)} className={inputCls} />
          </div>
          <div>
            <label className="block text-muted-foreground mb-1">Website / Portfolio</label>
            <input
              type="text"
              placeholder="https://yoursite.com"
              value={currentResume.personal.website || currentResume.personal.portfolio}
              onChange={(e) => updateResume((prev) => ({
                ...prev,
                personal: { ...prev.personal, website: e.target.value, portfolio: e.target.value },
              }))}
              className={inputCls}
            />
          </div>
        </div>
      </div>

      {/* Summary */}
      <div className="p-6 rounded-2xl border border-border bg-card/60 space-y-4">
        <h3 className="font-semibold text-lg flex items-center space-x-2 text-indigo-400">
          <Globe className="w-5 h-5" />
          <span>Professional Summary</span>
        </h3>
        <textarea
          rows={4}
          placeholder="Concise 2-4 sentence summary of your core expertise and achievements..."
          value={currentResume.summary}
          onChange={(e) => updateResume((prev) => ({ ...prev, summary: e.target.value }))}
          className="w-full p-3 rounded-xl border border-border bg-background text-xs leading-relaxed text-foreground focus:outline-none focus:ring-1 focus:ring-violet-500"
        />
      </div>

      {/* Skills */}
      <div className="p-6 rounded-2xl border border-border bg-card/60 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="font-semibold text-lg flex items-center space-x-2 text-cyan-400">
            <Code className="w-5 h-5" />
            <span>Skills</span>
          </h3>
          <button
            onClick={addSkillGroup}
            className="flex items-center space-x-1 px-3 py-1.5 rounded-lg border border-border bg-secondary hover:bg-muted text-xs transition-all"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Add Category</span>
          </button>
        </div>

        {currentResume.skills.map((sg, idx) => (
          <div key={idx} className="p-4 rounded-xl border border-border bg-background/50 space-y-3 text-xs">
            <div className="flex items-center justify-between gap-2">
              <input
                type="text"
                value={sg.category}
                onChange={(e) => updateSkillCategory(idx, e.target.value)}
                placeholder="Category (e.g. Languages)"
                className="font-semibold p-1.5 rounded-lg border border-border bg-background text-foreground flex-1 max-w-xs"
              />
              <button onClick={() => removeSkillGroup(idx)} className="p-1 rounded text-red-400 hover:bg-red-500/10" aria-label="Remove skill category">
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
            <CommaListInput
              value={sg.skills}
              onChange={(list) => updateSkillList(idx, list)}
              placeholder="Comma-separated skills (e.g. Python, React, Docker)"
              className={inputCls}
            />
          </div>
        ))}
      </div>

      {/* Experience */}
      <div className="p-6 rounded-2xl border border-border bg-card/60 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="font-semibold text-lg flex items-center space-x-2 text-emerald-400">
            <Briefcase className="w-5 h-5" />
            <span>Work Experience</span>
          </h3>
          <button
            onClick={addExperience}
            className="flex items-center space-x-1 px-3 py-1.5 rounded-lg border border-border bg-secondary hover:bg-muted text-xs transition-all"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Add Position</span>
          </button>
        </div>

        {currentResume.experience.map((exp, expIdx) => (
          <div key={exp.id || expIdx} className="p-5 rounded-2xl border border-border bg-background/50 space-y-4 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-sm text-foreground">Position #{expIdx + 1}</span>
              <button onClick={() => removeExperience(expIdx)} className="p-1 rounded text-red-400 hover:bg-red-500/10" aria-label="Remove position">
                <Trash2 className="w-4 h-4" />
              </button>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-muted-foreground mb-1">Company</label>
                <input type="text" value={exp.company} onChange={(e) => updateExperience(expIdx, 'company', e.target.value)} className={smallInputCls} />
              </div>
              <div>
                <label className="block text-muted-foreground mb-1">Role Title</label>
                <input type="text" value={exp.role} onChange={(e) => updateExperience(expIdx, 'role', e.target.value)} className={smallInputCls} />
              </div>
              <div>
                <label className="block text-muted-foreground mb-1">Location</label>
                <input type="text" value={exp.location} onChange={(e) => updateExperience(expIdx, 'location', e.target.value)} className={smallInputCls} />
              </div>
              <div>
                <label className="block text-muted-foreground mb-1">Technologies (comma-separated)</label>
                <CommaListInput value={exp.technologies || []} onChange={(list) => updateExperience(expIdx, 'technologies', list)} placeholder="Python, FastAPI, Redis" className={smallInputCls} />
              </div>
              <div>
                <label className="block text-muted-foreground mb-1">Start Date</label>
                <input type="text" placeholder="Jan 2023" value={exp.start_date} onChange={(e) => updateExperience(expIdx, 'start_date', e.target.value)} className={smallInputCls} />
              </div>
              <div>
                <label className="block text-muted-foreground mb-1">End Date</label>
                <input
                  type="text"
                  placeholder="Present"
                  value={exp.end_date}
                  onChange={(e) => {
                    const v = e.target.value;
                    updateExperience(expIdx, 'end_date', v);
                    updateExperience(expIdx, 'is_current', /^(present|current)$/i.test(v.trim()));
                  }}
                  className={smallInputCls}
                />
              </div>
            </div>

            <div className="space-y-2">
              <label className="block font-medium text-muted-foreground">Bullet Points</label>
              {exp.bullets.map((b, bIdx) => (
                <div key={bIdx} className="flex items-center space-x-2">
                  <textarea
                    rows={2}
                    placeholder="Describe your impact with real metrics..."
                    value={b}
                    onChange={(e) => updateExpBullet(expIdx, bIdx, e.target.value)}
                    className="flex-1 p-2 rounded-lg border border-border bg-background text-foreground resize-y"
                  />
                  <button onClick={() => removeExpBullet(expIdx, bIdx)} className="p-1 rounded text-red-400 hover:bg-red-500/10" aria-label="Remove bullet">
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              ))}
              <button onClick={() => addExpBullet(expIdx)} className="text-xs text-violet-400 hover:underline flex items-center space-x-1 pt-1">
                <Plus className="w-3 h-3" />
                <span>Add Bullet</span>
              </button>
            </div>
          </div>
        ))}
      </div>

      {/* Projects */}
      <div className="p-6 rounded-2xl border border-border bg-card/60 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="font-semibold text-lg flex items-center space-x-2 text-fuchsia-400">
            <FolderGit2 className="w-5 h-5" />
            <span>Projects</span>
          </h3>
          <button onClick={addProject} className="flex items-center space-x-1 px-3 py-1.5 rounded-lg border border-border bg-secondary hover:bg-muted text-xs transition-all">
            <Plus className="w-3.5 h-3.5" />
            <span>Add Project</span>
          </button>
        </div>

        {currentResume.projects.map((proj, pIdx) => (
          <div key={proj.id || pIdx} className="p-5 rounded-2xl border border-border bg-background/50 space-y-3 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-sm text-foreground">Project #{pIdx + 1}</span>
              <button onClick={() => removeProject(pIdx)} className="p-1 rounded text-red-400 hover:bg-red-500/10" aria-label="Remove project">
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-muted-foreground mb-1">Project Name</label>
                <input type="text" value={proj.name} onChange={(e) => updateProject(pIdx, 'name', e.target.value)} className={smallInputCls} />
              </div>
              <div>
                <label className="block text-muted-foreground mb-1">URL / GitHub</label>
                <input type="text" value={proj.url || proj.github_url} onChange={(e) => updateProject(pIdx, 'url', e.target.value)} className={smallInputCls} />
              </div>
            </div>
            <div>
              <label className="block text-muted-foreground mb-1">Technologies (comma-separated)</label>
              <CommaListInput value={proj.technologies || []} onChange={(list) => updateProject(pIdx, 'technologies', list)} placeholder="React, FastAPI, Docker" className={smallInputCls} />
            </div>
            <div>
              <label className="block text-muted-foreground mb-1">Description</label>
              <textarea rows={2} value={proj.description} onChange={(e) => updateProject(pIdx, 'description', e.target.value)} className={`${smallInputCls} resize-y`} />
            </div>
            <div className="space-y-2">
              <label className="block font-medium text-muted-foreground">Key Highlights</label>
              {proj.bullets.map((b, bIdx) => (
                <div key={bIdx} className="flex items-center space-x-2">
                  <textarea rows={2} value={b} onChange={(e) => updateProjectBullet(pIdx, bIdx, e.target.value)} className="flex-1 p-2 rounded-lg border border-border bg-background text-foreground resize-y" />
                  <button onClick={() => removeProjectBullet(pIdx, bIdx)} className="p-1 rounded text-red-400 hover:bg-red-500/10" aria-label="Remove project bullet">
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              ))}
              <button onClick={() => addProjectBullet(pIdx)} className="text-xs text-violet-400 hover:underline flex items-center space-x-1 pt-1">
                <Plus className="w-3 h-3" />
                <span>Add Bullet</span>
              </button>
            </div>
          </div>
        ))}
      </div>

      {/* Education */}
      <div className="p-6 rounded-2xl border border-border bg-card/60 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="font-semibold text-lg flex items-center space-x-2 text-amber-400">
            <GraduationCap className="w-5 h-5" />
            <span>Education</span>
          </h3>
          <button onClick={addEducation} className="flex items-center space-x-1 px-3 py-1.5 rounded-lg border border-border bg-secondary hover:bg-muted text-xs transition-all">
            <Plus className="w-3.5 h-3.5" />
            <span>Add Education</span>
          </button>
        </div>

        {currentResume.education.map((edu, idx) => (
          <div key={edu.id || idx} className="p-5 rounded-2xl border border-border bg-background/50 space-y-3 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-sm text-foreground">Education #{idx + 1}</span>
              <button onClick={() => removeEducation(idx)} className="p-1 rounded text-red-400 hover:bg-red-500/10" aria-label="Remove education">
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-muted-foreground mb-1">Institution</label>
                <input type="text" value={edu.institution} onChange={(e) => updateEducation(idx, 'institution', e.target.value)} className={smallInputCls} />
              </div>
              <div>
                <label className="block text-muted-foreground mb-1">Degree</label>
                <input type="text" placeholder="B.Tech / B.S." value={edu.degree} onChange={(e) => updateEducation(idx, 'degree', e.target.value)} className={smallInputCls} />
              </div>
              <div>
                <label className="block text-muted-foreground mb-1">Field of Study</label>
                <input type="text" placeholder="Computer Science" value={edu.field_of_study} onChange={(e) => updateEducation(idx, 'field_of_study', e.target.value)} className={smallInputCls} />
              </div>
              <div>
                <label className="block text-muted-foreground mb-1">GPA / CGPA</label>
                <input type="text" placeholder="3.8 / 4.0" value={edu.gpa} onChange={(e) => updateEducation(idx, 'gpa', e.target.value)} className={smallInputCls} />
              </div>
              <div>
                <label className="block text-muted-foreground mb-1">Start Date</label>
                <input type="text" placeholder="2020" value={edu.start_date} onChange={(e) => updateEducation(idx, 'start_date', e.target.value)} className={smallInputCls} />
              </div>
              <div>
                <label className="block text-muted-foreground mb-1">End Date</label>
                <input type="text" placeholder="2024" value={edu.end_date} onChange={(e) => updateEducation(idx, 'end_date', e.target.value)} className={smallInputCls} />
              </div>
            </div>
          </div>
        ))}
      </div>

      {/* Certifications */}
      <div className="p-6 rounded-2xl border border-border bg-card/60 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="font-semibold text-lg flex items-center space-x-2 text-sky-400">
            <Award className="w-5 h-5" />
            <span>Certifications</span>
          </h3>
          <button onClick={addCert} className="flex items-center space-x-1 px-3 py-1.5 rounded-lg border border-border bg-secondary hover:bg-muted text-xs transition-all">
            <Plus className="w-3.5 h-3.5" />
            <span>Add Certification</span>
          </button>
        </div>

        {currentResume.certifications.map((cert, idx) => (
          <div key={cert.id || idx} className="p-4 rounded-xl border border-border bg-background/50 grid grid-cols-1 sm:grid-cols-3 gap-3 items-end text-xs">
            <div>
              <label className="block text-muted-foreground mb-1">Name</label>
              <input type="text" value={cert.name} onChange={(e) => updateCert(idx, 'name', e.target.value)} className={smallInputCls} />
            </div>
            <div>
              <label className="block text-muted-foreground mb-1">Issuer</label>
              <input type="text" value={cert.issuer} onChange={(e) => updateCert(idx, 'issuer', e.target.value)} className={smallInputCls} />
            </div>
            <div className="flex items-end space-x-2">
              <div className="flex-1">
                <label className="block text-muted-foreground mb-1">Date</label>
                <input type="text" placeholder="2025" value={cert.date} onChange={(e) => updateCert(idx, 'date', e.target.value)} className={smallInputCls} />
              </div>
              <button onClick={() => removeCert(idx)} className="p-2 rounded text-red-400 hover:bg-red-500/10" aria-label="Remove certification">
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
          </div>
        ))}
      </div>

      {/* Achievements */}
      <div className="p-6 rounded-2xl border border-border bg-card/60 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="font-semibold text-lg flex items-center space-x-2 text-orange-400">
            <Trophy className="w-5 h-5" />
            <span>Achievements</span>
          </h3>
          <button onClick={addAch} className="flex items-center space-x-1 px-3 py-1.5 rounded-lg border border-border bg-secondary hover:bg-muted text-xs transition-all">
            <Plus className="w-3.5 h-3.5" />
            <span>Add Achievement</span>
          </button>
        </div>

        {currentResume.achievements.map((ach, idx) => (
          <div key={ach.id || idx} className="p-4 rounded-xl border border-border bg-background/50 space-y-3 text-xs">
            <div className="flex items-center gap-2">
              <input type="text" placeholder="Title" value={ach.title} onChange={(e) => updateAch(idx, 'title', e.target.value)} className={`${smallInputCls} flex-1`} />
              <input type="text" placeholder="Date" value={ach.date} onChange={(e) => updateAch(idx, 'date', e.target.value)} className="w-28 p-2 rounded-lg border border-border bg-background text-foreground" />
              <button onClick={() => removeAch(idx)} className="p-2 rounded text-red-400 hover:bg-red-500/10" aria-label="Remove achievement">
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
            <textarea rows={2} placeholder="Description" value={ach.description} onChange={(e) => updateAch(idx, 'description', e.target.value)} className={`${smallInputCls} resize-y`} />
          </div>
        ))}
      </div>

      {/* Languages */}
      <div className="p-6 rounded-2xl border border-border bg-card/60 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="font-semibold text-lg flex items-center space-x-2 text-teal-400">
            <LangIcon className="w-5 h-5" />
            <span>Languages</span>
          </h3>
          <button onClick={addLang} className="flex items-center space-x-1 px-3 py-1.5 rounded-lg border border-border bg-secondary hover:bg-muted text-xs transition-all">
            <Plus className="w-3.5 h-3.5" />
            <span>Add Language</span>
          </button>
        </div>

        {currentResume.languages.map((lang, idx) => (
          <div key={idx} className="flex items-center gap-3 text-xs">
            <input type="text" placeholder="Language (e.g. English)" value={lang.language} onChange={(e) => updateLang(idx, 'language', e.target.value)} className={`${smallInputCls} flex-1`} />
            <input type="text" placeholder="Proficiency (e.g. Native, Fluent)" value={lang.proficiency} onChange={(e) => updateLang(idx, 'proficiency', e.target.value)} className={`${smallInputCls} flex-1`} />
            <button onClick={() => removeLang(idx)} className="p-2 rounded text-red-400 hover:bg-red-500/10" aria-label="Remove language">
              <Trash2 className="w-4 h-4" />
            </button>
          </div>
        ))}
      </div>
    </div>
  );
};
