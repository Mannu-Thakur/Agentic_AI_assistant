import React, { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import { useChatStore, getChatTimestamp } from '../store/chatStore';
import { useUIStore } from '../store/uiStore';
import { useAuthStore } from '../store/authStore';
import { apiRequest, BASE_URL } from '../services/api';
import { performLogout } from '../services/ssoApi';
import { uploadAndIndexDocument } from '../services/documentApi';
import { ProviderKeyManager } from '../services/providerKeyManager';
import Logo from '../components/ui/Logo';
import { Tooltip } from '../components/ui/Tooltip';
import KeyboardShortcutsModal from '../components/ui/KeyboardShortcutsModal';
import GlobalSearch from '../components/ui/GlobalSearch';
import { useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts';
import { ChatInput, ChatInputHandle } from '../components/chat/ChatInput';
import { TimeWidget } from '../components/chat/TimeWidget';
import { ToastContainer } from '../components/ui/Toast';
import { useToast } from '../hooks/useToast';
import { ShareModal } from '../components/chat/ShareModal';
import { SourcesDrawer, SourceItem, ActivityTrace } from '../components/chat/SourcesDrawer';
import { AnswerContextMenu } from '../components/chat/AnswerContextMenu';
import { TextSelectionTooltip } from '../components/chat/TextSelectionTooltip';
import { CanvasPanel } from '../components/chat/CanvasPanel';
import { NotificationBell } from '../components/ProactiveAlerts/NotificationBell';
// ── Multi-Agent Workspace ──────────────────────────────────────
import { MissionModeBanner } from '../components/agents/MissionModeBanner';
import { AgentTracePanel } from '../components/agents/AgentTracePanel';
import { ArtifactBrowser } from '../components/agents/ArtifactBrowser';
import { PlanDAG } from '../components/agents/PlanDAG';
import { CostDashboard } from '../components/agents/CostDashboard';
import { useMission } from '../hooks/useMission';
import {
  Upload, Plus, Terminal, Database, Lock,
  Sparkles, Cpu, X, CheckCircle2, Copy, Check,
  RefreshCw, ChevronLeft, ChevronRight, AlertCircle,
  Search, ArrowDown,
  MessageSquare, Pencil, Trash2, Pin,
  BookOpen, Share2, Download, FileJson, FileText,
  MoreHorizontal, Archive, FolderClosed, ChevronDown, ChevronUp, Files,
  Settings, LogOut, GitBranch, Link, PenLine, Eye, ExternalLink, Globe,
  SquarePen, Folder, SquareTerminal, BarChart2, Clock3
} from 'lucide-react';


// ─────────────────────────────────────────────────────────────
//  Types
// ─────────────────────────────────────────────────────────────
import { SourceDocument, DeveloperMetrics } from '../types/chat';

// Helper: Relative time formatter with UTC-safe parsing
// Backend stores naive UTC datetimes without timezone suffix;
// appending 'Z' prevents browsers from mis-interpreting them as local time.
function formatRelativeTime(dateStr?: string) {
  if (!dateStr) return '';
  let s = dateStr.trim();
  // If no timezone info, treat as UTC
  if (!s.endsWith('Z') && !/[+-]\d{2}:\d{2}$/.test(s)) {
    s = s.replace(' ', 'T');
    if (!s.includes('T')) s += 'T00:00:00Z';
    else s += 'Z';
  }
  const d = new Date(s);
  const now = new Date();
  const diffMs = now.getTime() - d.getTime();
  const diffMins = Math.floor(diffMs / 60000);
  const diffHours = Math.floor(diffMs / 3600000);

  if (diffMins < 1) return 'Just now';
  if (diffMins < 60) return `${diffMins}m ago`;
  if (diffHours < 24) return `${diffHours}h ago`;
  if (diffHours < 48) return 'Yesterday';
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

// ── Helper: Format Clean Chat Title — Smart & Descriptive ──────────
function formatChatTitle(rawTitle?: string): string {
  if (!rawTitle || rawTitle.trim() === '') return 'New Chat';
  let t = rawTitle.trim();
  const wc = t.split(/\s+/).filter(Boolean).length;
  if (wc <= 4 && !/^(hi|hello|hey|can you|what is|how to|i want|please|explain|tell me)/i.test(t)) {
    return t.charAt(0).toUpperCase() + t.slice(1);
  }
  const fillers = [
    /^(hi+|hello|hey there|hey|greetings|good (morning|afternoon|evening)),?\s*/i,
    /^(can you (please |kindly )?|could you (please |kindly )?|would you (please |kindly )?)/i,
    /^(please |kindly )/i,
    /^(i (want|need|would like|am looking) to (know|understand|learn|find out|ask about|discuss|talk about))\s*/i,
    /^(i (want|need|would like) (a|an|to))\s*/i,
    /^(tell me (everything |all )?about|tell me)\s*/i,
    /^(explain (everything about|all about|in detail|to me)?)\s*/i,
    /^(what (is|are|does|do|was|were|should|can|will|would)|what'?s)\s*/i,
    /^(how (do|does|can|should|to|is|are|was|were))\s*/i,
    /^(why (do|does|is|are|was|were|did|should|would))\s*/i,
    /^(who (is|are|was|were|did|created|invented|made|wrote))\s*/i,
    /^(when (was|were|is|are|did|do|does|should|will))\s*/i,
    /^(where (is|are|was|were|can|do|does|did|should|will))\s*/i,
    /^(give me (a|an|some|the)? ?(list|overview|summary|examples?|explanation|breakdown|details?) (of|about|on|for)?)\s*/i,
    /^(write (me )?(a|an|the)?)\s*/i,
    /^(create (me )?(a|an|the)?)\s*/i,
    /^(generate (me )?(a|an|the)?)\s*/i,
    /^(make (me )?(a|an|the)?)\s*/i,
    /^(help me (with|to|understand|learn|fix|debug|write|create|build|find))\s*/i,
    /^(i am |i'm |am |my name is )/i,
    /^(show me (how to|a|an|the|some)?)\s*/i,
    /^(teach me (about|how to|the)?)\s*/i,
    /^(i have a question (about|on|regarding)?)\s*/i,
    /^(i need help (with|on|understanding|about)?)\s*/i,
    /^(discuss|describe|list|summarize|compare) (the|a|an)?\s*/i,
    /^(difference between)\s*/i,
  ];
  let prev = '';
  while (prev !== t) { prev = t; for (const rx of fillers) t = t.replace(rx, '').trim(); }
  t = t.replace(/\s*(please|thanks?|thank you|asap|in detail|step by step)[.!?]*$/i,'').replace(/[?.!,;:]+$/,'').trim();
  const tech: [RegExp, string][] = [
    [/react\s*(js)?.*hook/i,'React Hooks'],[/react\s*(js)?.*state/i,'React State'],
    [/react\s*(js)?.*context/i,'React Context'],[/react\s*(js)?.*component/i,'React Components'],
    [/react\s*(js)?.*router/i,'React Router'],[/next\.?js/i,'Next.js'],[/node\.?js/i,'Node.js'],
    [/typescript/i,'TypeScript'],[/javascript/i,'JavaScript'],
    [/python.*async/i,'Python Async'],[/python.*pandas/i,'Python Pandas'],
    [/python.*flask/i,'Python Flask'],[/python.*django/i,'Python Django'],
    [/machine learning/i,'Machine Learning'],[/deep learning/i,'Deep Learning'],
    [/neural network/i,'Neural Networks'],[/large language model/i,'LLMs'],
    [/sql.*query/i,'SQL Query'],[/mongodb/i,'MongoDB'],[/postgresql/i,'PostgreSQL'],
    [/docker.*container/i,'Docker Containers'],[/kubernetes/i,'Kubernetes'],
    [/rest.*api/i,'REST API'],[/graphql/i,'GraphQL'],[/tcp.*udp/i,'TCP vs UDP'],
    [/git.*merge/i,'Git Merge'],[/git.*rebase/i,'Git Rebase'],
    [/css.*flexbox/i,'CSS Flexbox'],[/css.*grid/i,'CSS Grid'],
    [/langgraph/i,'LangGraph'],[/langchain/i,'LangChain'],
    [/gemini/i,'Gemini AI'],[/\bgpt\b/i,'GPT'],[/claude/i,'Claude AI'],[/openai/i,'OpenAI'],
    [/sort.*algorithm/i,'Sorting Algorithms'],[/binary search/i,'Binary Search'],
    [/dynamic programming/i,'Dynamic Programming'],
  ];
  for (const [rx, label] of tech) { if (rx.test(rawTitle)) return label; }
  const topics: [RegExp, string][] = [
    [/\bresume\b.*\b(write|creat|build|improv)/i,'Resume Writing'],
    [/\bcover letter\b/i,'Cover Letter'],[/\bsalary\b.*\bnegotiat/i,'Salary Negotiation'],
    [/\bjob interview/i,'Job Interview Tips'],[/\bbusiness plan\b/i,'Business Plan'],
    [/\bmarketing (strategy|plan|campaign)/i,'Marketing Strategy'],
    [/\bemail.*\b(write|draft|compos)/i,'Email Writing'],[/\bblog.*\b(post|write|creat)/i,'Blog Writing'],
    [/\bstory.*\b(write|creat|generat)/i,'Story Writing'],[/\bpoem\b/i,'Poetry'],
    [/\bessay\b/i,'Essay Writing'],[/\btranslat/i,'Translation'],[/\bgrammar\b/i,'Grammar Help'],
    [/\bweight loss\b/i,'Weight Loss'],[/\bfitness.*plan\b/i,'Fitness Plan'],
    [/\bdiet.*plan\b/i,'Diet Plan'],[/\bmental health\b/i,'Mental Health'],
    [/\bmeditation\b/i,'Meditation'],[/\bcalori/i,'Calorie Tracking'],
    [/\brecipe\b/i,'Recipe Ideas'],[/\bcooking\b/i,'Cooking Tips'],
    [/\btravel.*plan\b/i,'Travel Planning'],[/\bvisa\b/i,'Visa Process'],
    [/\bbudget\b.*\b(plan|creat|manag)/i,'Budget Planning'],[/\binvest/i,'Investment Tips'],
    [/\bstock market\b/i,'Stock Market'],[/\bcryptocurrency\b/i,'Cryptocurrency'],
    [/\bmath\b.*\b(problem|solv|help)/i,'Math Problem'],[/\bcalculus\b/i,'Calculus'],
    [/\balgebra\b/i,'Algebra'],[/\bstatistics\b/i,'Statistics'],[/\bphysics\b/i,'Physics'],
    [/\bchemistry\b/i,'Chemistry'],[/\bbiology\b/i,'Biology'],
    [/\bworld war\b/i,'World War History'],[/\bclimate change\b/i,'Climate Change'],
    [/\bartificial intelligence\b/i,'Artificial Intelligence'],[/\bblockchain\b/i,'Blockchain'],
    [/\bcybersecurity\b/i,'Cybersecurity'],[/\bcloud computing\b/i,'Cloud Computing'],
    [/\baws\b/i,'AWS'],[/\bazure\b/i,'Microsoft Azure'],[/\bintroduction\b/i,'Introduction'],
  ];
  for (const [rx, label] of topics) { if (rx.test(rawTitle)) return label; }
  const acronyms = new Set(['api','ui','ux','ai','ml','sql','css','html','http','tcp','udp','url','jwt','oauth','ci','cd','aws','gcp','llm','nlp','gpu','cpu','ram','ios','pdf','csv','json','xml','rest','ssh']);
  const stopW = new Set(['a','an','the','and','or','but','in','on','at','to','for','of','with','by','from','is','it','its','this','that','i','me','my','we','our','you','your','they','their','be','been','have','has','had','do','does','did','will','would','could','should','may','might','shall']);
  const words = t.split(/\s+/).filter(Boolean);
  const meaningful = words.filter((w, i) => i === 0 || !stopW.has(w.toLowerCase()));
  const result = meaningful.slice(0, 4).map((w) => {
    const lower = w.toLowerCase().replace(/[^a-z0-9]/g, '');
    return acronyms.has(lower) ? lower.toUpperCase() : w.charAt(0).toUpperCase() + w.slice(1).toLowerCase();
  }).join(' ');
  return result || t.charAt(0).toUpperCase() + t.slice(1);
}

// ── Helper: Group Conversations by Date ──────────────────────────
function groupChatsByDate(chatList: any[]) {
  const now = new Date();
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const yesterdayStart = todayStart - 86400000;
  const sevenDaysAgo = todayStart - 6 * 86400000;

  const sortedList = [...chatList].sort((a, b) => getChatTimestamp(b) - getChatTimestamp(a));

  const today: any[] = [];
  const yesterday: any[] = [];
  const last7Days: any[] = [];
  const older: any[] = [];

  sortedList.forEach((c) => {
    const chatTime = getChatTimestamp(c);

    if (isNaN(chatTime) || chatTime === 0) {
      older.push(c);
    } else if (chatTime >= todayStart) {
      today.push(c);
    } else if (chatTime >= yesterdayStart) {
      yesterday.push(c);
    } else if (chatTime >= sevenDaysAgo) {
      last7Days.push(c);
    } else {
      older.push(c);
    }
  });

  return { today, yesterday, last7Days, older };
}

// ─────────────────────────────────────────────────────────────
//  Word count, reading time & section helpers
// ─────────────────────────────────────────────────────────────
function getResponseMeta(content: string) {
  const words    = content.trim().split(/\s+/).filter(Boolean).length;
  const readSecs = Math.ceil(words / 3.5);
  const mins     = Math.floor(readSecs / 60);
  const secs     = readSecs % 60;
  const readTime = mins >= 1 ? `${mins} min read` : `${secs}s read`;
  const sections = (content.match(/^#{1,4}\s/gm) || []).length;
  return { words, readTime, sections, isLong: words > 250 };
}

function decodeHtmlEntities(str: string): string {
  if (!str) return '';
  let current = str;
  let prev = '';
  // Iteratively decode to handle nested/compound escaping (e.g. &amp;amp;amp;#x27; -> ')
  let passes = 0;
  while (current !== prev && current.includes('&') && passes < 10) {
    prev = current;
    current = current
      .replace(/&quot;/gi, '"')
      .replace(/&#x27;/gi, "'")
      .replace(/&#039;/gi, "'")
      .replace(/&#39;/gi, "'")
      .replace(/&lt;/gi, '<')
      .replace(/&gt;/gi, '>')
      .replace(/&amp;/gi, '&');
    passes++;
  }
  return current;
}

function sanitizeAssistantContent(str: string): string {
  if (!str) return '';
  return str
    .replace(/function\s*=>\s*\{[^{}]*"query"[^{}]*\}\s*(?:<\/function>)?/gi, '')
    .replace(/function\s*=>\s*\{.*?\}(?:<\/function>)?/gi, '')
    .replace(/function\s*=>\s*.*?(?:<\/function>|\n|$)/gi, '')
    .replace(/<\/?function\b[^>]*>/gi, '')
    .replace(/<\/?tool_call\b[^>]*>/gi, '')
    .replace(/<\/?search_query\b[^>]*>/gi, '')
    .replace(/<\/?search\b[^>]*>/gi, '')
    .replace(/\[System Context:[^\]]*\]\s*/gi, '')
    .replace(/\[System Context\]\s*/gi, '')
    .trim();
}

function parseUserMessageFiles(content: string, messageAttachedFiles?: Array<{ name: string; size?: number; type?: string }>) {
  let cleanPrompt = decodeHtmlEntities(content || '');
  let refTitle: string | null = null;

  // Strip injected System Context and User Location Context tags
  cleanPrompt = cleanPrompt.replace(/\[System Context:[^\]]*\]\s*/gi, '');
  cleanPrompt = cleanPrompt.replace(/\[System Context\]\s*/gi, '');
  cleanPrompt = cleanPrompt.replace(/\[User Location Context:[^\]]*\]\s*/gi, '');
  cleanPrompt = cleanPrompt.replace(/function\s*=>\s*\{[^{}]*"query"[^{}]*\}\s*(?:<\/function>)?/gi, '');
  cleanPrompt = cleanPrompt.replace(/<\/?function\b[^>]*>/gi, '');
  cleanPrompt = cleanPrompt.replace(/<>?\s*\{[^{}]*"query"[^{}]*\}\s*<\/>?/gi, '');

  // Extract and strip connected reference context block if present
  const refContextMatch = cleanPrompt.match(/\[Connected Reference Context from Chat:\s*"([^"]+)"\][\s\S]*?\[End of Referenced Context\]\s*/i);
  if (refContextMatch) {
    refTitle = refContextMatch[1];
    cleanPrompt = cleanPrompt.replace(refContextMatch[0], '');
  }

  const fileRegex = /\[Attached File:\s*([^\]]+)\]\n```[\s\S]*?```/g;
  const files: { name: string; content: string }[] = [];

  let match;
  while ((match = fileRegex.exec(cleanPrompt)) !== null) {
    const fullBlock = match[0];
    const name = match[1];
    const codeMatch = fullBlock.match(/```\n([\s\S]*?)\n```/);
    const fileContent = codeMatch ? codeMatch[1] : '';
    files.push({ name, content: fileContent });
    cleanPrompt = cleanPrompt.replace(fullBlock, '');
  }

  // BUG-2 FIX: Handle [Uploaded Document: file1.pdf, file2.docx] pattern
  // generated by handleSendMessage when files are attached via the documents API
  const uploadedDocRegex = /\[Uploaded Document:\s*([^\]]+)\]\s*/g;
  let uploadMatch;
  while ((uploadMatch = uploadedDocRegex.exec(cleanPrompt)) !== null) {
    const fullMatch = uploadMatch[0];
    const fileNames = uploadMatch[1].split(',').map((f: string) => f.trim()).filter(Boolean);
    for (const fname of fileNames) {
      if (!files.some(f => f.name === fname)) {
        files.push({ name: fname, content: '(Uploaded to workspace — available in RAG context)' });
      }
    }
    cleanPrompt = cleanPrompt.replace(fullMatch, '');
  }

  // Also include messageAttachedFiles if passed
  if (messageAttachedFiles && Array.isArray(messageAttachedFiles)) {
    for (const af of messageAttachedFiles) {
      if (af.name && !files.some(f => f.name === af.name)) {
        files.push({ name: af.name, content: '(Uploaded to workspace — available in RAG context)' });
      }
    }
  }

  // Strip auto-generated prompt suffixes so default prompts don't leak into the bubble
  const autoPromptPatterns = [
    /^\s*Please review this resume and provide detailed feedback[\s\S]*$/i,
    /^\s*Please read and summarize this document[\s\S]*$/i,
    /^\s*Please analyze this spreadsheet[\s\S]*$/i,
    /^\s*Please review this code[\s\S]*$/i,
    /^\s*Please analyze and summarize the content of this uploaded file[\s\S]*$/i,
    /^\s*Please analyze and summarize the attached document[\s\S]*$/i,
    /^\s*Please review and summarize the uploaded document[\s\S]*$/i,
  ];
  for (const pat of autoPromptPatterns) {
    cleanPrompt = cleanPrompt.replace(pat, '');
  }

  return { prompt: cleanPrompt.trim(), files, refTitle };
}

// ─────────────────────────────────────────────────────────────
//  Markdown code block (lazy-loads syntax highlighter chunk)
// ─────────────────────────────────────────────────────────────
type HighlighterBundle = {
  SyntaxHighlighter: React.ComponentType<any>;
  oneDark: Record<string, React.CSSProperties>;
};
let cachedHighlighter: HighlighterBundle | null = null;
let highlighterPromise: Promise<HighlighterBundle> | null = null;

function loadSyntaxHighlighter(): Promise<HighlighterBundle> {
  if (cachedHighlighter) return Promise.resolve(cachedHighlighter);
  if (!highlighterPromise) {
    highlighterPromise = Promise.all([
      import('react-syntax-highlighter/dist/esm/prism'),
      import('react-syntax-highlighter/dist/esm/styles/prism'),
    ]).then(([prismMod, prismStyles]) => {
      cachedHighlighter = {
        SyntaxHighlighter: prismMod.default,
        oneDark: prismStyles.oneDark,
      };
      return cachedHighlighter;
    });
  }
  return highlighterPromise;
}

function CodeBlock({ language, code }: { language: string; code: string }) {
  const [copied, setCopied] = useState(false);
  const [highlighter, setHighlighter] = useState<HighlighterBundle | null>(cachedHighlighter);
  const lineCount = useMemo(() => code.split('\n').length, [code]);
  const isLong = lineCount > 18;
  const [userToggled, setUserToggled] = useState<boolean | null>(null);

  useEffect(() => {
    if (highlighter) return;
    let active = true;
    loadSyntaxHighlighter()
      .then((bundle) => {
        if (active) setHighlighter(bundle);
      })
      .catch(() => {
        // Fallback plain <pre><code> stays rendered if chunk load fails
      });
    return () => { active = false; };
  }, [highlighter]);

  const isCollapsed = userToggled !== null ? userToggled : isLong;

  const toggleCollapse = useCallback((e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setUserToggled((prev) => (prev !== null ? !prev : !isLong));
  }, [isLong]);

  return (
    <div className={`code-block-wrapper ${isLong && isCollapsed ? 'collapsed' : ''}`}>
      <div className="code-block-header">
        <div className="lang-badge">
          <span className={`lang-dot ${language || 'default'}`} />
          <span>{language || 'text'}</span>
        </div>
        <div className="actions">
          <button
            type="button"
            onClick={() => {
              navigator.clipboard.writeText(code).then(() => {
                setCopied(true);
                setTimeout(() => setCopied(false), 2000);
              });
            }}
            className="flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium text-gray-400 hover:text-white hover:bg-white/10 transition-all cursor-pointer"
            aria-label="Copy code"
          >
            {copied ? <Check className="w-3.5 h-3.5 text-green-400" /> : <Copy className="w-3.5 h-3.5" />}
            <span>{copied ? 'Copied!' : 'Copy'}</span>
          </button>
        </div>
      </div>
      {highlighter ? (
        <highlighter.SyntaxHighlighter
          style={highlighter.oneDark}
          language={language || 'text'}
          PreTag="pre"
          showLineNumbers={lineCount > 4}
          wrapLongLines={false}
          customStyle={{ margin: 0, padding: '1rem', borderRadius: 0, fontSize: '0.85rem', background: '#1e1e1e' }}
          codeTagProps={{ style: { fontFamily: "'JetBrains Mono', Consolas, monospace", color: '#ffffff' } }}
        >
          {code}
        </highlighter.SyntaxHighlighter>
      ) : (
        <pre style={{ margin: 0, padding: '1rem', fontSize: '0.85rem', background: '#1e1e1e', overflowX: 'auto' }}>
          <code style={{ fontFamily: "'JetBrains Mono', Consolas, monospace", color: '#ffffff' }}>{code}</code>
        </pre>
      )}
      {isLong && (
        <button
          type="button"
          onClick={toggleCollapse}
          className="code-block-expand-btn flex items-center justify-center gap-1 cursor-pointer select-none"
        >
          {isCollapsed ? (
            <>
              <ChevronDown className="w-3.5 h-3.5" />
              <span>Expand code block ({lineCount} lines)</span>
            </>
          ) : (
            <>
              <ChevronUp className="w-3.5 h-3.5" />
              <span>Collapse code block</span>
            </>
          )}
        </button>
      )}
    </div>
  );
}

// ─────────────────────────────────────────────────────────────
//  Auto-link bare URLs that are not already wrapped in []()
// ─────────────────────────────────────────────────────────────
function autoLinkBareUrls(text: string): string {
  // Matches http(s):// URLs not already inside []() markdown link syntax
  // Negative lookbehind: not preceded by ]( (already a link target)
  // Negative lookahead: not followed by ) immediately (already a link target)
  return text.replace(
    /(?<![\](])\b(https?:\/\/[^\s<>"'`()[\]{}|\\^]*[^\s<>"'`()[\]{}|\\^.,;:!?])/g,
    (url) => `[${url}](${url})`
  );
}

// ─────────────────────────────────────────────────────────────
//  Mermaid diagram renderer (graceful fallback if not installed)
// ─────────────────────────────────────────────────────────────
function MermaidBlock({ code }: { code: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [svgContent, setSvgContent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const render = async () => {
      try {
        // Dynamic import — requires mermaid package (npm install mermaid)
        const mermaidModule = await import('mermaid');
        const mermaid = mermaidModule.default;
        mermaid.initialize({
          startOnLoad: false,
          theme: 'dark',
          securityLevel: 'loose',
          suppressErrorRendering: true,
        });
        const valid = await mermaid.parse(code, { suppressErrors: true });
        if (!valid) throw new Error('Invalid Mermaid syntax');
        const id = `mermaid-${Math.random().toString(36).slice(2, 9)}`;
        const { svg } = await mermaid.render(id, code);
        if (!cancelled) setSvgContent(svg);
      } catch (renderError) {
        console.warn('[Mermaid] Diagram could not be rendered:', renderError);
        if (!cancelled) setError('parse');
      }
    };
    render();
    return () => { cancelled = true; };
  }, [code]);

  if (error) {
    return (
      <div className="my-3 overflow-hidden rounded-2xl border border-border/80 bg-gradient-to-br from-surface-2 to-surface/80 shadow-[0_12px_36px_rgba(0,0,0,0.16)]">
        <div className="flex items-start gap-3 px-4 py-3.5">
          <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl border border-amber-400/15 bg-amber-400/[0.08] text-amber-300">
            <AlertCircle className="h-4 w-4" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-xs font-semibold text-foreground">Diagram could not render</p>
            <p className="mt-0.5 text-[11px] leading-4 text-foreground-3">The diagram source is still available to inspect.</p>
          </div>
        </div>
        <details className="group border-t border-border/70">
          <summary className="cursor-pointer list-none px-4 py-2.5 text-[11px] font-medium text-foreground-2 transition hover:bg-white/[0.025] [&::-webkit-details-marker]:hidden">
            View diagram source
          </summary>
          <pre className="max-h-72 overflow-auto border-t border-border/60 bg-black/15 px-4 py-3 text-xs leading-5 text-foreground-2 font-mono">{code}</pre>
        </details>
      </div>
    );
  }

  if (!svgContent) {
    return <div className="animate-pulse rounded-xl bg-surface-2 h-40 my-2 border border-border" />;
  }

  return (
    <div
      ref={ref}
      className="mermaid-diagram overflow-x-auto p-4 bg-surface-2 rounded-xl border border-border my-2"
      dangerouslySetInnerHTML={{ __html: svgContent }}
    />
  );
}

// ─────────────────────────────────────────────────────────────
//  Authenticated Artifact Download Helper
// ─────────────────────────────────────────────────────────────
async function downloadAuthenticatedArtifact(rawHref: string, fallbackFilename?: string): Promise<void> {
  const match = rawHref.match(/\/artifacts\/([^/?#]+)\/download/i);
  if (!match) return;
  const artifactId = match[1];
  const token = useAuthStore.getState().token;
  const response = await fetch(`${BASE_URL}/artifacts/${artifactId}/download`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    credentials: 'include',
  });
  if (!response.ok) {
    throw new Error(`Download failed (HTTP ${response.status})`);
  }
  const cd = response.headers.get('content-disposition') || '';
  const fnMatch = cd.match(/filename="?([^";]+)"?/i);
  const filename = fnMatch?.[1] || fallbackFilename || `artifact_${artifactId}`;
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ─────────────────────────────────────────────────────────────
//  Base Markdown renderer — full component override
// ─────────────────────────────────────────────────────────────
function MarkdownContent({ content, isStreaming }: { content: string; isStreaming?: boolean }) {
  const markdownComponents = useMemo(() => ({
    // Inline & block code
    code({ className, children, ...props }: any) {
      const match = /language-(\w+)/.exec(className || '');
      if (!match) {
        return (
          <code className="prose-chat-inline-code" {...props}>
            {children}
          </code>
        );
      }
      // Mermaid diagram rendering
      if (match[1] === 'mermaid') {
        return <MermaidBlock code={String(children).replace(/\n$/, '')} />;
      }
      return <CodeBlock language={match[1]} code={String(children).replace(/\n$/, '')} />;
    },
    // Tables — wrap in scrollable container
    table({ children }: any) {
      return (
        <div className="table-wrapper">
          <table>{children}</table>
        </div>
      );
    },
    thead({ children }: any) { return <thead>{children}</thead>; },
    tbody({ children }: any) { return <tbody>{children}</tbody>; },
    tr({ children }: any)   { return <tr>{children}</tr>; },
    th({ children, style }: any) {
      return <th style={style}>{children}</th>;
    },
    td({ children, style }: any) {
      return <td style={style}>{children}</td>;
    },
    // Headings
    h1({ children }: any) { return <h1>{children}</h1>; },
    h2({ children }: any) { return <h2>{children}</h2>; },
    h3({ children }: any) { return <h3>{children}</h3>; },
    h4({ children }: any) { return <h4>{children}</h4>; },
    h5({ children }: any) { return <h5>{children}</h5>; },
    h6({ children }: any) { return <h6>{children}</h6>; },
    // Paragraph
    p({ children }: any) { return <p>{children}</p>; },
    // Horizontal rule
    hr() { return <hr />; },
    // Blockquote
    blockquote({ children }: any) { return <blockquote>{children}</blockquote>; },
    // Links — intercept backend artifact downloads with auth headers, open external links in new tab
    a({ href, children }: any) {
      const artifactMatch = typeof href === 'string'
        ? href.match(/\/artifacts\/([^/?#]+)\/download/i)
        : null;
      if (artifactMatch) {
        const resolvedHref = `${BASE_URL}/artifacts/${artifactMatch[1]}/download`;
        const linkLabel = typeof children === 'string'
          ? children
          : Array.isArray(children)
            ? children.map((c) => (typeof c === 'string' ? c : '')).join('').trim()
            : undefined;
        return (
          <a
            href={resolvedHref}
            onClick={(e) => {
              e.preventDefault();
              downloadAuthenticatedArtifact(resolvedHref, linkLabel).catch((err) => {
                alert(err?.message || 'Failed to download generated file');
              });
            }}
            className="prose-chat-link"
          >
            {children}
            <Download className="prose-chat-link-icon" aria-hidden />
          </a>
        );
      }
      const isExternal = href?.startsWith('http');
      return (
        <a
          href={href}
          target={isExternal ? '_blank' : undefined}
          rel={isExternal ? 'noopener noreferrer' : undefined}
          className="prose-chat-link"
        >
          {children}
          {isExternal && <ExternalLink className="prose-chat-link-icon" aria-hidden />}
        </a>
      );
    },
    // Images
    img({ src, alt }: any) {
      return <img src={src} alt={alt} loading="lazy" />;
    },
    // Lists
    ul({ children }: any) { return <ul>{children}</ul>; },
    ol({ children }: any) { return <ol>{children}</ol>; },
    li({ children }: any) { return <li>{children}</li>; },
    // Strong / em
    strong({ children }: any) { return <strong>{children}</strong>; },
    em({ children }: any) { return <em>{children}</em>; },
  }), []);

  // Pre-process: convert bare URLs in text to markdown links so ReactMarkdown renders them as <a>
  const processedContent = useMemo(() => autoLinkBareUrls(content), [content]);

  return (
    <div className={`prose-chat ${isStreaming ? 'streaming-cursor' : ''}`}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[rehypeKatex]}
        components={markdownComponents}
      >
        {processedContent}
      </ReactMarkdown>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────
//  Citation-aware content renderer
// ─────────────────────────────────────────────────────────────
function CitedContent({
  content, sources, isStreaming,
}: { content: string; sources?: SourceDocument[]; isStreaming?: boolean }) {
  const [activeSource, setActiveSource] = useState<number | null>(null);

  const sourcesIdx = content.indexOf('\n## Sources');
  const mainContent = sourcesIdx !== -1 ? content.slice(0, sourcesIdx) : content;

  return (
    <div>
      <MarkdownContent content={mainContent} isStreaming={isStreaming} />

      {sources && sources.length > 0 && (() => {
        // Separate web sources (have a real URL) from local document sources
        const webSources    = sources.filter((s) => s.url && s.url.startsWith('http'));
        const docSources    = sources.filter((s) => !s.url || !s.url.startsWith('http'));

        // Group doc sources by filename (dedup chunks from same file)
        const groupedDocs: { filename: string; indices: number[]; chunks: SourceDocument[] }[] = [];
        docSources.forEach((src) => {
          const fn = src.filename || 'Source Document';
          const existing = groupedDocs.find((g) => g.filename === fn);
          if (existing) {
            existing.indices.push(src.index);
            existing.chunks.push(src);
          } else {
            groupedDocs.push({ filename: fn, indices: [src.index], chunks: [src] });
          }
        });

        // Group web sources by sub_question so compound-query answers are clearly labelled
        const webBySubQ: Map<string, SourceDocument[]> = new Map();
        webSources.forEach((src) => {
          const key = src.sub_question || '';
          if (!webBySubQ.has(key)) webBySubQ.set(key, []);
          webBySubQ.get(key)!.push(src);
        });

        // Only show "For: <sub-question>" labels for genuine compound queries
        // that produced 2+ distinct sub-question groups. Single entity searches
        // should not show any group label even if sub_question is non-empty.
        const showSubQLabels = webBySubQ.size >= 2;

        return (
          <div className="mt-4 pt-3 border-t border-border space-y-3">
            <p className="text-[9px] font-bold uppercase tracking-widest text-foreground-3 flex items-center gap-1">
              <BookOpen className="w-3 h-3" /> Sources
            </p>

            {/* ── Web Sources: clickable link chips ────────────────── */}
            {webSources.length > 0 && (
              <div className="space-y-2">
                {/* Per sub-question group label (only shown for compound queries) */}
                {Array.from(webBySubQ.entries()).map(([subQ, srcs], qIdx) => (
                  <div key={qIdx} className="space-y-1.5">
                    {showSubQLabels && subQ && (
                      <p className="text-[9px] font-semibold text-foreground-3 uppercase tracking-widest pl-0.5">
                        For: <span className="text-foreground normal-case font-normal">{subQ}</span>
                      </p>
                    )}
                    <div className="flex flex-wrap gap-1.5">
                      {srcs.map((src) => {
                        let domain = '';
                        try {
                          domain = new URL(src.url!).hostname.replace('www.', '');
                        } catch {
                          // Keep the source link usable even if its URL cannot be parsed for a label.
                        }
                        return (
                          <a
                            key={src.index}
                            href={src.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            title={src.filename || src.url}
                            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[10px] font-semibold border transition-all bg-surface-2 border-border text-foreground-3 hover:text-foreground hover:border-accent/40 hover:bg-accent/10 group"
                          >
                            {/* Globe icon */}
                            <Globe className="w-2.5 h-2.5 text-accent/70 flex-shrink-0 group-hover:text-accent transition-colors" />
                            <span>[{src.index}]</span>
                            <span className="max-w-[140px] truncate">{domain || src.filename}</span>
                            {/* External link indicator */}
                            <ExternalLink className="w-2 h-2 opacity-40 flex-shrink-0 group-hover:opacity-80 transition-opacity" />
                          </a>
                        );
                      })}
                    </div>
                  </div>
                ))}
              </div>
            )}

            {/* ── Doc Sources: expandable button chips ─────────────── */}
            {groupedDocs.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {groupedDocs.map((grp, gIdx) => {
                  const isSelected = grp.chunks.some((c) => c.index === activeSource);
                  const countBadge = grp.chunks.length > 1 ? ` (${grp.chunks.length} chunks)` : '';
                  return (
                    <button
                      key={grp.filename + gIdx}
                      onClick={() => setActiveSource(isSelected ? null : grp.chunks[0].index)}
                      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[10px] font-semibold border transition-all ${
                        isSelected
                          ? 'bg-accent/20 border-accent/40 text-accent'
                          : 'bg-surface-2 border-border text-foreground-3 hover:text-foreground hover:border-accent/30'
                      }`}
                    >
                      <FileText className="w-2.5 h-2.5 flex-shrink-0" />
                      [{grp.indices.join(', ')}] {grp.filename}{countBadge}
                    </button>
                  );
                })}
              </div>
            )}

            {/* ── Expanded doc chunk preview ────────────────────────── */}
            {activeSource !== null && (() => {
              const src = docSources.find((s) => s.index === activeSource);
              return src ? (
                <div className="p-3 rounded-xl bg-surface-2 border border-border-2 space-y-1.5 animate-slide-up">
                  <p className="text-[10px] font-semibold text-foreground">{src.filename}</p>
                  {src.distance != null && (
                     <p className="text-[9px] text-foreground-3 font-mono">similarity distance: {Number(src.distance).toFixed(4)}</p>
                  )}
                  <p className="text-[10px] text-foreground-3 font-mono whitespace-pre-wrap break-all border-l-2 border-border pl-2.5 max-h-32 overflow-y-auto">
                    {src.content?.slice(0, 600)}{src.content?.length > 600 ? '…' : ''}
                  </p>
                </div>
              ) : null;
            })()}
          </div>
        );
      })()}
    </div>
  );
}

// ─────────────────────────────────────────────────────────────
//  Typing indicator — dynamic multi-stage process pipeline
// ─────────────────────────────────────────────────────────────
interface TypingIndicatorProps {
  userPrompt?: string;
  hasFiles?: boolean;
  serverStep?: string;
  routing?: {
    intent: string;
    next_step: string;
    reason: string;
    is_private_doc_query?: boolean;
  } | null;
}

function humanizeRoutingLabel(value: string) {
  return value
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function TypingIndicator({ hasFiles, serverStep, routing }: TypingIndicatorProps) {
  // Build dynamic process steps strictly from backend SSE serverStep events
  const steps = useMemo(() => {
    if (serverStep) {
      return [{ label: serverStep, icon: Sparkles }];
    }

    if (hasFiles) {
      return [
        { label: 'Processing attached documents...', icon: FileText },
        { label: 'Synthesizing response...', icon: Sparkles },
      ];
    }

    return [
      { label: 'Processing request with AI Agent...', icon: Sparkles },
    ];
  }, [hasFiles, serverStep]);

  const [currentStepIdx, setCurrentStepIdx] = useState(0);

  useEffect(() => {
    if (serverStep) return;
    const timer = setInterval(() => {
      setCurrentStepIdx((prev) => (prev < steps.length - 1 ? prev + 1 : prev));
    }, 1600);
    return () => clearInterval(timer);
  }, [steps, serverStep]);

  const activeStep = steps[currentStepIdx] || steps[0];
  const StepIcon = activeStep.icon || Sparkles;

  return (
    <div className="flex flex-col items-start gap-1.5 px-1 py-1">
      <div className="inline-flex items-center gap-2">
        {/* Pulsing step icon */}
        <StepIcon className="w-3.5 h-3.5 text-[#BDBDBD] animate-pulse flex-shrink-0" />

        {/* Process label with shimmer text effect */}
        <div className="flex items-center gap-2 min-w-0">
          <span
            key={activeStep.label}
            className="text-xs font-medium tracking-wide animate-fadeIn"
            style={{
              background: 'linear-gradient(90deg, hsl(var(--foreground-3)) 0%, hsl(var(--foreground)) 40%, hsl(var(--foreground-3)) 80%)',
              backgroundSize: '200% auto',
              WebkitBackgroundClip: 'text',
              WebkitTextFillColor: 'transparent',
              backgroundClip: 'text',
              animation: 'thinking-shimmer 2.5s linear infinite',
            }}
          >
            {activeStep.label}
          </span>
        </div>

        {/* Step counter pill */}
        {!serverStep && steps.length > 1 && (
          <span className="text-[10px] font-mono font-medium text-[#888888] ml-0.5 opacity-80">
            ({currentStepIdx + 1}/{steps.length})
          </span>
        )}
      </div>

      {routing && (
        <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[10px] leading-relaxed text-foreground-3 animate-fadeIn">
          <span className="rounded bg-accent/10 px-1.5 py-0.5 font-semibold text-accent">
            Intent: {humanizeRoutingLabel(routing.intent)}
          </span>
          <span aria-hidden="true">→</span>
          <span className="rounded bg-surface-3 px-1.5 py-0.5 font-medium text-foreground-2">
            {humanizeRoutingLabel(routing.next_step)}
          </span>
          {routing.is_private_doc_query && (
            <span className="rounded bg-blue-500/10 px-1.5 py-0.5 font-medium text-blue-400">Private docs</span>
          )}
          <span className="basis-full text-[9px] text-foreground-3">{routing.reason}</span>
        </div>
      )}
    </div>
  );
}

// ─────────────────────────────────────────────────────────────
//  Action button
// ─────────────────────────────────────────────────────────────
function ActionBtn({
  icon: Icon, label, onClick, active, danger, showLabel,
}: { icon: React.ElementType; label: string; onClick?: () => void; active?: boolean; danger?: boolean; showLabel?: boolean }) {
  return (
    <Tooltip content={!showLabel ? label : undefined} side="top">
      <button
        onClick={onClick} aria-label={label}
        className={`px-2 py-1 rounded-lg transition-colors text-[11px] font-medium flex items-center gap-1.5 ${
          danger  ? 'text-[#BDBDBD] hover:text-red-400 hover:bg-red-500/10' :
          active  ? 'text-[#F2F2F2] bg-[#2a2a2a]' :
                    'text-[#BDBDBD] hover:text-[#F2F2F2] hover:bg-[#2a2a2a]'}`}
      >
        <Icon className="w-3.5 h-3.5" />
        {showLabel && <span className="text-[10px] font-semibold">{label}</span>}
      </button>
    </Tooltip>
  );
}

// ─────────────────────────────────────────────────────────────
//  Time-aware greeting
// ─────────────────────────────────────────────────────────────
function getTimeGreeting(name: string) {
  const displayName = name ? name : '';
  const nameSuffix = displayName ? `, ${displayName}` : '';
  const options = [
    `How can I help${nameSuffix}?`,
    `Good to see you${nameSuffix}.`,
    `How can I help today${nameSuffix}?`,
  ];
  const seed = new Date().getHours() % options.length;
  return options[seed];
}

// ─────────────────────────────────────────────────────────────
//  Error card — sleek, minimal, professional error & notice presentation
// ─────────────────────────────────────────────────────────────
function parseErrorFromContent(content: string): { clean: string; error: string | null } {
  if (!content) return { clean: '', error: null };
  const trimmed = content.trim();

  // If the entire message is an error/service notice from backend:
  if (
    trimmed.startsWith('⚠️') ||
    trimmed.startsWith('> ⚠️') ||
    trimmed.startsWith('*[Error:') ||
    trimmed.startsWith('[Error:') ||
    trimmed.includes('Service Temporarily Busy') ||
    trimmed.includes('Provider Unavailable') ||
    trimmed.includes('API Key Required') ||
    (trimmed.includes('API Rate Limit') && trimmed.includes('reached their API capacity'))
  ) {
    const cleanError = trimmed.replace(/^>\s*/, '');
    return { clean: '', error: cleanError };
  }

  // Match bracketed error lines appended by the streaming handler
  const lines = content.split('\n');
  const errLines: string[] = [];
  const cleanLines: string[] = [];
  for (const line of lines) {
    const m = line.trim().match(/^\*\[(.+?)\]\*$/);
    if (m) errLines.push(m[1]);
    else cleanLines.push(line);
  }
  const clean = cleanLines.join('\n').trim();
  const error = errLines.length ? errLines.join('\n') : null;
  return { clean, error };
}

function SleekErrorCard({
  error,
  onRetry,
  onOpenSettings,
}: {
  error: string;
  onRetry?: () => void;
  onOpenSettings?: () => void;
}) {
  // Extract clean heading from markdown if present (e.g. ⚠️ **Service Temporarily Busy**)
  const cleanTitleMatch = error.match(/^(?:⚠️\s*)?\*\*([^*]+)\*\*/m);
  const title = cleanTitleMatch ? cleanTitleMatch[1].trim() : 'Service Notice';

  let body = error;
  if (cleanTitleMatch) {
    body = body.replace(cleanTitleMatch[0], '').trim();
  }
  body = body.replace(/^\[Error:\s*/i, '').replace(/\]$/, '').trim();

  return (
    <div className="my-2.5 p-4 rounded-xl bg-surface-2/90 border border-border/80 text-foreground text-xs shadow-sm space-y-3 max-w-xl transition-all animate-fade-in">
      <div className="flex items-center justify-between gap-3 border-b border-border/40 pb-2.5">
        <div className="flex items-center gap-2 font-medium">
          <AlertCircle className="w-4 h-4 text-amber-400 flex-shrink-0" />
          <span className="text-xs font-semibold text-foreground tracking-tight">{title}</span>
        </div>
        <div className="flex items-center gap-1.5 flex-shrink-0">
          {onRetry && (
            <button
              onClick={onRetry}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-[11px] font-medium bg-surface-3 hover:bg-surface-1 border border-border/80 text-foreground-2 hover:text-foreground transition-colors"
            >
              <RefreshCw className="w-3 h-3" />
              <span>Retry</span>
            </button>
          )}
          {onOpenSettings && (
            <button
              onClick={onOpenSettings}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-[11px] font-medium bg-surface-3 hover:bg-surface-1 border border-border/80 text-foreground-2 hover:text-foreground transition-colors"
            >
              <Settings className="w-3 h-3" />
              <span>Settings</span>
            </button>
          )}
        </div>
      </div>

      <div className="text-foreground-2 text-xs leading-relaxed space-y-2">
        <ReactMarkdown
          components={{
            p: ({ children }) => <p className="leading-relaxed mb-1.5 last:mb-0">{children}</p>,
            ul: ({ children }) => <ul className="space-y-1.5 my-1.5 pl-3 list-disc text-foreground-2">{children}</ul>,
            li: ({ children }) => <li className="leading-snug">{children}</li>,
            strong: ({ children }) => <strong className="font-semibold text-foreground">{children}</strong>,
            code: ({ children }) => (
              <code className="px-1.5 py-0.5 rounded bg-surface-3 text-[11px] font-mono text-foreground-2 border border-border/50">
                {children}
              </code>
            ),
          }}
        >
          {body}
        </ReactMarkdown>
      </div>
    </div>
  );
}

function resolveProvider(modelId: string): string {
  const m = modelId.toLowerCase();
  if (m.includes('deepseek') && !m.includes('distill') && !m.includes('llama')) return 'deepseek';
  return ProviderKeyManager.resolveProvider(modelId);
}

function formatShortTitle(text: string): string {
  if (!text || !text.trim()) return 'New Chat';
  let clean = text.trim();
  if (clean.includes('[Attached File:')) {
    clean = clean.split('[Attached File:')[0].trim();
  }
  // BUG-4 FIX: Also strip [Uploaded Document: ...] prefix from auto-generated titles
  if (clean.includes('[Uploaded Document:')) {
    clean = clean.replace(/\[Uploaded Document:\s*[^\]]*\]\s*/g, '').trim();
  }
  // Strip auto-generated analyze prompt
  clean = clean.replace(/^Please analyze and summarize the attached document content\.\s*/i, '').trim();
  if (!clean) return 'Document Analysis';
  const firstLine = clean.split('\n')[0] || clean;
  const stripped = firstLine
    .replace(/^(can you|please|help me|how to|write|create|explain|tell me|what is|who is|show me)\s+/i, '')
    .replace(/[?.,!"':;]+$/, '')
    .trim();
  const words = (stripped || firstLine).split(/\s+/).slice(0, 5);
  const result = words.join(' ');
  return result.length > 35 ? result.slice(0, 35) + '…' : result || 'New Chat';
}



const CURATED_MODELS = [
  // Google Gemini — current models (Oct 2026)
  { id: 'gemini-3.8-flash',      name: 'Gemini 3.8 Flash',      provider: 'Google Gemini', apiProvider: 'google', icon: Sparkles, badge: 'Recommended',   desc: 'Stable multimodal model for production' },
  { id: 'gemini-3.6-flash',      name: 'Gemini 3.6 Flash',      provider: 'Google Gemini', apiProvider: 'google', icon: Cpu,      badge: 'Fast',          desc: 'Stable fast fallback model' },
  { id: 'gemini-3.5-flash-lite', name: 'Gemini 3.5 Flash-Lite', provider: 'Google Gemini', apiProvider: 'google', icon: Cpu,      badge: 'Lowest cost',   desc: 'High-throughput lightweight model' },
  // Groq production models (Oct 2026)
  { id: 'openai/gpt-oss-20b',    name: 'GPT-OSS 20B (Groq)',    provider: 'Groq', apiProvider: 'groq', icon: Cpu, badge: 'Fast', desc: 'Fast production model with tool support' },
  { id: 'openai/gpt-oss-120b',   name: 'GPT-OSS 120B (Groq)',   provider: 'Groq', apiProvider: 'groq', icon: Cpu, badge: 'Powerful', desc: 'High-capability production model with tool support' },
  // OpenAI — exposed when a server or user OpenAI key is verified. Without
  // this entry a valid OpenAI-only installation leaves the chat locked.
  { id: 'gpt-4o-mini',           name: 'GPT-4o mini',           provider: 'OpenAI',        apiProvider: 'openai', icon: Sparkles, badge: 'Reliable',     desc: 'Fast general-purpose model with document support' },
];

const EMPTY_MODEL = { id: '', name: 'No Models', provider: 'None', icon: Cpu, desc: 'Please add keys in Settings' };

// ─────────────────────────────────────────────────────────────
//  Main ChatPage
// ─────────────────────────────────────────────────────────────
export default function ChatPage() {
  const { chatId: urlChatId } = useParams<{ chatId?: string }>();

  const chats = useChatStore((s) => s.chats);
  const activeChatId = useChatStore((s) => s.activeChatId);
  const messages = useChatStore((s) => s.messages);
  const activeModel = useChatStore((s) => s.activeModel);
  const isStreaming = useChatStore((s) => s.isStreaming);
  const providers = useChatStore((s) => s.providers);
  const loadingKeys = useChatStore((s) => s.keysLoading);

  const setChats = useChatStore((s) => s.setChats);
  const setActiveChatId = useChatStore((s) => s.setActiveChatId);
  const setMessages = useChatStore((s) => s.setMessages);
  const setMessagesForChat = useChatStore((s) => s.setMessagesForChat);
  const hasCachedMessages = useChatStore((s) => s.hasCachedMessages);
  const setActiveModel = useChatStore((s) => s.setActiveModel);
  const setIsStreaming = useChatStore((s) => s.setIsStreaming);
  const addChat = useChatStore((s) => s.addChat);
  const removeChat = useChatStore((s) => s.removeChat);
  const updateChat = useChatStore((s) => s.updateChat);
  const addMessage = useChatStore((s) => s.addMessage);
  const updateMessage = useChatStore((s) => s.updateMessage);
  const setProviders = useChatStore((s) => s.setProviders);
  const setKeysLoading = useChatStore((s) => s.setKeysLoading);

  const { developerMode, toggleDeveloperMode, language } = useUIStore();
  const { token, user } = useAuthStore();
  const firstName = user?.full_name?.trim().split(/\s+/)[0] || user?.email?.split('@')[0] || '';
  const greeting   = getTimeGreeting(firstName);
  const userInitial = user?.full_name
    ? user.full_name.charAt(0).toUpperCase()
    : user?.email?.charAt(0)?.toUpperCase() ?? 'U';

  // ── Multi-Agent Mission Mode ────────────────────────────────────────────────
  const [missionModeEnabled, setMissionModeEnabled] = useState(false);
  const {
    mission,
    startMission,
    handleApprove: handleMissionApprove,
    handleReject: handleMissionReject,
    reset: resetMission,
    isActive: isMissionActive,
  } = useMission();


  const validateChatRequest = useCallback((modelId: string, providerId: string): string | null => {
    ProviderKeyManager.refresh();
    if (!token) {
      return 'Authentication failed - Invalid or missing user token. Please log in again.';
    }
    const supportedProviders = ['google', 'openai', 'anthropic', 'deepseek', 'groq', 'openrouter', 'glm', 'alibaba'];
    if (!supportedProviders.includes(providerId)) {
      return `Invalid model provider - The resolved provider "${providerId}" is not supported.`;
    }
    const matchingProv = providers.find((p) => p.id === providerId);
    const serverModelAvailable = Boolean(
      matchingProv?.serverConfigured && matchingProv.serverModels?.includes(modelId)
    );
    if (!matchingProv || matchingProv.status !== 'VERIFIED') {
      if (!ProviderKeyManager.hasKey(providerId) && !serverModelAvailable) {
        return `Authentication failed - Missing or unconfigured API key for provider ${providerId.toUpperCase()}. Update it in Settings.`;
      }
    }
    const hasLocal = ProviderKeyManager.hasKey(providerId);
    const backendSaved = matchingProv?.saved;
    if (!hasLocal && !backendSaved && !serverModelAvailable) {
      return `Authentication failed - Missing or empty API key for provider ${providerId.toUpperCase()}. Update it in Settings.`;
    }
    // ── Real-time provider/model validation using live API data ──────────────
    // If the provider has a live model list fetched from the API, verify the
    // selected model actually belongs there. Skip keyword-matching entirely —
    // models like "deep-research-max-preview-04-2026" have no provider keywords.
    if (matchingProv && matchingProv.availableModels && matchingProv.availableModels.length > 0) {
      if (!matchingProv.availableModels.includes(modelId)) {
        // Model not in provider's live list — check all other verified providers
        const ownerProv = providers.find(
          (p) => (p.status === 'VERIFIED' && p.availableModels.includes(modelId))
            || (p.serverConfigured && Boolean(p.serverModels?.includes(modelId)))
        );
        if (ownerProv && ownerProv.id !== providerId) {
          return `Provider mismatch - Model "${modelId}" belongs to provider ${ownerProv.id.toUpperCase()}, not ${providerId.toUpperCase()}. Please select the correct provider.`;
        }
        // Model not found in any provider — could be a custom/new model, allow it through
      }
    }
    return null;
  }, [token, providers]);

  // ── Toast notification system ─────────────────────────────────
  const { toasts, addToast, removeToast } = useToast();

  // Remote MCP actions are never auto-executed.  The backend emits a durable
  // one-time approval ID; this native confirmation is the user gesture that
  // permits the separate authenticated approval request.
  const handleToolApproval = useCallback(async (approval: any) => {
    if (!approval?.id || !token) return;
    const details = JSON.stringify(approval.arguments || {}, null, 2);
    const approved = window.confirm(
      `Approve external action "${approval.tool_name}" on ${approval.server_name || 'a connected MCP server'}?\n\nArguments:\n${details}\n\nThis external request has not yet been sent. Approving it will invoke the connected service.`
    );
    const endpoint = approved ? 'approve' : 'reject';
    try {
      const response = await fetch(`${BASE_URL}/tool-approvals/${approval.id}/${endpoint}`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.detail || `HTTP ${response.status}`);
      addToast(
        approved
          ? `External action completed: ${String(payload.result || '').slice(0, 160)}`
          : 'External action rejected. No change was made.',
        approved ? 'success' : 'info',
      );
    } catch (error: any) {
      addToast(`Could not process action confirmation: ${error?.message || 'unknown error'}`, 'error');
    }
  }, [token, addToast]);

  // ── Core UI state ────────────────────────────────────────────
  const [convoOpen, setConvoOpen]                 = useState(true);
  const [mobileNavOpen, setMobileNavOpen]         = useState(false);
  const [showUserMenu, setShowUserMenu]           = useState(false);
  const [searchQuery, setSearchQuery]             = useState('');
  const [copiedMsgId, setCopiedMsgId]             = useState<string | null>(null);
  const [showScrollBtn, setShowScrollBtn]         = useState(false);
  const [selectedMessageId, setSelectedMessageId] = useState<string | null>(null);
  const [activeHudTab, setActiveHudTab]           = useState<'flow' | 'context' | 'logs'>('flow');
  const [activeRowMenuId, setActiveRowMenuId]     = useState<string | null>(null);
  const [renamingId, setRenamingId]               = useState<string | null>(null);
  const [renameValue, setRenameValue]             = useState('');
  const [editingMsgId, setEditingMsgId]           = useState<string | null>(null);
  const [selectedUserFile, setSelectedUserFile]   = useState<{ name: string; content: string } | null>(null);
  const [selectedLightboxImage, setSelectedLightboxImage] = useState<string | null>(null);
  const [editValue, setEditValue]                 = useState('');
  const [editImages, setEditImages]               = useState<{ id: string; base64: string; mimeType: string; previewUrl: string }[]>([]);
  const [connectedChat, setConnectedChat]         = useState<{ id: string; title: string } | null>(null);
  const editTextareaRef                           = useRef<HTMLTextAreaElement>(null);
  const editFileInputRef                          = useRef<HTMLInputElement>(null);
  const chatInputRef                              = useRef<ChatInputHandle>(null);
  // Guard: prevent concurrent new-chat creation
  const creatingChatRef                        = useRef(false);
  const skipFetchRef                           = useRef(false);
  // ── Messages loading — prevents empty-state flash when switching chats
  const [messagesLoading, setMessagesLoading]  = useState(false);
  const [historyError, setHistoryError]        = useState<string | null>(null);
  const [historyRetryCount, setHistoryRetryCount] = useState(0);
  // ── Questions Nav panel ──────────────────────────────────────
  const [questionsPopupOpen, setQuestionsPopupOpen] = useState(false);
  const popupLeaveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [highlightedMsgId, setHighlightedMsgId] = useState<string | null>(null);
  // ── Per-chat document list ────────────────────────────────────
  const [chatDocuments, setChatDocuments]       = useState<any[]>([]);
  // ── Server-driven process step tracking ───────────────────────
  const [currentServerStep, setCurrentServerStep] = useState<string | null>(null);
  const [currentRouting, setCurrentRouting] = useState<{
    intent: string;
    next_step: string;
    reason: string;
    is_private_doc_query?: boolean;
  } | null>(null);

  // ── Modals & Overlays ────────────────────────────────────────
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [globalSearchOpen, setGlobalSearchOpen] = useState(false);

  // ── Pinned & Favorite Chats (Local Persistence) ──────────────
  const [pinnedChats, setPinnedChats] = useState<string[]>(() => {
    try { return JSON.parse(localStorage.getItem('omni_pinned_chats') || '[]'); } catch { return []; }
  });
  const [favoriteChats, setFavoriteChats] = useState<string[]>(() => {
    try { return JSON.parse(localStorage.getItem('omni_favorite_chats') || '[]'); } catch { return []; }
  });

  // ── DevHUD Resizing ──────────────────────────────────────────
  const [hudWidth, setHudWidth] = useState(380);
  const [hudMinimized, setHudMinimized] = useState(false);
  const isResizingRef = useRef(false);

  // ── Share & Export state ─────────────────────────────────────
  const [copiedShareLink, setCopiedShareLink] = useState(false);
  const [shareModalOpen, setShareModalOpen]       = useState(false);
  const [shareModalContent, setShareModalContent] = useState('');
  const [sourcesDrawerOpen, setSourcesDrawerOpen] = useState(false);
  const [sourcesDrawerItems, setSourcesDrawerItems] = useState<SourceItem[]>([]);
  const [sourcesActivity, setSourcesActivity]     = useState<ActivityTrace>({});

  // ── Canvas / Edit panel ──────────────────────────────────────
  const [canvasOpen, setCanvasOpen]           = useState(false);
  const [canvasContent, setCanvasContent]     = useState('');
  const [canvasMsgId, setCanvasMsgId]         = useState<string | null>(null);

  const openCanvas = useCallback((msgId: string, content: string) => {
    setCanvasMsgId(msgId);
    setCanvasContent(content);
    setCanvasOpen(true);
  }, []);

  const handleCanvasApply = useCallback((msgId: string, newContent: string) => {
    updateMessage(msgId, { content: newContent });
    setCanvasOpen(false);
    setCanvasMsgId(null);
  }, [updateMessage]);

  // ── Search Strategy ───────────────────────────────────────────
  const SEARCH_STRATEGIES = [
    { id: 'auto',          label: 'Auto',           icon: '✨', desc: 'AI selects optimal retrieval strategy' },
    { id: 'web',           label: 'Web Search',     icon: '🌐', desc: 'Live web search via Tavily & SerpAPI' },
    { id: 'kb',            label: 'Knowledge Base', icon: '📚', desc: 'Search uploaded documents (RAG)' },
    { id: 'cache',         label: 'Fast Cache',     icon: '⚡', desc: 'Direct response avoiding heavy live retrieval' },
    { id: 'deep_research', label: 'Deep Research',  icon: '🔬', desc: 'Multi-step agentic planning & deep search' },
    { id: 'hybrid',        label: 'Hybrid Mode',    icon: '🔀', desc: 'Combine web search + Knowledge Base docs' },
  ] as const;

  const [searchMode, setSearchMode] = useState<'auto' | 'web' | 'kb' | 'cache' | 'deep_research' | 'hybrid'>('auto');
  const [searchDropdownOpen, setSearchDropdownOpen] = useState(false);
  const currentSearchModeObj = SEARCH_STRATEGIES.find((s) => s.id === searchMode) || SEARCH_STRATEGIES[0];

  // ── More Dropdowns & Archiving ───────────────────────────────
  const [menuOpen, setMenuOpen]               = useState(false);
  const [modelDropdownOpen, setModelDropdownOpen] = useState(false);
  const [modelSearchQuery, setModelSearchQuery]   = useState('');
  const [archivedChats, setArchivedChats]     = useState<string[]>(() => {
    try { return JSON.parse(localStorage.getItem('omni_archived_chats') || '[]'); } catch { return []; }
  });
  const [filesModalOpen, setFilesModalOpen]   = useState(false);
  // Message element refs for jump-to-question
  const messageRefs = useRef<Record<string, HTMLDivElement | null>>({});

  // ── Refs ─────────────────────────────────────────────────────
  const messagesEndRef    = useRef<HTMLDivElement>(null);
  const chatScrollRef     = useRef<HTMLDivElement>(null);
  const abortControllerRef = useRef<AbortController | null>(null);
  // F-H6 FIX: Track syncFromDb timer IDs so they can be cleared on unmount
  const syncTimerIdsRef = useRef<ReturnType<typeof setTimeout>[]>([]);

  const navigate = useNavigate();



  // Show curated models for verified user keys and the exact deployment models
  // advertised by the server. Server key material never reaches the browser.
  const models = useMemo(() => {
    const verifiedProviderSet = new Set(
      providers.filter((p) => p.status === 'VERIFIED').map((p) => p.id)
    );
    const serverModelSet = new Set(
      providers.flatMap((provider) => provider.serverConfigured ? (provider.serverModels || []) : [])
    );
    const curated = CURATED_MODELS.filter((model) =>
      verifiedProviderSet.has(model.apiProvider) || serverModelSet.has(model.id)
    );
    const knownIds = new Set(CURATED_MODELS.map((model) => model.id));
    const providerLabels: Record<string, string> = {
      google: 'Google Gemini', openai: 'OpenAI', groq: 'Groq', openrouter: 'OpenRouter',
    };
    const serverSpecific = providers.flatMap((provider) => {
      if (!provider.serverConfigured) return [];
      return (provider.serverModels || [])
        .filter((modelId) => modelId && !knownIds.has(modelId))
        .map((modelId) => ({
          id: modelId,
          name: modelId,
          provider: providerLabels[provider.id] || provider.id,
          apiProvider: provider.id,
          icon: Cpu,
          badge: 'Workspace',
          desc: 'Configured for this deployment',
        }));
    });
    return [...curated, ...serverSpecific];
  }, [providers]);

  const currentModel = useMemo(
    () => models.find((model) => model.id === activeModel) || models[0] || EMPTY_MODEL,
    [activeModel, models],
  );

  const activeChat   = chats.find((c) => c.id === activeChatId);
  const isLocked     = !loadingKeys && models.length === 0;

  // ── Keyboard Shortcuts Integration ──────────────────────────
  useKeyboardShortcuts({
    onNewChat: () => handleCreateChat(),
    onOpenSearch: () => setGlobalSearchOpen(true),
    onShowShortcuts: () => setShortcutsOpen(true),
    onEscape: () => {
      setGlobalSearchOpen(false);
      setShortcutsOpen(false);
      setModelDropdownOpen(false);
      setMenuOpen(false);
      setFilesModalOpen(false);
    },
  });

  // ── Global search window event listener ─────────────────────
  useEffect(() => {
    const handleOpenSearchEvent = () => setGlobalSearchOpen(true);
    window.addEventListener('omni:open-search', handleOpenSearchEvent);
    return () => window.removeEventListener('omni:open-search', handleOpenSearchEvent);
  }, []);

  // F-C4 + F-H6 FIX: Abort streaming and clear all pending DB-sync timers on unmount
  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
      syncTimerIdsRef.current.forEach(id => clearTimeout(id));
      syncTimerIdsRef.current = [];
    };
  }, []);


  useEffect(() => {
    let _active = true;
    // F-C1 FIX: apiRequest already returns parsed JSON — do NOT call .json() on it
    // M-3 FIX: Ignore stale results if component unmounts before fetch completes
    apiRequest<any[]>('/providers')
      .then(data => { if (_active) setProviders(data || []); })
      .catch(() => {})
      .finally(() => { if (_active) setKeysLoading(false); });
    return () => { _active = false; };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);


  // ── Auto-select first available model when no valid model is active ──
  // Also guards against stale localStorage models that are no longer in the available list.
  useEffect(() => {
    if (loadingKeys) return;
    if (models.length === 0) return;

    if (!models.some((m) => m.id === activeModel)) {
      setActiveModel(models[0].id);
      return;
    }

    // If keys loaded and active model's provider isn't verified, pick first ready model
    if (!loadingKeys && models.length > 0 && !models.some((m) => m.id === activeModel)) {
      setActiveModel(models[0].id);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadingKeys, models, activeModel]);

  // ── Fetch chats / messages & documents ───────────────────────
  const fetchDocuments = async () => {
    try {
      // BUG-12 FIX: Actually store the result instead of discarding it
      const data = await apiRequest('/documents');
      if (Array.isArray(data)) {
        setChatDocuments(data);
      }
    } catch (err) {
      console.error('Failed to load documents:', err);
    }
  };

  const fetchChatDocuments = useCallback(async (chatId: string) => {
    try {
      const data = await apiRequest(`/documents?chat_id=${chatId}`);
      setChatDocuments(Array.isArray(data) ? data : []);
    } catch {
      // On transient failure, retry once after 1.5s — keep existing list, don't wipe it
      setTimeout(async () => {
        try {
          const retryData = await apiRequest(`/documents?chat_id=${chatId}`);
          setChatDocuments(Array.isArray(retryData) ? retryData : []);
        } catch {
          // Silently keep whatever was already shown — do NOT set [] which wipes docs from UI
        }
      }, 1500);
    }
  }, []);

  // Refresh per-chat docs when active chat changes
  useEffect(() => {
    if (activeChatId) fetchChatDocuments(activeChatId);
    else setChatDocuments([]);
  }, [activeChatId, fetchChatDocuments]);

  // Initial mount load for chats & documents — runs ONCE per auth token.
  // When a urlChatId is already known we fetch chats + messages in PARALLEL
  // so the conversation renders in a single round-trip instead of two.
  useEffect(() => {
    let active = true;

    async function loadInitialData() {
      try {
        // Always fetch the sidebar chats list
        const chatsPromise = apiRequest('/chats');

        // Pre-fetch messages immediately if we already know which chat to open
        const messagesPromise = urlChatId
          ? apiRequest(`/chats/${urlChatId}`)
          : Promise.resolve(null);

        const [loadedChats, loadedMessages] = await Promise.all([chatsPromise, messagesPromise]);

        if (!active) return;
        // Merge with optimistic chats already in the store so newly created chats don't vanish
        const currentStoreChats = useChatStore.getState().chats;
        const chatMap = new Map<string, any>();
        (loadedChats || []).forEach((c: any) => chatMap.set(c.id, c));
        currentStoreChats.forEach((c: any) => {
          if (!chatMap.has(c.id)) chatMap.set(c.id, c);
        });
        setChats(Array.from(chatMap.values()));

        // ── Sync DB pin flags into local pinnedChats state ───────────
        // Backend is truth; merge with localStorage so cross-device pins work
        const dbPinnedIds = (loadedChats || [])
          .filter((c: any) => c.is_pinned)
          .map((c: any) => c.id as string);
        if (dbPinnedIds.length > 0) {
          setPinnedChats((prev) => {
            const merged = Array.from(new Set([...prev, ...dbPinnedIds]));
            localStorage.setItem('omni_pinned_chats', JSON.stringify(merged));
            return merged;
          });
        }

        if (urlChatId) {
          // Hydrate the cache BEFORE setting activeChatId so the effect at line ~993
          // sees hasCachedMessages=true and skips the redundant second fetch
          if (loadedMessages && Array.isArray(loadedMessages)) {
            const store = useChatStore.getState();
            const currentCached = store.messageCache[urlChatId] || [];
            const isStreaming = store.isStreaming;
            if (!isStreaming && (currentCached.length <= loadedMessages.length || currentCached.length === 0)) {
              const hydratedMsgs = loadedMessages.map((m: import('../types/chat').Message) => ({
                ...m,
                imagePreviewUrls:
                  m.images && m.images.length > 0
                    ? m.images.map((img) => `data:${img.mimeType};base64,${img.base64}`)
                    : m.imagePreviewUrls,
              }));
              setMessagesForChat(urlChatId, hydratedMsgs);
            }
          }
          setActiveChatId(urlChatId);
        }
      } catch (err) {
        if (active) console.error('Failed to load initial data:', err);
      }
    }

    loadInitialData();
    fetchDocuments();
    return () => { active = false; };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  // Route URL synchronization for browser navigation and URL params
  // M-4 FIX: Read activeChatId at call-time so it doesn't create an infinite loop
  useEffect(() => {
    const targetId = urlChatId || null;
    if (useChatStore.getState().activeChatId !== targetId) {
      if (useChatStore.getState().isStreaming && targetId === null) return;
      setActiveChatId(targetId);
    }
  }, [urlChatId, setActiveChatId]);


  // Fetch messages for active chat — uses messageCache for 0ms instant display.
  // NOTE: isStreaming is intentionally NOT in deps — we must not re-fetch when
  // streaming ends, as that would race-overwrite locally accumulated messages.
  useEffect(() => {
    let active = true;

    if (activeChatId) {
      if (skipFetchRef.current) {
        skipFetchRef.current = false;
        setHistoryError(null);
        return () => { active = false; };
      }

      // Do not attempt network GET for temp optimistic chat IDs
      if (activeChatId.startsWith('temp-')) {
        setMessages([]);
        setMessagesLoading(false);
        setHistoryError(null);
        return () => { active = false; };
      }

      // ── Cache HIT: messages already in store (pre-fetched or from a prior visit)
      // Display instantly with zero skeleton, then silently revalidate in background.
      const isCached = hasCachedMessages(activeChatId);
      if (isCached) {
        setMessagesLoading(false);
        setHistoryError(null);
        // Background revalidate — update cache silently without showing skeleton
        const revalidateChatId = activeChatId;
        apiRequest(`/chats/${revalidateChatId}`).then((freshMsgs) => {
          if (!active) return;
          if (useChatStore.getState().isStreaming) return;
          if (!Array.isArray(freshMsgs)) return;

          const currentCached = useChatStore.getState().messageCache[revalidateChatId] || [];
          // Guard 1: Don't overwrite non-empty local cache with empty DB response (e.g. after a failed request)
          if (freshMsgs.length === 0 && currentCached.length > 0) return;

          // Guard 2: Don't overwrite local cache if freshMsgs has fewer messages than current local cache
          if (freshMsgs.length < currentCached.length) {
            return;
          }

          const hydratedFresh = freshMsgs.map((m: import('../types/chat').Message) => ({
            ...m,
            imagePreviewUrls:
              m.images && m.images.length > 0
                ? m.images.map((img) => `data:${img.mimeType};base64,${img.base64}`)
                : m.imagePreviewUrls,
          }));
          setMessagesForChat(revalidateChatId, hydratedFresh);
        }).catch(() => { /* silent — stale cache still shown */ });
        return () => { active = false; };
      }

      // ── Cache MISS: show skeleton and fetch from the network
      setHistoryError(null);
      setMessagesLoading(true);

      apiRequest(`/chats/${activeChatId}`)
        .then((msgs) => {
          if (!active) return;
          // If streaming started while we were fetching, discard the result
          if (useChatStore.getState().isStreaming) return;

          // Guard: if the store already has messages with assistant content for
          // this chat (populated live by the stream), don't overwrite them with
          // a potentially stale DB snapshot that may not yet include the assistant reply.
          const storeState = useChatStore.getState();
          const cachedForThisChat = storeState.messageCache[activeChatId] || [];
          const hasLiveAssistantContent = cachedForThisChat.some(
            (m) => m.role === 'assistant' && m.content && m.content.length > 0
          );
          // Only skip if the DB result has *fewer* messages (i.e. assistant not committed yet) or empty DB response
          if ((hasLiveAssistantContent || cachedForThisChat.length > 0) && msgs.length < cachedForThisChat.length) {
            setMessagesLoading(false);
            setHistoryError(null);
            return;
          }

          const hydratedMsgs = msgs.map((m: import('../types/chat').Message) => ({
            ...m,
            imagePreviewUrls:
              m.images && m.images.length > 0
                ? m.images.map((img) => `data:${img.mimeType};base64,${img.base64}`)
                : m.imagePreviewUrls,
          }));

          setMessagesForChat(activeChatId, hydratedMsgs);
          setMessagesLoading(false);
          setHistoryError(null);
        })
        .catch((err) => {
          if (active) {
            setMessagesLoading(false);
            if (!hasCachedMessages(activeChatId)) {
              setHistoryError(err?.message || 'Failed to load conversation history. Please try again.');
            }
          }
        });
    } else {
      setMessages([]);
      setMessagesLoading(false);
      setHistoryError(null);
      setIsStreaming(false);
    }

    return () => { active = false; };
  }, [activeChatId, historyRetryCount, setMessagesForChat, setMessages, hasCachedMessages, setIsStreaming]);

  useEffect(() => {
    setCopiedShareLink(false);
  }, [activeChatId]);

  // ── Auto-scroll — instant during streaming to avoid layout jank ───────────
  useEffect(() => {
    if (isStreaming) {
      messagesEndRef.current?.scrollIntoView({ behavior: 'instant' as ScrollBehavior });
    }
  }, [messages, isStreaming]);

  // ── Scroll to bottom when a chat is opened/loaded ────────────────────────
  useEffect(() => {
    if (!messagesLoading && messages.length > 0) {
      // Small delay to let the DOM finish rendering all messages before scrolling
      const timer = setTimeout(() => {
        messagesEndRef.current?.scrollIntoView({ behavior: 'instant' as ScrollBehavior });
      }, 50);
      return () => clearTimeout(timer);
    }
  }, [activeChatId, messagesLoading, messages.length]);

  // ── HUD: track last assistant message ───────────────────────
  const assistantMessages = useMemo(() => messages.filter((m) => m.role === 'assistant'), [messages]);
  const lastAssistantMsg  = assistantMessages[assistantMessages.length - 1];
  useEffect(() => {
    if (lastAssistantMsg && (isStreaming || !selectedMessageId)) setSelectedMessageId(lastAssistantMsg.id);
    if (!lastAssistantMsg) setSelectedMessageId(null);
  }, [messages, isStreaming, lastAssistantMsg, selectedMessageId]);

  // ── Scroll detection ─────────────────────────────────────────
  const handleScroll = () => {
    const el = chatScrollRef.current;
    if (!el) return;
    setShowScrollBtn(el.scrollHeight - el.scrollTop - el.clientHeight > 120);
  };
  const scrollToBottom = () => messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });

  // ── Jump to question ─────────────────────────────────────────
  const jumpToMessage = useCallback((msgId: string) => {
    const el = messageRefs.current[msgId];
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      setHighlightedMsgId(msgId);
      setTimeout(() => setHighlightedMsgId(null), 1200);
    }
  }, []);

  // ── User questions list (for Q&A nav) ────────────────────────
  const userQuestions = useMemo(() => {
    return messages
      .filter((m) => m.role === 'user')
      .map((m, i) => ({ id: m.id, index: i + 1, content: m.content }));
  }, [messages]);

  // ── Chat CRUD ────────────────────────────────────────────────
  const handleCreateChat = useCallback(() => {
    setMobileNavOpen(false);
    setIsStreaming(false);
    setActiveChatId(null);
    setMessages([]);
    navigate('/');
  }, [setActiveChatId, setMessages, setIsStreaming, navigate]);

  const handleDeleteChat = (id: string, e?: React.MouseEvent) => {
    e?.stopPropagation();
    // Immediate 0ms optimistic removal
    removeChat(id);
    setPinnedChats(pinnedChats.filter((cid) => cid !== id));
    setFavoriteChats(favoriteChats.filter((cid) => cid !== id));
    setArchivedChats(archivedChats.filter((cid) => cid !== id));
    if (activeChatId === id || urlChatId === id) {
      setActiveChatId(null);
      setMessages([]);
      navigate('/', { replace: true });
    }
    // Background network request
    apiRequest(`/chats/${id}`, { method: 'DELETE' }).catch((err) => {
      console.error('Failed to delete chat:', err);
    });
  };

  const handleRenameChat = (id: string) => {
    const newTitle = renameValue.trim();
    if (!newTitle) { setRenamingId(null); return; }
    // Immediate 0ms optimistic rename
    setChats(chats.map((c) => c.id === id ? { ...c, title: newTitle } : c));
    setRenamingId(null);
    // Background network request
    apiRequest(`/chats/${id}`, { method: 'PATCH', json: { title: newTitle } }).catch((err) => {
      console.error('Failed to rename chat:', err);
    });
  };

  // ── Pin Toggle ──────────────────────────────────────────────
  const togglePinChat = async (id: string, e?: React.MouseEvent) => {
    e?.stopPropagation();
    const willPin = !pinnedChats.includes(id);
    // Optimistic update
    const next = willPin ? [...pinnedChats, id] : pinnedChats.filter((cid) => cid !== id);
    setPinnedChats(next);
    localStorage.setItem('omni_pinned_chats', JSON.stringify(next));
    // Persist to backend
    try {
      await apiRequest(`/chats/${id}`, { method: 'PATCH', json: { is_pinned: willPin } });
    } catch {
      // Rollback optimistic update on failure
      setPinnedChats(pinnedChats);
      localStorage.setItem('omni_pinned_chats', JSON.stringify(pinnedChats));
      addToast('Failed to save pin state', 'error');
    }
  };

  // ── Archive Toggle (maps to is_favorite=false for now; archived via localStorage) ──
  const toggleArchiveChat = async (id: string, e?: React.MouseEvent) => {
    e?.stopPropagation();
    const willArchive = !archivedChats.includes(id);
    // Optimistic update
    const next = willArchive ? [...archivedChats, id] : archivedChats.filter((cid) => cid !== id);
    setArchivedChats(next);
    localStorage.setItem('omni_archived_chats', JSON.stringify(next));
    // If archiving, also un-pin
    if (willArchive && pinnedChats.includes(id)) {
      const nextPinned = pinnedChats.filter((cid) => cid !== id);
      setPinnedChats(nextPinned);
      localStorage.setItem('omni_pinned_chats', JSON.stringify(nextPinned));
      try {
        await apiRequest(`/chats/${id}`, { method: 'PATCH', json: { is_pinned: false } });
      } catch { /* non-critical */ }
    }
  };

  // ── Stop generation ──────────────────────────────────────────
  const handleStopGeneration = () => { abortControllerRef.current?.abort(); setIsStreaming(false); };

  // ── Send message ─────────────────────────────────────────────
  const handleSendMessage = useCallback(async (
    text: string,
    imagesToSend: { base64: string; mimeType: string }[] = [],
    attachedFiles: File[] = [],
    options: { skipMissionMode?: boolean; targetChatId?: string } = {},
  ) => {
    let trimmed = text.trim();
    if ((!trimmed && imagesToSend.length === 0 && attachedFiles.length === 0) || isStreaming) return;

    // ── Mission Mode routing ─────────────────────────────────────────────────
    if (missionModeEnabled && !options.skipMissionMode && trimmed && imagesToSend.length === 0 && attachedFiles.length === 0) {
      const apiKeysRaw = ProviderKeyManager.getAllKeys?.() ?? {};
      let missionChatId = activeChatId;

      // A mission needs a real chat id so its accepted prompt and final answer
      // are attached to the conversation even when started from the welcome view.
      if (!missionChatId) {
        try {
          const createdChat = await apiRequest('/chats', {
            method: 'POST',
            json: { title: formatShortTitle(trimmed) },
          });
          addChat(createdChat);
          missionChatId = createdChat.id;
          skipFetchRef.current = true;
          setActiveChatId(missionChatId);
          window.history.replaceState(null, '', `/c/${missionChatId}`);
          navigate(`/c/${missionChatId}`, { replace: true });
        } catch (err) {
          console.error('[Mission] failed to create conversation:', err);
          addToast('Could not start Mission Mode because a chat session could not be created.', 'error');
          return;
        }
      }

      const addMissionPrompt = () => addMessage({
        id: `user-mission-${crypto.randomUUID()}`,
        chat_id: missionChatId!,
        parent_id: null,
        role: 'user',
        content: trimmed,
        tool_calls: null,
        created_at: new Date().toISOString(),
        developer_metrics: null,
      });

      await startMission(
        trimmed,
        activeModel,
        missionChatId!,
        apiKeysRaw,
        {
          // Classification can be replayed by SSE reconnects; the hook makes
          // each callback idempotent. Accepted missions add their prompt once.
          onMissionAccepted: addMissionPrompt,
          // A request outside Mission scope uses the standard chat pipeline,
          // with this guard preventing it from being sent back to Mission Mode.
          onDelegated: () => { void handleSendMessage(trimmed, imagesToSend, attachedFiles, { skipMissionMode: true, targetChatId: missionChatId! }); },
        },
      );
      return;
    }

    if (attachedFiles.length > 0) {
      const fileNames = attachedFiles.map((f) => f.name).join(', ');
      if (!trimmed) {
        // Generate a context-aware prompt based on file type/name
        const firstFile = attachedFiles[0];
        const ext = firstFile.name.split('.').pop()?.toLowerCase() || '';
        const nameLower = firstFile.name.toLowerCase();
        let autoPrompt: string;
        if (nameLower.includes('resume') || nameLower.includes('cv')) {
          autoPrompt = 'Please review this resume and provide detailed feedback: key strengths, areas for improvement, ATS compatibility, and suggestions to make it stand out.';
        } else if (ext === 'pdf') {
          autoPrompt = 'Please read and summarize this document. Extract the key points, main topics, and any important information.';
        } else if (['xlsx', 'xls', 'csv'].includes(ext)) {
          autoPrompt = 'Please analyze this spreadsheet/data file. Summarize what it contains, identify key trends or patterns, and highlight any notable findings.';
        } else if (['docx', 'doc'].includes(ext)) {
          autoPrompt = 'Please read this document and provide a comprehensive summary of its content, key points, and main takeaways.';
        } else if (['py', 'js', 'ts', 'html', 'css', 'json'].includes(ext)) {
          autoPrompt = 'Please review this code/file. Explain what it does, identify any issues or improvements, and provide feedback.';
        } else {
          autoPrompt = 'Please analyze and summarize the content of this uploaded file.';
        }
        trimmed = `[Uploaded Document: ${fileNames}]\n\n${autoPrompt}`;
      } else {
        trimmed = `[Uploaded Document: ${fileNames}]\n\n${trimmed}`;
      }
    }

    let chatId = options.targetChatId || activeChatId;
    let isNewChat = false;

    if (!chatId) {
      if (creatingChatRef.current) return;
      creatingChatRef.current = true;
      isNewChat = true;
    }

    setCurrentServerStep(null);
    setCurrentRouting(null);
    setIsStreaming(true);

    if (!isNewChat && chatId) {
      const { chats: liveChats, updateChat: liveUpdateChat } = useChatStore.getState();
      const liveChat = liveChats.find((c: any) => c.id === chatId);
      if (liveChat) {
        liveUpdateChat({ ...liveChat, updated_at: new Date().toISOString() });
      }
    }

    const userMsgId = crypto.randomUUID();
    const asstMsgId = crypto.randomUUID();

    const userMsg = {
      id: userMsgId,
      chat_id: chatId || 'temp-chat-id',
      parent_id: messages.length > 0 ? messages[messages.length - 1].id : null,
      role: 'user' as const,
      content: trimmed,
      tool_calls: null,
      developer_metrics: null,
      created_at: new Date().toISOString(),
      images: imagesToSend,
      imagePreviewUrls: imagesToSend.length > 0
        ? imagesToSend.map((img) => `data:${img.mimeType};base64,${img.base64}`)
        : undefined,
      attachedFiles: attachedFiles.map((f) => ({ name: f.name, size: f.size, type: f.type })),
    };

    // Instant 0ms optimistic UI rendering
    addMessage(userMsg);
    addMessage({
      id: asstMsgId,
      chat_id: chatId || 'temp-chat-id',
      parent_id: userMsg.id,
      role: 'assistant' as const,
      content: attachedFiles.length > 0
        ? `Uploading ${attachedFiles.map((file) => file.name).join(', ')} and preparing it for document search…`
        : '',
      tool_calls: null,
      developer_metrics: null,
      created_at: new Date().toISOString(),
    });

    if (isNewChat) {
      try {
        const initialTitle = formatShortTitle(trimmed);
        const nc = await apiRequest('/chats', { method: 'POST', json: { title: initialTitle } });
        addChat(nc);
        chatId = nc.id;
        skipFetchRef.current = true;
        setActiveChatId(chatId);
        window.history.replaceState(null, '', `/c/${chatId}`);
        navigate(`/c/${chatId}`, { replace: true });
      } catch {
        creatingChatRef.current = false;
        setIsStreaming(false);
        updateMessage(asstMsgId, { content: '*[Failed to create conversation session]*' });
        return;
      } finally {
        creatingChatRef.current = false;
      }
    }

    // ── Upload and fully index attached documents before starting chat RAG ──
    if (attachedFiles.length > 0 && chatId) {
      try {
        const ingesting = new Map<string, { progress: number; stage: string }>();
        await Promise.all(attachedFiles.map((docFile) =>
          uploadAndIndexDocument(docFile, chatId, (doc) => {
            ingesting.set(doc.filename, { progress: doc.progress, stage: doc.stage });
            const summary = [...ingesting.entries()]
              .map(([name, current]) => `${name}: ${current.progress}% (${current.stage})`)
              .join('\n');
            updateMessage(asstMsgId, {
              content: `Uploading and indexing attached documents…\n\n${summary}`,
            });
          }),
        ));

        updateMessage(asstMsgId, { content: '' });
        if (chatId) void fetchChatDocuments(chatId);
      } catch (err) {
        console.error('Document upload error:', err);
        const detail = err instanceof Error ? err.message : 'The selected document could not be uploaded.';
        updateMessage(asstMsgId, { content: `*[Document upload failed — ${detail}]*` });
        setIsStreaming(false);
        return;
      }
    }


    const resolvedProv = currentModel?.apiProvider || resolveProvider(activeModel);
    const validationError = validateChatRequest(activeModel, resolvedProv);
    if (validationError) {
      updateMessage(asstMsgId, { content: `*[${validationError}]*` });
      setIsStreaming(false);
      return;
    }

    const controller = new AbortController();
    abortControllerRef.current = controller;
    let asstText = '';
    let animFrameId: number | null = null;
    let pendingRenderText = '';

    const scheduleTokenRender = (text: string) => {
      pendingRenderText = text;
      if (animFrameId !== null) return;
      animFrameId = requestAnimationFrame(() => {
        animFrameId = null;
        updateMessage(asstMsgId, { content: pendingRenderText });
      });
    };

    try {
      let payloadContent = language && language !== 'Auto-detect' ? `${trimmed}\n\n(Note: Please reply in ${language})` : trimmed;
      const isLocationOn = localStorage.getItem('omni_location_enabled') !== 'false';
      const userLoc = localStorage.getItem('omni_user_location');
      const _now = new Date();
      const _clientTime = `${_now.toLocaleString([], { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: true })} (UTC${_now.getTimezoneOffset() <= 0 ? '+' : '-'}${String(Math.floor(Math.abs(_now.getTimezoneOffset()) / 60)).padStart(2,'0')}:${String(Math.abs(_now.getTimezoneOffset()) % 60).padStart(2,'0')})`;

      if (connectedChat) {
        let refMsgs = useChatStore.getState().messageCache[connectedChat.id];
        if (!refMsgs) {
          try {
            refMsgs = await apiRequest(`/chats/${connectedChat.id}`);
          } catch { /* fallback */ }
        }
        if (refMsgs && refMsgs.length > 0) {
          const summaryLines = refMsgs
            .filter((m: any) => m.role === 'user' || m.role === 'assistant')
            .slice(-6)
            .map((m: any) => `[${m.role.toUpperCase()}]: ${m.content.slice(0, 300)}`)
            .join('\n');
          payloadContent = `[Connected Reference Context from Chat: "${connectedChat.title}"]\n${summaryLines}\n[End of Referenced Context]\n\n${payloadContent}`;
        }
      }
      const isTelemetryOn = localStorage.getItem('omni_improve_model') !== 'false';
      const allKeys = ProviderKeyManager.refresh();
      const headersInit: Record<string, string> = {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${token}`,
        'x-api-keys': JSON.stringify(allKeys),
        'x-telemetry-enabled': String(isTelemetryOn),
        'x-client-time': _clientTime,
        'x-client-timezone': Intl.DateTimeFormat().resolvedOptions().timeZone || '',
      };
      if (isLocationOn && userLoc && userLoc !== 'Your Location' && userLoc.trim().length > 0) {
        headersInit['x-client-location'] = userLoc.trim();
      }


      let res = await fetch(`${BASE_URL}/chats/${chatId}/messages`, {
        method: 'POST',
        headers: headersInit,
        body: JSON.stringify({
          content: payloadContent,
          model: activeModel,
          parent_message_id: userMsg.parent_id,
          images: imagesToSend,
          telemetry: isTelemetryOn,
          search_mode: searchMode !== 'auto' ? searchMode : undefined,
        }),
        signal: controller.signal,
      });

      if (res.status === 401 && token) {
        try {
          const refreshRes = await fetch(`${BASE_URL}/auth/refresh`, { method: 'POST', credentials: 'include' });
          if (refreshRes.ok) {
            const refreshData = await refreshRes.json();
            const newToken = refreshData.access_token;
            if (user) useAuthStore.getState().login(newToken, user);
            headersInit['Authorization'] = `Bearer ${newToken}`;
            res = await fetch(`${BASE_URL}/chats/${chatId}/messages`, {
              method: 'POST',
              headers: headersInit,
              body: JSON.stringify({ content: payloadContent, model: activeModel, parent_message_id: userMsg.parent_id, images: imagesToSend }),
              signal: controller.signal,
            });
          }
        } catch { /* proceed to check res.ok */ }
      }

      if (!res.ok) {
        let errDetail = `HTTP ${res.status}`;
        try {
          const errData = await res.json();
          if (errData && errData.detail) {
            errDetail = typeof errData.detail === 'string' ? errData.detail : JSON.stringify(errData.detail);
          }
        } catch { /* proceed with default status text */ }
        throw new Error(errDetail);
      }

      const reader  = res.body?.getReader();
      const decoder = new TextDecoder('utf-8');
      if (!reader) throw new Error('No reader');

      let buffer = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop() || '';
        for (const line of lines) {
          const trimmedLine = line.trim();
          if (!trimmedLine || !trimmedLine.startsWith('data: ')) continue;
          const raw = trimmedLine.substring(6);
          if (raw === '[DONE]') continue;
          try {
            const parsed = JSON.parse(raw);
            if (parsed.event === 'chunk') {
              asstText += parsed.text;
              scheduleTokenRender(asstText);
            } else if (parsed.event === 'replace' && typeof parsed.text === 'string') {
              asstText = parsed.text;
              scheduleTokenRender(asstText);
            } else if (parsed.event === 'step') {
              setCurrentServerStep(parsed.step);
            } else if (parsed.event === 'routing') {
              setCurrentRouting({
                intent: parsed.intent || 'NORMAL_CHAT',
                next_step: parsed.next_step || 'generate_response',
                reason: parsed.reason || 'The request was routed for processing.',
                is_private_doc_query: Boolean(parsed.is_private_doc_query),
              });
            } else if (parsed.event === 'metrics') {
              updateMessage(asstMsgId, { developer_metrics: parsed.metrics });
            } else if (parsed.event === 'tool_approval_required') {
              await handleToolApproval(parsed.approval);
            } else if (parsed.event === 'title') {
              const { chats: liveChats, updateChat: liveUpdateChat } = useChatStore.getState();
              const liveChat = liveChats.find((c: any) => c.id === chatId);
              if (liveChat) liveUpdateChat({ ...liveChat, title: formatChatTitle(parsed.title) });
            } else if (parsed.event === 'error') {
              asstText += `\n\n*[Error: ${parsed.detail || 'Failed to generate response'}]*`;
              scheduleTokenRender(asstText);
            }
          } catch { /* ignore parse errors */ }
        }
      }
    } catch (err: any) {
      if (err.name !== 'AbortError') {
        const errorMsg = (err.message || '').trim();
        const formattedErr = errorMsg.includes('401')
          ? 'Authentication failed - Invalid or missing API key (HTTP 401)'
          : errorMsg.toLowerCase().includes('failed to fetch')
            ? 'Connection Error: Unable to reach backend service. The server may be waking up or experiencing network disruption. Please retry in a moment.'
          : errorMsg.startsWith('Error:') || errorMsg.startsWith('⚠️') || errorMsg.startsWith('Authentication')
            ? errorMsg
            : `Error: ${errorMsg || 'Response interrupted or connection lost'}`;
        asstText += `\n\n*[${formattedErr}]*`;
        updateMessage(asstMsgId, { content: asstText });
      }
    } finally {
      setCurrentServerStep(null);
      setCurrentRouting(null);
      if (animFrameId !== null) {
        cancelAnimationFrame(animFrameId);
        animFrameId = null;
      }
      updateMessage(asstMsgId, { content: asstText });
      setIsStreaming(false);
      const { chats: liveChats, updateChat: liveUpdateChat } = useChatStore.getState();
      const liveChat = liveChats.find((c: any) => c.id === chatId);
      if (liveChat && liveChat.title === 'New Chat' && trimmed) {
        const autoTitle = formatChatTitle(trimmed);
        liveUpdateChat({ ...liveChat, title: autoTitle, updated_at: new Date().toISOString() });
        apiRequest(`/chats/${chatId}`, { method: 'PATCH', json: { title: autoTitle } }).catch(() => {});
      } else if (liveChat) {
        // Bump updated_at so the sidebar moves this chat to "Today"
        liveUpdateChat({ ...liveChat, updated_at: new Date().toISOString() });
      }
      // ── Background DB sync after streaming ──────────────────────────────
      // The assistant message is committed to the DB AFTER streaming ends.
      // We schedule a delayed re-fetch so the cache has the canonical DB IDs
      // and the answer survives navigation away and back to this chat.
      if (chatId) {
        // F-H6 FIX: track timer IDs so they can be cleared on unmount
        const syncFromDb = (delay: number) => {
          const tid = setTimeout(() => {

          const s = useChatStore.getState();
          if (s.activeChatId === chatId && !s.isStreaming) {
            apiRequest(`/chats/${chatId}`)
              .then((dbMsgs) => {
                const latest = useChatStore.getState();
                if (latest.isStreaming) return; // Don't overwrite if a new stream started
                // Always sync from DB — replace local optimistic messages with real DB IDs/content.
                // The last assistant message from DB must have real content to be worth replacing.
                const currentLocal = latest.messageCache[chatId] || [];
                const lastDbAsst = [...dbMsgs].reverse().find((m: any) => m.role === 'assistant');
                const lastLocalAsst = [...currentLocal].reverse().find((m: any) => m.role === 'assistant');
                const dbHasContent = lastDbAsst && lastDbAsst.content && lastDbAsst.content.trim().length > 0;
                const localIsEmpty = !lastLocalAsst || !lastLocalAsst.content || lastLocalAsst.content.trim().length === 0;

                // Guard: don't wipe out local state if DB has fewer messages than current local cache
                if (dbMsgs.length < currentLocal.length) {
                  return;
                }

                // Sync if DB has real content and at least as many messages as local
                if (dbHasContent || dbMsgs.length > currentLocal.length) {
                  const hydrated = dbMsgs.map((m: import('../types/chat').Message) => ({
                    ...m,
                    imagePreviewUrls:
                      m.images && m.images.length > 0
                        ? m.images.map((img: any) => `data:${img.mimeType};base64,${img.base64}`)
                        : m.imagePreviewUrls,
                  }));
                  useChatStore.getState().setMessagesForChat(chatId, hydrated);
                } else if (localIsEmpty) {
                  // Local is empty but DB wasn't ready yet — will retry at 3s
                }
              })
              .catch(() => {/* silent — local streamed messages remain intact */});
          }
          }, delay);
          syncTimerIdsRef.current.push(tid);
        };

        syncFromDb(1500); // Primary sync: 1.5s gives backend time to commit
        syncFromDb(3500); // Safety net: retry at 3.5s in case DB commit was delayed
      }

    }
  }, [activeChatId, connectedChat, isStreaming, messages, activeModel, language, token, user, addChat, addMessage, updateMessage, setActiveChatId, setIsStreaming, navigate, currentModel, validateChatRequest, missionModeEnabled, startMission, addToast, fetchChatDocuments, handleToolApproval, searchMode]);

  // ── Message actions ──────────────────────────────────────────
  const handleCopyMessage = (id: string, content: string) => {
    navigator.clipboard.writeText(content).then(() => {
      setCopiedMsgId(id);
      setTimeout(() => setCopiedMsgId(null), 2000);
      addToast('Copied to clipboard', 'success', 2000);
    });
  };

  const handleStartEdit = (msg: import('../types/chat').Message) => {
    setEditingMsgId(msg.id);
    const { prompt: userPrompt } = parseUserMessageFiles(msg.content);
    setEditValue(decodeHtmlEntities(userPrompt !== undefined ? userPrompt : ''));

    let initialImages: { id: string; base64: string; mimeType: string; previewUrl: string }[] = [];
    if (msg.images && msg.images.length > 0) {
      initialImages = msg.images.map((img) => {
        const mime = img.mimeType || 'image/png';
        const rawBase64 = img.base64.startsWith('data:') ? img.base64.split(',')[1] : img.base64;
        const url = img.base64.startsWith('data:') ? img.base64 : `data:${mime};base64,${img.base64}`;
        return {
          id: crypto.randomUUID(),
          base64: rawBase64,
          mimeType: mime,
          previewUrl: url,
        };
      });
    } else if (msg.imagePreviewUrls && msg.imagePreviewUrls.length > 0) {
      initialImages = msg.imagePreviewUrls.map((url) => {
        let mime = 'image/png';
        let rawBase64 = url;
        if (url.startsWith('data:')) {
          const parts = url.split(',');
          mime = parts[0].split(';')[0].replace('data:', '') || 'image/png';
          rawBase64 = parts[1] || '';
        }
        return {
          id: crypto.randomUUID(),
          base64: rawBase64,
          mimeType: mime,
          previewUrl: url,
        };
      });
    }
    setEditImages(initialImages);
    setTimeout(() => { editTextareaRef.current?.focus(); editTextareaRef.current?.select(); }, 50);
  };

  const handleEditFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (!e.target.files) return;
    const files = Array.from(e.target.files).filter((f) => f.type.startsWith('image/'));
    files.forEach((file) => {
      const previewUrl = URL.createObjectURL(file);
      const reader = new FileReader();
      reader.onload = (ev) => {
        const result = ev.target?.result as string;
        const base64 = result ? result.split(',')[1] : '';
        setEditImages((prev) => [
          ...prev,
          {
            id: crypto.randomUUID(),
            base64,
            mimeType: file.type || 'image/png',
            previewUrl,
          },
        ]);
      };
      reader.readAsDataURL(file);
    });
    e.target.value = '';
  };

  const handleEditPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const clipboardFiles = Array.from(e.clipboardData.files || []);
    const clipboardItems = Array.from(e.clipboardData.items || []);
    const imageFiles: File[] = [];

    for (const f of clipboardFiles) {
      if (f.type.startsWith('image/')) imageFiles.push(f);
    }
    if (imageFiles.length === 0) {
      for (const item of clipboardItems) {
        if (item.type.startsWith('image/')) {
          const f = item.getAsFile();
          if (f) imageFiles.push(f);
        }
      }
    }

    if (imageFiles.length > 0) {
      e.preventDefault();
      imageFiles.forEach((file) => {
        const previewUrl = URL.createObjectURL(file);
        const reader = new FileReader();
        reader.onload = (ev) => {
          const result = ev.target?.result as string;
          const base64 = result ? result.split(',')[1] : '';
          setEditImages((prev) => [
            ...prev,
            {
              id: crypto.randomUUID(),
              base64,
              mimeType: file.type || 'image/png',
              previewUrl,
            },
          ]);
        };
        reader.readAsDataURL(file);
      });
    }
  };

  const handleSubmitEdit = async (msgId: string) => {
    const newText = editValue.trim();
    if ((!newText && editImages.length === 0) || !activeChatId || isStreaming) {
      setEditingMsgId(null);
      setEditImages([]);
      return;
    }
    const editIdx = messages.findIndex((m) => m.id === msgId);
    if (editIdx === -1) {
      setEditingMsgId(null);
      setEditImages([]);
      return;
    }

    const currentEditImages = [...editImages];
    setEditingMsgId(null);
    setEditImages([]);

    const trimmedMessages = messages.slice(0, editIdx);

    const imagesToSend = currentEditImages.map((img) => ({
      base64: img.base64,
      mimeType: img.mimeType,
    }));
    const imagePreviewUrls = currentEditImages.map((img) => img.previewUrl);

    // Build the new user message and empty assistant placeholder
    const newUserMsg = {
      id: crypto.randomUUID(),
      chat_id: activeChatId,
      parent_id: trimmedMessages.length > 0 ? trimmedMessages[trimmedMessages.length - 1].id : null,
      role: 'user' as const,
      content: newText,
      tool_calls: null,
      developer_metrics: null,
      created_at: new Date().toISOString(),
      images: imagesToSend,
      imagePreviewUrls: imagePreviewUrls.length > 0 ? imagePreviewUrls : undefined,
    };
    const asstId = crypto.randomUUID();
    const newAsstMsg = {
      id: asstId,
      chat_id: activeChatId,
      parent_id: newUserMsg.id,
      role: 'assistant' as const,
      content: '',
      tool_calls: null,
      developer_metrics: null,
      created_at: new Date().toISOString(),
    };

    // Atomic update: replace everything from editIdx onward in one setMessages call
    // This avoids the race condition between setMessages and addMessage
    setMessages([...trimmedMessages, newUserMsg, newAsstMsg]);
    setCurrentServerStep(null);
    setCurrentRouting(null);
    setIsStreaming(true);

    // Bump the chat's updated_at in the store so the sidebar re-groups it under "Today"
    const _editActiveChat = chats.find((c) => c.id === activeChatId);
    if (_editActiveChat) {
      updateChat({ ..._editActiveChat, updated_at: new Date().toISOString() });
    }

    const resolvedProv = currentModel?.apiProvider || resolveProvider(activeModel);
    const validationError = validateChatRequest(activeModel, resolvedProv);
    if (validationError) {
      updateMessage(asstId, { content: `*[${validationError}]*` });
      setIsStreaming(false);
      return;
    }

    const controller = new AbortController();
    abortControllerRef.current = controller;
    let asstText = '';

    try {
      const _editNow = new Date();
      const _editClientTime = `${_editNow.toLocaleString([], { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: true })} (UTC${_editNow.getTimezoneOffset() <= 0 ? '+' : '-'}${String(Math.floor(Math.abs(_editNow.getTimezoneOffset()) / 60)).padStart(2,'0')}:${String(Math.abs(_editNow.getTimezoneOffset()) % 60).padStart(2,'0')})`;
      const payloadContent = language && language !== 'Auto-detect' ? `${newText}\n\n(Note: Please reply in ${language})` : newText;
      const allKeys = ProviderKeyManager.getAllKeys();
      const headersInit: Record<string, string> = {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${token}`,
        'x-api-keys': JSON.stringify(allKeys),
        'x-client-time': _editClientTime,
        'x-client-timezone': Intl.DateTimeFormat().resolvedOptions().timeZone || '',
      };


      let res = await fetch(`${BASE_URL}/chats/${activeChatId}/messages`, {
        method: 'POST',
        headers: headersInit,
        body: JSON.stringify({ content: payloadContent, model: activeModel, parent_message_id: newUserMsg.parent_id, images: imagesToSend }),
        signal: controller.signal,
      });

      if (res.status === 401 && token) {
        try {
          const refreshRes = await fetch(`${BASE_URL}/auth/refresh`, { method: 'POST', credentials: 'include' });
          if (refreshRes.ok) {
            const refreshData = await refreshRes.json();
            const newToken = refreshData.access_token;
            if (user) useAuthStore.getState().login(newToken, user);
            headersInit['Authorization'] = `Bearer ${newToken}`;
            res = await fetch(`${BASE_URL}/chats/${activeChatId}/messages`, {
              method: 'POST',
              headers: headersInit,
              body: JSON.stringify({ content: payloadContent, model: activeModel, parent_message_id: newUserMsg.parent_id, images: imagesToSend }),
              signal: controller.signal,
            });
          }
        } catch { /* proceed to check res.ok */ }
      }

      if (!res.ok) throw new Error(`HTTP ${res.status}`);

      const reader  = res.body?.getReader();
      const decoder = new TextDecoder('utf-8');
      if (!reader) throw new Error('No reader');

      let buffer = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop() || '';
        for (const line of lines) {
          const trimmed = line.trim();
          if (!trimmed || !trimmed.startsWith('data: ')) continue;
          const raw = trimmed.substring(6);
          if (raw === '[DONE]') continue;
          try {
            const parsed = JSON.parse(raw);
            if (parsed.event === 'chunk') {
              asstText += parsed.text;
              updateMessage(asstId, { content: asstText });
            } else if (parsed.event === 'replace' && typeof parsed.text === 'string') {
              asstText = parsed.text;
              updateMessage(asstId, { content: asstText });
            } else if (parsed.event === 'step') {
              setCurrentServerStep(parsed.step);
            } else if (parsed.event === 'routing') {
              setCurrentRouting({
                intent: parsed.intent || 'NORMAL_CHAT',
                next_step: parsed.next_step || 'generate_response',
                reason: parsed.reason || 'The request was routed for processing.',
                is_private_doc_query: Boolean(parsed.is_private_doc_query),
              });
            } else if (parsed.event === 'metrics') {
              updateMessage(asstId, { developer_metrics: parsed.metrics });
            } else if (parsed.event === 'tool_approval_required') {
              await handleToolApproval(parsed.approval);
            } else if (parsed.event === 'error') {
              asstText += `\n\n*[Error: ${parsed.detail || 'Failed to generate response'}]*`;
              updateMessage(asstId, { content: asstText });
            }
          } catch { /* ignore parse errors */ }
        }
      }
    } catch (err: any) {
      if (err.name !== 'AbortError') {
        const errorMsg = err.message || '';
        const formattedErr = errorMsg.includes('401')
          ? 'Authentication failed - Invalid or missing API key (HTTP 401)'
          : `Error: ${errorMsg || 'Response interrupted or connection lost'}`;
        updateMessage(asstId, { content: asstText + `\n\n*[${formattedErr}]*` });
      }
    } finally {
      setCurrentServerStep(null);
      setCurrentRouting(null);
      setIsStreaming(false);
    }
  };

  const handleCancelEdit = () => { setEditingMsgId(null); setEditValue(''); setEditImages([]); };

  const handleRetry = async (assistantMsgIdx: number) => {
    if (isStreaming || !activeChatId) return;

    // Find the preceding user message
    let userMsgIdx = -1;
    for (let i = assistantMsgIdx - 1; i >= 0; i--) {
      if (messages[i].role === 'user') { userMsgIdx = i; break; }
    }
    if (userMsgIdx === -1) return;

    const origUserMsg    = messages[userMsgIdx];
    const retryText      = origUserMsg.content;
    const trimmedMsgs    = messages.slice(0, userMsgIdx);

    // Build replacement user + placeholder assistant messages
    const newUserMsg = {
      id: crypto.randomUUID(), chat_id: activeChatId,
      parent_id: trimmedMsgs.length > 0 ? trimmedMsgs[trimmedMsgs.length - 1].id : null,
      role: 'user' as const, content: retryText,
      tool_calls: null, developer_metrics: null, created_at: new Date().toISOString(),
      images: origUserMsg.images,
      imagePreviewUrls: origUserMsg.imagePreviewUrls,
    };
    const retryAsstId = crypto.randomUUID();
    const newAsstMsg = {
      id: retryAsstId, chat_id: activeChatId, parent_id: newUserMsg.id,
      role: 'assistant' as const, content: '',
      tool_calls: null, developer_metrics: null, created_at: new Date().toISOString(),
    };

    // Atomic: replace from userMsgIdx onward — no race condition
    setMessages([...trimmedMsgs, newUserMsg, newAsstMsg]);
    setCurrentServerStep(null);
    setCurrentRouting(null);
    setIsStreaming(true);

    // Bump the chat's updated_at in the store so the sidebar re-groups it under "Today"
    const _retryActiveChat = chats.find((c) => c.id === activeChatId);
    if (_retryActiveChat) {
      updateChat({ ..._retryActiveChat, updated_at: new Date().toISOString() });
    }

    const resolvedProv = currentModel?.apiProvider || resolveProvider(activeModel);
    const validationError = validateChatRequest(activeModel, resolvedProv);
    if (validationError) {
      updateMessage(retryAsstId, { content: `*[${validationError}]*` });
      setIsStreaming(false);
      return;
    }

    const controller = new AbortController();
    abortControllerRef.current = controller;
    let retryAsstText = '';

    try {
      const _retryNow = new Date();
      const _retryClientTime = `${_retryNow.toLocaleString([], { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: true })} (UTC${_retryNow.getTimezoneOffset() <= 0 ? '+' : '-'}${String(Math.floor(Math.abs(_retryNow.getTimezoneOffset()) / 60)).padStart(2,'0')}:${String(Math.abs(_retryNow.getTimezoneOffset()) % 60).padStart(2,'0')})`;
      const payloadContent = language && language !== 'Auto-detect' ? `${retryText}\n\n(Note: Please reply in ${language})` : retryText;
      const allKeys = ProviderKeyManager.getAllKeys();
      const headersInit: Record<string, string> = {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${token}`,
        'x-client-time': _retryClientTime,
        'x-client-timezone': Intl.DateTimeFormat().resolvedOptions().timeZone || '',
      };
      if (Object.keys(allKeys).length > 0) {
        headersInit['x-api-keys'] = JSON.stringify(allKeys);
      }


      const res = await fetch(`${BASE_URL}/chats/${activeChatId}/messages`, {
        method: 'POST',
        headers: headersInit,
        body: JSON.stringify({
          content: payloadContent, model: activeModel,
          parent_message_id: newUserMsg.parent_id,
          images: origUserMsg.images || [],
        }),
        signal: controller.signal,
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);

      const reader  = res.body?.getReader();
      const decoder = new TextDecoder('utf-8');
      if (!reader) throw new Error('No reader');

      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const lines = buf.split('\n');
        buf = lines.pop() || '';
        for (const line of lines) {
          const t = line.trim();
          if (!t || !t.startsWith('data: ')) continue;
          const raw = t.substring(6);
          if (raw === '[DONE]') continue;
          try {
            const p = JSON.parse(raw);
            if (p.event === 'chunk') {
              retryAsstText += p.text;
              updateMessage(retryAsstId, { content: retryAsstText });
            } else if (p.event === 'replace' && typeof p.text === 'string') {
              retryAsstText = p.text;
              updateMessage(retryAsstId, { content: retryAsstText });
            } else if (p.event === 'step') {
              setCurrentServerStep(p.step);
            } else if (p.event === 'routing') {
              setCurrentRouting({
                intent: p.intent || 'NORMAL_CHAT',
                next_step: p.next_step || 'generate_response',
                reason: p.reason || 'The request was routed for processing.',
                is_private_doc_query: Boolean(p.is_private_doc_query),
              });
            } else if (p.event === 'metrics') {
              updateMessage(retryAsstId, { developer_metrics: p.metrics });
            } else if (p.event === 'tool_approval_required') {
              await handleToolApproval(p.approval);
            } else if (p.event === 'error') {
              retryAsstText += `\n\n*[Error: ${p.detail || 'Failed to generate response'}]*`;
              updateMessage(retryAsstId, { content: retryAsstText });
            }
          } catch { /* ignore */ }
        }
      }
    } catch (err: any) {
      if (err.name !== 'AbortError') {
        const errorMsg = err.message || '';
        const formattedErr = errorMsg.includes('401')
          ? 'Authentication failed - Invalid or missing API key (HTTP 401)'
          : `Error: ${errorMsg || 'Response interrupted'}`;
        updateMessage(retryAsstId, { content: retryAsstText + `\n\n*[${formattedErr}]*` });
      }
    } finally {
      setCurrentServerStep(null);
      setCurrentRouting(null);
      setIsStreaming(false);
    }
  };

  const handleDeleteMessage = (msgId: string) => {
    const targetIdx = messages.findIndex((m) => m.id === msgId);
    if (targetIdx === -1) return;

    const targetMsg = messages[targetIdx];
    const idsToRemove = new Set<string>([msgId]);

    // When a question (user message) is deleted, also delete the associated answer (assistant message)
    if (targetMsg.role === 'user') {
      for (let i = targetIdx + 1; i < messages.length; i++) {
        const nextMsg = messages[i];
        if (nextMsg.parent_id === msgId || (i === targetIdx + 1 && nextMsg.role === 'assistant')) {
          idsToRemove.add(nextMsg.id);
        } else if (nextMsg.role === 'user') {
          break;
        }
      }
    }

    const nextMsgs = messages.filter((m) => !idsToRemove.has(m.id));
    setMessages(nextMsgs);

    if (activeChatId) {
      apiRequest(`/chats/${activeChatId}/messages/${msgId}`, { method: 'DELETE' }).catch(() => { /* silent */ });
    }
  };

  // ── Share ────────────────────────────────────────────────────
  const handleToggleShare = async (chatId: string, isShared: boolean, isLive = false) => {
    try {
      const updated = await apiRequest(`/chats/${chatId}/share`, { method: 'POST', json: { is_shared: isShared, is_live: isLive } });
      updateChat(updated);
    } catch { /* silent */ }
  };

  // ── DevHUD Panel Resize ──────────────────────────────────────
  const handleMouseDown = () => {
    isResizingRef.current = true;
    document.body.style.cursor = 'col-resize';
  };

  useEffect(() => {
    const handleMouseMove = (e: MouseEvent) => {
      if (!isResizingRef.current) return;
      const newWidth = window.innerWidth - e.clientX;
      setHudWidth(Math.max(280, Math.min(newWidth, 750)));
    };

    const handleMouseUp = () => {
      if (isResizingRef.current) {
        isResizingRef.current = false;
        document.body.style.cursor = '';
      }
    };

    window.addEventListener('mousemove', handleMouseMove);
    window.addEventListener('mouseup', handleMouseUp);
    return () => {
      window.removeEventListener('mousemove', handleMouseMove);
      window.removeEventListener('mouseup', handleMouseUp);
    };
  }, []);

  // ── Conversation sorting/filtering & Date Grouping — fully memoized ──────
  const filteredChats = useMemo(
    () => {
      const list = chats.filter((c) => !searchQuery || (c.title || '').toLowerCase().includes(searchQuery.toLowerCase()));
      return list.sort((a, b) => getChatTimestamp(b) - getChatTimestamp(a));
    },
    [chats, searchQuery]
  );

  const pinnedList   = useMemo(() => filteredChats.filter((c) => pinnedChats.includes(c.id) && !archivedChats.includes(c.id)), [filteredChats, pinnedChats, archivedChats]);
  const unpinnedList = useMemo(() => filteredChats.filter((c) => !pinnedChats.includes(c.id) && !archivedChats.includes(c.id)), [filteredChats, pinnedChats, archivedChats]);

  const { today: todayList, yesterday: yesterdayList, last7Days: last7DaysList, older: olderList } = useMemo(() => groupChatsByDate(unpinnedList), [unpinnedList]);

  // ── Export ───────────────────────────────────────────────────
  const handleExport = (format: 'pdf' | 'markdown' | 'json' | 'text') => {
    const visible = messages.filter((m) => m.role !== 'system' && m.role !== 'tool');
    const title   = chats.find((c) => c.id === activeChatId)?.title || 'Chat Export';
    let content = ''; let filename = ''; let mimeType = '';

    if (format === 'pdf') {
      const printWindow = window.open('', '_blank');
      if (!printWindow) return;

      const formattedDate = new Date().toLocaleString();

      const escapeHtml = (str: string) =>
        str.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

      const formatContent = (text: string) => {
        let html = escapeHtml(text);
        html = html.replace(/```(\w*)\n([\s\S]*?)```/g, (_match, _lang, code) => {
          return `<pre><code>${code.trim()}</code></pre>`;
        });
        html = html.replace(/`([^`]+)`/g, '<code>$1</code>');
        html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
        html = html.replace(/\*([^*]+)\*/g, '<em>$1</em>');
        html = html.replace(/^### (.*$)/gim, '<h3>$1</h3>');
        html = html.replace(/^## (.*$)/gim, '<h2>$1</h2>');
        html = html.replace(/^# (.*$)/gim, '<h1>$1</h1>');
        html = html.replace(/\n\n/g, '</p><p>');
        html = html.replace(/\n/g, '<br/>');
        return `<p>${html}</p>`;
      };

      const htmlContent = `
        <!DOCTYPE html>
        <html>
          <head>
            <meta charset="utf-8" />
            <title>${escapeHtml(title)} - PDF Export</title>
            <style>
              @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Fira+Code:wght@400;500&display=swap');
              @page {
                size: A4;
                margin: 15mm;
              }
              * { box-sizing: border-box; }
              body {
                font-family: 'Inter', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
                color: #0f172a;
                background: #ffffff;
                line-height: 1.6;
                font-size: 13px;
                padding: 24px;
                margin: 0;
              }
              .header {
                border-bottom: 2px solid #e2e8f0;
                padding-bottom: 16px;
                margin-bottom: 24px;
              }
              .brand {
                font-size: 11px;
                font-weight: 700;
                color: #2563eb;
                text-transform: uppercase;
                letter-spacing: 0.1em;
                margin-bottom: 4px;
              }
              .title {
                font-size: 22px;
                font-weight: 700;
                color: #0f172a;
                margin: 0 0 8px 0;
              }
              .meta {
                font-size: 11px;
                color: #64748b;
              }
              .message {
                margin-bottom: 20px;
                padding: 16px 20px;
                border-radius: 12px;
                page-break-inside: avoid;
              }
              .message.user {
                background-color: #f1f5f9;
                border-left: 4px solid #3b82f6;
              }
              .message.assistant {
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-left: 4px solid #10b981;
              }
              .role {
                font-size: 11px;
                font-weight: 700;
                text-transform: uppercase;
                letter-spacing: 0.05em;
                margin-bottom: 8px;
              }
              .role.user { color: #2563eb; }
              .role.assistant { color: #059669; }
              .content p { margin: 0 0 10px 0; }
              .content p:last-child { margin-bottom: 0; }
              h1, h2, h3 { color: #0f172a; margin-top: 16px; margin-bottom: 8px; }
              h1 { font-size: 18px; }
              h2 { font-size: 16px; }
              h3 { font-size: 14px; }
              pre {
                background: #0f172a;
                color: #f8fafc;
                padding: 12px 16px;
                border-radius: 8px;
                font-family: 'Fira Code', monospace;
                font-size: 12px;
                overflow-x: auto;
                white-space: pre-wrap;
                word-break: break-all;
                margin: 12px 0;
              }
              code {
                font-family: 'Fira Code', monospace;
                background: #e2e8f0;
                color: #0f172a;
                padding: 2px 6px;
                border-radius: 4px;
                font-size: 12px;
              }
              pre code {
                background: transparent;
                padding: 0;
                color: inherit;
              }
              @media print {
                body { padding: 0; }
                .message { page-break-inside: avoid; }
              }
            </style>
          </head>
          <body>
            <div class="header">
              <div class="brand">openChat AI</div>
              <h1 class="title">${escapeHtml(title)}</h1>
              <div class="meta">Exported: ${formattedDate}</div>
            </div>
            ${visible.map((m) => `
              <div class="message ${m.role}">
                <div class="role ${m.role}">${m.role === 'user' ? 'You' : 'Assistant'}</div>
                <div class="content">${formatContent(m.content)}</div>
              </div>
            `).join('')}
            <script>
              window.onload = function() {
                setTimeout(function() {
                  window.print();
                }, 300);
              };
            </script>
          </body>
        </html>
      `;

      printWindow.document.write(htmlContent);
      printWindow.document.close();
      return;
    }

    if (format === 'markdown') {
      content  = `# ${title}\n\n*Exported: ${new Date().toLocaleString()}*\n\n---\n\n`;
      visible.forEach((m) => {
        content += m.role === 'user' ? `**You:**\n${m.content}\n\n---\n\n` : `**Assistant:**\n${m.content}\n\n---\n\n`;
      });
      filename = `chat-${Date.now()}.md`; mimeType = 'text/markdown';
    } else if (format === 'json') {
      content  = JSON.stringify({ title, exported_at: new Date().toISOString(), messages: visible }, null, 2);
      filename = `chat-${Date.now()}.json`; mimeType = 'application/json';
    } else {
      content  = `${title}\nExported: ${new Date().toLocaleString()}\n\n`;
      visible.forEach((m) => { content += `${m.role === 'user' ? 'You' : 'Assistant'}:\n${m.content}\n\n`; });
      filename = `chat-${Date.now()}.txt`; mimeType = 'text/plain';
    }

    const blob = new Blob([content], { type: mimeType });
    const url  = URL.createObjectURL(blob);
    const a    = document.createElement('a');
    a.href = url; a.download = filename; a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div
      className="flex-1 min-h-0 w-full flex overflow-hidden relative"
      role="main"
    >
      {/* Toast container — sits above everything */}
      <ToastContainer toasts={toasts} onRemove={removeToast} />

      {/* Keyboard shortcuts & global search modals */}
      <KeyboardShortcutsModal open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} />
      <GlobalSearch open={globalSearchOpen} onClose={() => setGlobalSearchOpen(false)} chats={chats} onSelectChat={(id) => { setActiveChatId(id); navigate(`/c/${id}`); setMobileNavOpen(false); }} />

      {/* ══════════ CONVERSATION SIDEBAR ══════════ */}
      {mobileNavOpen && (
        <button
          type="button"
          aria-label="Close navigation"
          onClick={() => setMobileNavOpen(false)}
          className="fixed inset-0 z-40 bg-black/55 backdrop-blur-[2px] lg:hidden"
        />
      )}
      <aside
        className={`fixed inset-y-0 left-0 z-50 flex w-[min(86vw,300px)] transform flex-col border-r border-border/80 bg-surface shadow-2xl transition-all duration-200 lg:relative lg:inset-auto lg:z-[1] lg:h-full lg:translate-x-0 lg:shadow-none lg:w-[var(--sidebar-width)] select-none ${mobileNavOpen ? 'translate-x-0' : '-translate-x-full'}`}
        style={{ '--sidebar-width': convoOpen ? '280px' : '58px' } as React.CSSProperties}
        aria-label="Conversations"
      >
        {convoOpen ? (
          <>
            {/* Top Area: Header, New Chat, Quick Features */}
            <div className="p-3 space-y-2 flex-shrink-0 bg-surface">
              {/* Header: Omni Branding Logo & Search / Collapse controls */}
              <div className="flex items-center justify-between px-1 py-1">
                <Tooltip content="openChat AI" side="bottom">
                  <button onClick={() => setConvoOpen(true)} className="flex items-center gap-2 outline-none">
                    <Logo size={22} collapsed />
                  </button>
                </Tooltip>

                <div className="flex items-center gap-0.5">
                  <Tooltip content="Search conversations" side="bottom">
                    <button
                      onClick={() => {
                        const inputEl = document.querySelector('input[placeholder="Search conversations..."]') as HTMLInputElement;
                        inputEl?.focus();
                      }}
                      className="p-1.5 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-2 transition-all duration-150"
                      aria-label="Search"
                    >
                      <Search className="w-4 h-4" />
                    </button>
                  </Tooltip>

                  <Tooltip content="Collapse sidebar" side="bottom">
                    <button
                      onClick={() => setConvoOpen(false)}
                      className="hidden lg:flex p-1.5 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-2 transition-all duration-150"
                      aria-label="Collapse"
                    >
                      <ChevronLeft className="w-4 h-4" />
                    </button>
                  </Tooltip>
                  <button
                    type="button"
                    onClick={() => setMobileNavOpen(false)}
                    className="flex lg:hidden p-1.5 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-2 transition-all duration-150"
                    aria-label="Close navigation"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>
              </div>

              {/* New Chat Button */}
              <button
                onClick={handleCreateChat}
                className="w-full flex items-center justify-between px-3 py-2.5 rounded-[14px] bg-surface-2 hover:bg-surface-3 text-foreground text-sm font-semibold transition-all duration-150 active:scale-[0.98] border border-border/60 shadow-sm"
              >
                <div className="flex items-center gap-2.5">
                  <SquarePen className="w-4 h-4 text-foreground-2" />
                  <span>New chat</span>
                </div>
              </button>

              {/* Inline Search Input */}
              <div className="relative w-full pt-1">
                <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-foreground-3 pointer-events-none" />
                <input
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Search conversations..."
                  className="w-full bg-surface-2/80 border border-border/60 hover:border-border focus:border-accent/40 rounded-[12px] pl-9 pr-7 py-1.5 text-xs text-foreground placeholder:text-foreground-3/70 focus:outline-none transition-all duration-150"
                />
                {searchQuery && (
                  <button
                    onClick={() => setSearchQuery('')}
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 p-0.5 rounded-full text-foreground-3 hover:text-foreground"
                  >
                    <X className="w-3 h-3" />
                  </button>
                )}
              </div>

              {/* Omni Quick Navigation Features */}
              <div className="space-y-0.5 pt-1">
                <button
                  onClick={() => { setFilesModalOpen(true); setMobileNavOpen(false); }}
                  className="w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150 text-left"
                >
                  <Folder className="w-4 h-4 text-foreground-3" />
                  <span>Workspace Files</span>
                </button>

                <button
                  onClick={() => { toggleDeveloperMode(); setMobileNavOpen(false); }}
                  className="w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150 text-left"
                >
                  <SquareTerminal className="w-4 h-4 text-foreground-3" />
                  <span>Developer HUD</span>
                  {developerMode && (
                    <span className="text-[9px] font-bold text-accent uppercase bg-accent/10 px-1.5 py-0.5 rounded-full ml-auto">
                      ON
                    </span>
                  )}
                </button>

                <button
                  onClick={() => { navigate('/analytics'); setMobileNavOpen(false); }}
                  className="w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150 text-left"
                >
                  <BarChart2 className="w-4 h-4 text-foreground-3" />
                  <span>Analytics</span>
                </button>
              </div>
            </div>

            {/* Conversation List Container */}
            <div className="flex-1 overflow-y-auto custom-sidebar-scrollbar py-2">
              {/* Group: Pinned */}
              {pinnedList.length > 0 && (
                <div className="mb-3">
                  <div className="px-3 pt-1 pb-1 text-[11px] font-semibold text-foreground-2 opacity-80 select-none">
                    Pinned
                  </div>
                  <div className="space-y-0.5 px-2 mt-0.5">
                    {pinnedList.map((c) => renderChatRow(c, true))}
                  </div>
                </div>
              )}

              {/* Group: Today */}
              {todayList.length > 0 && (
                <div className="mb-3">
                  <div className="px-3 pt-1 pb-1 text-[11px] font-semibold text-foreground-2 opacity-80 select-none">
                    Today
                  </div>
                  <div className="space-y-0.5 px-2 mt-0.5">
                    {todayList.map((c) => renderChatRow(c))}
                  </div>
                </div>
              )}

              {/* Group: Yesterday */}
              {yesterdayList.length > 0 && (
                <div className="mb-3">
                  <div className="px-3 pt-1 pb-1 text-[11px] font-semibold text-foreground-2 opacity-80 select-none">
                    Yesterday
                  </div>
                  <div className="space-y-0.5 px-2 mt-0.5">
                    {yesterdayList.map((c) => renderChatRow(c))}
                  </div>
                </div>
              )}

              {/* Group: Last 7 Days */}
              {last7DaysList.length > 0 && (
                <div className="mb-3">
                  <div className="px-3 pt-1 pb-1 text-[11px] font-semibold text-foreground-2 opacity-80 select-none">
                    Last 7 Days
                  </div>
                  <div className="space-y-0.5 px-2 mt-0.5">
                    {last7DaysList.map((c) => renderChatRow(c))}
                  </div>
                </div>
              )}

              {/* Group: Older */}
              {olderList.length > 0 && (
                <div className="mb-3">
                  <div className="px-3 pt-1 pb-1 text-[11px] font-semibold text-foreground-2 opacity-80 select-none">
                    Older
                  </div>
                  <div className="space-y-0.5 px-2 mt-0.5">
                    {olderList.map((c) => renderChatRow(c))}
                  </div>
                </div>
              )}

              {filteredChats.length === 0 && (
                <div className="py-12 text-center text-foreground-3 text-xs">
                  {searchQuery ? 'No conversations found' : 'No conversations yet'}
                </div>
              )}
            </div>
          </>
        ) : (
          /* Collapsed state — clean, compact toolbar without vertical list of chat icons */
          <div className="flex-1 flex flex-col items-center py-3 px-1.5 gap-3">
            <Tooltip content="Expand Sidebar" side="right">
              <button
                onClick={() => setConvoOpen(true)}
                className="p-2 rounded-xl text-foreground-3 hover:text-foreground hover:bg-surface-2 transition-all duration-150"
                aria-label="Expand"
              >
                <Logo size={22} collapsed />
              </button>
            </Tooltip>

            <Tooltip content="New Chat" side="right">
              <button
                onClick={handleCreateChat}
                aria-label="New Chat"
                className="w-9 h-9 rounded-xl flex items-center justify-center bg-surface-2 text-foreground hover:bg-surface-3 transition-all duration-150"
              >
                <SquarePen className="w-4 h-4 text-foreground" />
              </button>
            </Tooltip>

            <Tooltip content="Workspace Files" side="right">
              <button
                onClick={() => { setFilesModalOpen(true); setMobileNavOpen(false); }}
                aria-label="Files"
                className="w-9 h-9 rounded-xl flex items-center justify-center text-foreground-3 hover:text-foreground hover:bg-surface-2 transition-all duration-150"
              >
                <Folder className="w-4 h-4" />
              </button>
            </Tooltip>

            <Tooltip content="Developer HUD" side="right">
              <button
                onClick={() => { toggleDeveloperMode(); setMobileNavOpen(false); }}
                aria-label="Dev HUD"
                className={`w-9 h-9 rounded-xl flex items-center justify-center transition-all duration-150 ${
                  developerMode ? 'bg-accent/10 text-accent' : 'text-foreground-3 hover:text-foreground hover:bg-surface-2'
                }`}
              >
                <SquareTerminal className="w-4 h-4" />
              </button>
            </Tooltip>

            <Tooltip content="Analytics" side="right">
              <button
                onClick={() => { navigate('/analytics'); setMobileNavOpen(false); }}
                aria-label="Analytics"
                className="w-9 h-9 rounded-xl flex items-center justify-center text-foreground-3 hover:text-foreground hover:bg-surface-2 transition-all duration-150"
              >
                <BarChart2 className="w-4 h-4" />
              </button>
            </Tooltip>

            {/* ── Proactive Intelligence Bell ── */}
            <div className="relative flex items-center justify-center w-9 h-9">
              <NotificationBell />
            </div>
          </div>
        )}

        {/* Footer: User account section at bottom */}
        <div className="border-t border-border/60 p-2 flex-shrink-0 bg-surface">
          <div className="relative w-full">
            <Tooltip content={!convoOpen ? (user?.full_name || user?.email || 'Account') : undefined} side="right">
              <button
                onClick={() => setShowUserMenu(!showUserMenu)}
                aria-label="User menu"
                aria-expanded={showUserMenu}
                className={`w-full flex items-center justify-between rounded-[14px] transition-all duration-150 hover:bg-surface-2
                  ${convoOpen ? 'px-2.5 py-2' : 'p-2 justify-center'}`}
              >
                <div className="flex items-center gap-3 min-w-0 flex-1">
                  {/* Avatar */}
                  <div className="w-8 h-8 rounded-full bg-surface-3 border border-border-2 flex items-center justify-center text-foreground font-bold text-xs flex-shrink-0 select-none shadow-sm">
                    {userInitial}
                  </div>
                  {convoOpen && (
                    <div className="min-w-0 flex-1 text-left">
                      <p className="text-xs font-semibold truncate leading-tight text-foreground">{user?.full_name || 'User'}</p>
                      <p className="text-[10px] text-foreground-3 truncate leading-none mt-0.5">{user?.email || 'Account'}</p>
                    </div>
                  )}
                </div>

                {convoOpen && (
                  <MoreHorizontal className="w-4 h-4 text-foreground-3 flex-shrink-0" />
                )}
              </button>
            </Tooltip>

            {/* User Dropdown menu */}
            {showUserMenu && (
              <>
                <div className="fixed inset-0 z-40" onClick={() => setShowUserMenu(false)} />
                <div
                  className={`absolute ${convoOpen ? 'left-0' : 'left-full ml-2'} bottom-full mb-2 w-48 bg-surface border border-border-2 rounded-2xl shadow-2xl p-1.5 z-50 animate-scale-in space-y-0.5`}
                  style={{ animationDuration: '180ms' }}
                >
                  <button
                    onClick={() => { navigate('/resume'); setShowUserMenu(false); setMobileNavOpen(false); }}
                    className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150"
                  >
                    <FileText className="w-4 h-4 text-violet-400" />
                    <span className="flex items-center gap-1">
                      <span>Resume Builder</span>
                      <span className="px-1.5 py-0.2 text-[9px] font-bold bg-violet-500/20 text-violet-300 rounded border border-violet-500/30">AI</span>
                    </span>
                  </button>
                  <button
                    onClick={() => { navigate('/settings'); setShowUserMenu(false); setMobileNavOpen(false); }}
                    className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150"
                  >
                    <Settings className="w-4 h-4 text-foreground-3" />
                    <span>Settings</span>
                  </button>
                  <div className="my-1 border-t border-border/60" />
                  <button
                    onClick={() => { setShowUserMenu(false); void performLogout(navigate); }}
                    className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-rose-400 hover:text-rose-300 hover:bg-rose-500/10 transition-all duration-150"
                  >
                    <LogOut className="w-4 h-4 text-rose-400" />
                    <span>Logout</span>
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      </aside>

      {/* ══════════ MAIN CHAT ══════════ */}
      <div className="flex-1 flex flex-col min-w-0 overflow-x-hidden relative bg-background">

        {/* Toolbar */}
        <header className="h-[var(--header-height)] px-4 flex items-center justify-between bg-background flex-shrink-0 z-30 relative">
          <div className="flex items-center gap-2.5 min-w-0">
            <button
              onClick={() => { setConvoOpen(true); setMobileNavOpen(true); }}
              className="lg:hidden p-1.5 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-2"
              aria-label="Open navigation"
              aria-expanded={mobileNavOpen}
            >
              <MessageSquare className="w-4 h-4" />
            </button>
            {/* Model Dropdown Selection (Top Left) */}
            <div className="relative">
              <button 
                onClick={() => {
                  setModelDropdownOpen((v) => !v);
                  setModelSearchQuery('');
                }}
                className="flex items-center gap-1 px-1 py-1 rounded-lg text-xs font-semibold text-white/90 hover:text-white transition-all duration-150 active:scale-[0.97] outline-none"
              >
                {currentModel.icon && <currentModel.icon className="w-3.5 h-3.5 text-accent flex-shrink-0" />}
                <span className="truncate max-w-[180px] sm:max-w-[220px] tracking-tight text-xs font-semibold text-white">{currentModel.name || 'Model'}</span>
                <ChevronDown className={`w-3.5 h-3.5 text-foreground-3 transition-transform duration-200 flex-shrink-0 ${modelDropdownOpen ? 'rotate-180 text-foreground' : ''}`} />
              </button>

              {modelDropdownOpen && (
                <>
                  <div className="fixed inset-0 z-40" onClick={() => setModelDropdownOpen(false)} />
                  <div className="absolute left-0 top-full mt-2 w-[230px] bg-[#18181b] border border-white/10 rounded-2xl shadow-[0_16px_48px_rgba(0,0,0,0.85)] p-1.5 z-50 animate-scale-in flex flex-col gap-1 overflow-hidden">
                    
                    {/* Header with Search Input */}
                    <div className="p-1 space-y-1.5 border-b border-white/10 pb-2">
                      <div className="flex items-center justify-between px-1">
                        <span className="text-[9px] font-bold text-white/50 uppercase tracking-wider">Models</span>
                        <span className="text-[9px] font-medium text-white/70 bg-white/10 px-1.5 py-0.2 rounded-full">{models.length}</span>
                      </div>
                      {models.length > 5 && (
                        <div className="relative">
                          <Search className="w-3 h-3 absolute left-2 top-1/2 -translate-y-1/2 text-white/40 pointer-events-none" />
                          <input 
                            type="text"
                            value={modelSearchQuery}
                            onChange={(e) => setModelSearchQuery(e.target.value)}
                            placeholder="Filter models..."
                            className="w-full bg-[#27272a] border border-white/10 rounded-lg pl-7 pr-2 py-1 text-[11px] text-white placeholder:text-white/40 focus:outline-none focus:border-white/30"
                            autoFocus
                          />
                        </div>
                      )}
                    </div>

                    {/* Scrollable Model List (Inside isolated overflow container to prevent scrollbar bleed) */}
                    <div className="max-h-[220px] overflow-y-auto pr-0.5 space-y-0.5 custom-scrollbar">
                      {models.length === 0 ? (
                        <div className="px-3 py-3 text-center text-xs text-foreground-3 italic">
                          No verified models.<br/>
                          <button 
                            onClick={() => { setModelDropdownOpen(false); navigate('/settings?tab=models'); setMobileNavOpen(false); }}
                            className="mt-1.5 text-[10px] font-semibold text-accent hover:underline not-italic"
                          >
                            Add API Keys →
                          </button>
                        </div>
                      ) : (
                        models
                          .filter(m => m.name.toLowerCase().includes(modelSearchQuery.toLowerCase()) || m.provider.toLowerCase().includes(modelSearchQuery.toLowerCase()))
                          .map((m) => {
                            const IconComponent = m.icon;
                            const isSelected = m.id === activeModel;
                            return (
                              <button
                                key={m.id}
                                onClick={() => {
                                  setActiveModel(m.id);
                                  setModelDropdownOpen(false);
                                }}
                                className={`w-full flex items-center justify-between gap-2 px-2 py-1.5 rounded-lg text-left transition-all duration-150 group ${
                                  isSelected 
                                    ? 'bg-white/10 text-white font-semibold' 
                                    : 'text-white/70 hover:text-white hover:bg-white/5'
                                }`}
                              >
                                <div className="flex items-center gap-2 min-w-0 flex-1">
                                  {IconComponent && (
                                    <IconComponent className={`w-3.5 h-3.5 flex-shrink-0 transition-colors ${isSelected ? 'text-accent' : 'text-white/50 group-hover:text-white'}`} />
                                  )}
                                  <div className="min-w-0 flex-1">
                                    <div className="text-[11px] truncate leading-tight font-medium text-white">{m.name}</div>
                                    <div className="text-[8.5px] text-white/50 font-normal truncate mt-0.5">{m.provider}</div>
                                  </div>
                                </div>
                                {isSelected && <Check className="w-3 h-3 text-accent flex-shrink-0 stroke-[2.5]" />}
                              </button>
                            );
                          })
                      )}
                    </div>
                  </div>
                </>
              )}
            </div>

            {/* Search Strategy Dropdown */}
            <div className="relative">
              <button 
                onClick={() => setSearchDropdownOpen((v) => !v)}
                className="flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-medium text-foreground-2 hover:text-foreground bg-surface-2/60 hover:bg-surface-2 border border-border/50 transition-all duration-150 active:scale-[0.97] outline-none"
                title="Select search & retrieval strategy"
              >
                <span className="text-xs">{currentSearchModeObj.icon}</span>
                <span className="truncate max-w-[100px] sm:max-w-[120px] tracking-tight">{currentSearchModeObj.label}</span>
                <ChevronDown className={`w-3 h-3 text-foreground-3 transition-transform duration-200 flex-shrink-0 ${searchDropdownOpen ? 'rotate-180 text-foreground' : ''}`} />
              </button>

              {searchDropdownOpen && (
                <>
                  <div className="fixed inset-0 z-40" onClick={() => setSearchDropdownOpen(false)} />
                  <div className="absolute left-0 top-full mt-1.5 w-[170px] bg-[#141416]/95 backdrop-blur-xl border border-white/[0.09] rounded-xl shadow-[0_16px_36px_rgba(0,0,0,0.65)] p-1 z-50 animate-scale-in flex flex-col gap-0.5">
                    <div className="px-2 py-1 text-[9px] font-semibold text-white/40 uppercase tracking-wider border-b border-white/[0.06] mb-0.5">
                      Strategy
                    </div>
                    {SEARCH_STRATEGIES.map((mode) => {
                      const isSelected = searchMode === mode.id;
                      return (
                        <button
                          key={mode.id}
                          onClick={() => {
                            setSearchMode(mode.id as any);
                            setSearchDropdownOpen(false);
                          }}
                          className={`w-full flex items-center justify-between gap-2 px-2 py-1.5 rounded-lg text-left transition-all duration-150 ${
                            isSelected
                              ? 'bg-white/10 text-white font-medium'
                              : 'text-white/70 hover:text-white hover:bg-white/[0.06]'
                          }`}
                        >
                          <div className="flex items-center gap-2 min-w-0">
                            <span className="text-xs flex-shrink-0">{mode.icon}</span>
                            <span className="text-xs truncate">{mode.label}</span>
                          </div>
                          {isSelected && <Check className="w-3.5 h-3.5 text-blue-400 flex-shrink-0 stroke-[2.5]" />}
                        </button>
                      );
                    })}
                  </div>
                </>
              )}
            </div>
          </div>

          <div className="flex items-center gap-1.5 flex-shrink-0">
            {/* ── Notification Bell in Header ── */}
            <div className="relative flex items-center justify-center">
              <NotificationBell placement="header" />
            </div>

            {/* ── Follow-ups trigger ── */}
            {messages.filter((m) => m.role === 'user').length > 0 && (
              <div
                className="followups-wrap"
                onMouseEnter={() => {
                  if (popupLeaveTimer.current) { clearTimeout(popupLeaveTimer.current); popupLeaveTimer.current = null; }
                  setQuestionsPopupOpen(true);
                }}
                onMouseLeave={() => {
                  popupLeaveTimer.current = setTimeout(() => setQuestionsPopupOpen(false), 180);
                }}
              >
                <button
                  className={`followups-btn ${questionsPopupOpen ? 'active' : ''}`}
                  aria-label="Follow-ups navigator"
                >
                  <span className="followups-lines">
                    <span />
                    <span />
                    <span />
                  </span>
                </button>

                {questionsPopupOpen && (
                  <div className="followups-popup">
                    <div className="followups-popup-header">?</div>
                    <div className="followups-popup-list">
                      {userQuestions.map((q) => {
                        const cleanText = q.content
                          .replace(/&#x27;/g, "'")
                          .replace(/&quot;/g, '"')
                          .replace(/&amp;/g, '&')
                          .replace(/&#39;/g, "'");
                        return (
                          <button
                            key={q.id}
                            className={`followups-popup-item ${highlightedMsgId === q.id ? 'highlighted' : ''}`}
                            onClick={() => {
                              jumpToMessage(q.id);
                              setQuestionsPopupOpen(false);
                            }}
                          >
                            {cleanText}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            )}

            {/* Single three-dot dropdown — contains Dev HUD, Share, Export, and chat actions */}
            {activeChat && (
              <div className="relative">
                <Tooltip content="More options" side="bottom">
                  <button onClick={() => setMenuOpen((v) => !v)}
                    className={`flex items-center justify-center w-8 h-8 rounded-lg text-xs transition-all duration-150 ${
                      menuOpen 
                        ? 'text-white' 
                        : 'text-foreground-3 hover:text-white'
                    }`}
                    aria-label="More actions">
                    <MoreHorizontal className="w-4 h-4" />
                  </button>
                </Tooltip>

                {menuOpen && (
                  <>
                    <div className="fixed inset-0 z-40 bg-black/20 backdrop-blur-[1px] animate-fade-in" onClick={() => setMenuOpen(false)} />
                    <div className="more-options-popup animate-popover-in z-50 w-72 p-2 space-y-0.5">

                      {/* ── Dev HUD ── */}
                      <button onClick={() => { toggleDeveloperMode(); setMenuOpen(false); }}
                        className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-left text-xs font-medium transition-all duration-150 ${
                          developerMode
                            ? 'text-accent bg-accent/10 hover:bg-accent/15'
                            : 'text-foreground-2 hover:text-foreground hover:bg-surface-2'
                        }`}>
                        <Terminal className="w-4 h-4 text-foreground-3" />
                        <span className="flex-1">Developer HUD</span>
                        {developerMode && <span className="text-[9px] font-bold text-accent uppercase bg-accent/10 px-1.5 py-0.5 rounded-full">ON</span>}
                      </button>

                      <div className="h-[1px] bg-border/60 my-1" />

                      {/* ── Share panel ── */}
                      <div className="px-3 py-2.5 space-y-3">
                        <div className="flex items-center gap-2">
                          <Share2 className="w-3.5 h-3.5 text-foreground-3" />
                          <span className="text-xs font-semibold text-foreground">Share conversation</span>
                        </div>

                        {/* Static share toggle */}
                        <div className="space-y-2">
                          <div className="flex items-center justify-between py-1.5 px-3 rounded-xl bg-surface-2 border border-border">
                            <div>
                              <div className="text-[10px] font-medium text-foreground-2">Enable public link</div>
                              <div className="text-[9px] text-foreground-3">Snapshot of current messages</div>
                            </div>
                            <button type="button" onClick={() => handleToggleShare(activeChat.id, !activeChat.is_shared, false)}
                              className={`w-8 h-4 rounded-full transition-colors relative flex items-center ${
                                activeChat.is_shared && !activeChat.is_live_share ? 'bg-accent' : 'bg-surface-3'
                              }`}>
                              <span className={`w-3.5 h-3.5 rounded-full bg-white transition-transform ${
                                activeChat.is_shared && !activeChat.is_live_share ? 'translate-x-4' : 'translate-x-0.5'
                              }`} />
                            </button>
                          </div>

                          {/* Live share toggle */}
                          <div className="flex items-center justify-between py-1.5 px-3 rounded-xl bg-surface-2 border border-border">
                            <div>
                              <div className="flex items-center gap-1.5">
                                <div className="text-[10px] font-medium text-foreground-2">Live share</div>
                                <span className="text-[8px] font-bold text-emerald-400 uppercase bg-emerald-400/10 px-1.5 py-0.5 rounded-full">New</span>
                              </div>
                              <div className="text-[9px] text-foreground-3">Viewers see future messages too</div>
                            </div>
                            <button type="button" onClick={() => handleToggleShare(activeChat.id, !activeChat.is_live_share, !activeChat.is_live_share)}
                              className={`w-8 h-4 rounded-full transition-colors relative flex items-center ${
                                activeChat.is_live_share ? 'bg-emerald-500' : 'bg-surface-3'
                              }`}>
                              <span className={`w-3.5 h-3.5 rounded-full bg-white transition-transform ${
                                activeChat.is_live_share ? 'translate-x-4' : 'translate-x-0.5'
                              }`} />
                            </button>
                          </div>
                        </div>

                        {/* Shareable link — shown when either share mode is active */}
                        {activeChat.is_shared && activeChat.share_id && (
                          <div className="space-y-1 animate-slide-up">
                            <div className="flex items-center gap-1">
                              {activeChat.is_live_share
                                ? <><div className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" /><span className="text-[9px] text-emerald-400 font-semibold">LIVE</span></>
                                : <><Lock className="w-3 h-3 text-amber-400" /><span className="text-[9px] text-amber-400 font-semibold">SNAPSHOT</span></>
                              }
                            </div>
                            <div className="flex gap-1.5">
                              <input readOnly value={`${window.location.origin}/share/${activeChat.share_id}`}
                                className="flex-1 bg-surface-2 border border-border rounded-lg px-2 py-1 text-[10px] text-foreground font-mono focus:outline-none" />
                              <button onClick={() => {
                                navigator.clipboard.writeText(`${window.location.origin}/share/${activeChat.share_id}`);
                                setCopiedShareLink(true);
                                setTimeout(() => setCopiedShareLink(false), 2000);
                              }} className="px-2.5 py-1 bg-accent text-white rounded-lg text-[10px] font-semibold flex items-center gap-1">
                                {copiedShareLink ? <Check className="w-3 h-3" /> : <Copy className="w-3 h-3" />}
                                {copiedShareLink ? 'Copied' : 'Copy'}
                              </button>
                            </div>
                          </div>
                        )}
                      </div>

                      <div className="h-[1px] bg-border/60 my-1" />

                      {/* ── Export ── */}
                      {messages.filter((m) => m.role !== 'system').length > 0 && (
                        <>
                          <button onClick={() => { setMenuOpen(false); handleExport('pdf'); }}
                            className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-left text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150">
                            <Download className="w-4 h-4 text-foreground-3" />
                            <span className="flex-1">Export as PDF</span>
                            <span className="text-[9px] text-foreground-3">.pdf</span>
                          </button>
                          <button onClick={() => { setMenuOpen(false); handleExport('markdown'); }}
                            className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-left text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150">
                            <FileText className="w-4 h-4 text-foreground-3" />
                            <span className="flex-1">Export as Markdown</span>
                            <span className="text-[9px] text-foreground-3">.md</span>
                          </button>
                          <button onClick={() => { setMenuOpen(false); handleExport('json'); }}
                            className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-left text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150">
                            <FileJson className="w-4 h-4 text-foreground-3" />
                            <span className="flex-1">Export as JSON</span>
                            <span className="text-[9px] text-foreground-3">.json</span>
                          </button>
                          <div className="h-[1px] bg-border/60 my-1" />
                        </>
                      )}

                      {/* ── Chat actions ── */}
                      <button onClick={() => { setMenuOpen(false); setFilesModalOpen(true); }}
                        className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-left text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150">
                        <Files className="w-4 h-4 text-foreground-3" />
                        <span className="flex-1">View files in chat</span>
                        {chatDocuments.length > 0 && (
                          <span className="bg-accent/15 text-accent px-1.5 py-0.5 rounded-full text-[9px] font-semibold border border-accent/20">
                            {chatDocuments.length}
                          </span>
                        )}
                      </button>

                      <button onClick={() => { setMenuOpen(false); togglePinChat(activeChat.id); }}
                        className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-left text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150">
                        <Pin className={`w-4 h-4 text-foreground-3 ${pinnedChats.includes(activeChat.id) ? 'fill-foreground-3' : ''}`} />
                        <span>{pinnedChats.includes(activeChat.id) ? 'Unpin chat' : 'Pin chat'}</span>
                      </button>

                      <button onClick={() => { setMenuOpen(false); toggleArchiveChat(activeChat.id); }}
                        className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-left text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150">
                        <Archive className="w-4 h-4 text-foreground-3" />
                        <span>{archivedChats.includes(activeChat.id) ? 'Unarchive' : 'Archive'}</span>
                      </button>

                      <div className="h-[1px] bg-border/60 my-1" />

                      <button onClick={() => { setMenuOpen(false); handleDeleteChat(activeChat.id); }}
                        className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-left text-xs font-semibold text-red-500 hover:text-red-400 hover:bg-red-500/10 transition-all duration-150">
                        <Trash2 className="w-4 h-4" />
                        <span>Delete</span>
                      </button>
                    </div>
                  </>
                )}
              </div>
            )}
          </div>
        </header>

        {messagesLoading ? (
          /* ── LOADING STATE: skeleton while fetching history ── */
          <div className="flex-1 overflow-y-auto px-4 py-8">
            <div className="max-w-chat mx-auto space-y-6">
              {[...Array(5)].map((_, i) => (
                <div key={i} className={`flex items-end gap-3 ${i % 2 === 0 ? 'justify-end' : 'justify-start'}`}>
                  {i % 2 !== 0 && <div className="w-8 h-8 rounded-xl bg-surface-2 animate-pulse flex-shrink-0" />}
                  <div
                    className="rounded-2xl bg-surface-2 animate-pulse"
                    style={{ width: `${140 + (i * 53) % 180}px`, height: `${36 + (i * 17) % 28}px`, animationDelay: `${i * 80}ms` }}
                  />
                  {i % 2 === 0 && <div className="w-8 h-8 rounded-xl bg-surface-2 animate-pulse flex-shrink-0" style={{ animationDelay: `${i * 80}ms` }} />}
                </div>
              ))}
            </div>
          </div>
        ) : historyError ? (
          /* ── ERROR STATE: Error message & retry button ── */
          <div className="flex-1 flex flex-col items-center justify-center p-6 text-center">
            <div className="p-6 rounded-2xl bg-destructive/10 border border-destructive/20 max-w-md space-y-4 shadow-lg backdrop-blur-sm">
              <div className="w-12 h-12 rounded-2xl bg-destructive/20 text-destructive flex items-center justify-center mx-auto shadow-inner">
                <AlertCircle className="w-6 h-6" />
              </div>
              <div className="space-y-1">
                <h3 className="font-semibold text-lg text-foreground">Failed to Load Conversation</h3>
                <p className="text-xs text-muted-foreground leading-relaxed">{historyError}</p>
              </div>
              <button
                onClick={() => setHistoryRetryCount((c) => c + 1)}
                className="px-5 py-2.5 rounded-xl bg-primary text-primary-foreground font-medium text-sm hover:opacity-90 transition-all flex items-center justify-center gap-2 mx-auto shadow-md hover:shadow-lg active:scale-95"
              >
                <RefreshCw className="w-4 h-4" /> Retry Loading History
              </button>
            </div>
          </div>
        ) : messages.length === 0 ? (
          /* ── EMPTY STATE: welcome + centered input ── */
          <div className="flex-1 flex flex-col items-center justify-center px-4 py-8 overflow-x-hidden overflow-y-auto relative">
            {/* Ambient glow orbs */}
            <div className="welcome-orb welcome-orb-1" aria-hidden />
            <div className="welcome-orb welcome-orb-2" aria-hidden />
            <div className="w-full max-w-chat flex flex-col items-center gap-7 relative z-10">
              <div className="welcome-content flex flex-col items-center mb-1">
                <div className="mb-3 inline-flex items-center gap-2 rounded-full border border-white/[0.08] bg-white/[0.035] px-3 py-1.5 text-[10px] font-semibold uppercase tracking-[0.16em] text-foreground-3 shadow-[0_6px_24px_rgba(0,0,0,0.12)]">
                  <Sparkles className="h-3.5 w-3.5 text-accent" />
                  Your AI workspace
                </div>
                <h2 className="welcome-headline">{greeting}</h2>
                <p className="mt-2 max-w-md text-sm leading-6 text-foreground-3">Ask a question, bring in a document, or start a multi-step task.</p>
              </div>

              {/* Centered input form */}
              <div className="w-full space-y-3.5">
                <MissionModeBanner
                  isActive={missionModeEnabled || isMissionActive}
                  status={mission.status}
                  agentSteps={mission.agentSteps}
                  critcResult={mission.critcResult}
                  hitlRequest={mission.hitlRequest}
                  artifactCount={mission.artifacts.length}
                  error={mission.error}
                  missionId={mission.missionId}
                  onToggle={() => setMissionModeEnabled((current) => !current)}
                  onApprove={handleMissionApprove}
                  onReject={handleMissionReject}
                  onDismiss={() => { resetMission(); setMissionModeEnabled(false); }}
                />

                <ChatInput
                  ref={chatInputRef}
                  key={activeChatId ?? 'new'}
                  onSend={(text, images, attachedFiles) => handleSendMessage(text, images, attachedFiles ?? [])}
                  isLocked={isLocked}
                  isStreaming={isStreaming}
                  onStop={handleStopGeneration}
                  activeModel={activeModel}
                  placeholder={missionModeEnabled ? 'Describe a multi-step task for Mission Mode...' : 'Ask anything — web, docs, code, analysis...'}
                  className="w-full"
                  chats={chats}
                  connectedChat={connectedChat}
                  onSelectConnectedChat={setConnectedChat}
                />

                {/* Workspace shortcuts */}
                <div className="mx-auto grid w-full max-w-2xl grid-cols-2 gap-2.5 pt-1 sm:grid-cols-3">
                  {[
                    {
                      icon: Globe,
                      label: 'Deep Research',
                      detail: 'Explore a topic in depth',
                      action: () => {
                        setSearchMode('deep_research');
                        chatInputRef.current?.setText('Research the latest developments and provide a comprehensive report on: ');
                      },
                    },
                    {
                      icon: Terminal,
                      label: 'Write Code',
                      detail: 'Build or debug software',
                      action: () => {
                        chatInputRef.current?.setText('Write a clean, production-ready implementation for: ');
                      },
                    },
                    {
                      icon: FileText,
                      label: 'Analyze Document',
                      detail: 'Upload a file to discuss',
                      action: () => {
                        setSearchMode('kb');
                        chatInputRef.current?.openFilePicker();
                      },
                    },
                    {
                      icon: BarChart2,
                      label: 'Data Analysis',
                      detail: 'Find patterns and trends',
                      action: () => {
                        chatInputRef.current?.setText('Analyze this dataset, calculate summary statistics, and highlight key trends: ');
                      },
                    },
                    {
                      icon: PenLine,
                      label: 'Write & Edit',
                      detail: 'Draft and refine content',
                      action: () => {
                        chatInputRef.current?.setText('Help me draft and refine a clear, well-structured document about: ');
                      },
                    },
                    {
                      icon: Sparkles,
                      label: 'Math & Science',
                      detail: 'Work through a concept',
                      action: () => {
                        chatInputRef.current?.setText('Explain the following concept step-by-step with mathematical formulation: ');
                      },
                    },
                  ].map(({ icon: Icon, label, detail, action }) => (
                    <button
                      key={label}
                      type="button"
                      onClick={action}
                      className="group flex min-h-[66px] items-center gap-3 rounded-2xl border border-white/[0.075] bg-gradient-to-br from-white/[0.045] to-white/[0.015] px-3 py-2.5 text-left shadow-[0_8px_28px_rgba(0,0,0,0.13)] transition-all duration-200 hover:-translate-y-0.5 hover:border-accent/25 hover:from-accent/[0.08] hover:to-white/[0.02] hover:shadow-[0_14px_34px_rgba(0,0,0,0.2)] active:translate-y-0"
                    >
                      <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-white/[0.07] bg-black/15 text-foreground-3 transition-colors group-hover:border-accent/20 group-hover:bg-accent/10 group-hover:text-accent">
                        <Icon className="h-4 w-4" />
                      </span>
                      <span className="min-w-0">
                        <span className="block truncate text-[11px] font-semibold text-foreground-2 transition-colors group-hover:text-foreground">{label}</span>
                        <span className="mt-0.5 block truncate text-[10px] text-foreground-3">{detail}</span>
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </div>
        ) : (
          /* ── CHAT STATE: flex-row so Sources panel is inline ── */
          <div className="flex-1 flex flex-row min-h-0 overflow-hidden">
            {/* ── Left: messages + docked input ── */}
            <div className="flex-1 flex flex-col min-h-0 relative">
              <div className="relative flex-1 min-h-0 flex flex-col">
                <div ref={chatScrollRef} onScroll={handleScroll} className="chat-main-scroll flex-1 overflow-y-auto px-4 sm:px-6 md:px-8 pt-6 pb-6 space-y-6" style={{ scrollBehavior: 'smooth' }}>
              <div className="max-w-chat mx-auto space-y-6">
                {(mission.agentSteps.length > 0 || isMissionActive) && (
                  <PlanDAG
                    planReason={mission.planReason}
                    agentSteps={mission.agentSteps}
                    criticScore={mission.critcResult?.score ?? null}
                    criticPasses={mission.critcResult?.passes ?? null}
                    criticFeedback={mission.critcResult?.feedback}
                    retryCount={mission.retryCount}
                    isVisible={true}
                  />
                )}

                {(mission.agentSteps.length > 0 || mission.artifacts.length > 0 || isMissionActive) && (
                  <AgentTracePanel
                    agentSteps={mission.agentSteps}
                    critcResult={mission.critcResult ?? undefined}
                    hitlRequest={mission.hitlRequest}
                    artifacts={mission.artifacts}
                    missionId={mission.missionId}
                    isRunning={isMissionActive}
                    onHITLApprove={() => handleMissionApprove()}
                    onHITLReject={() => handleMissionReject()}
                  />
                )}

                {messages.map((m, idx) => {
                  if (m.role === 'system' || m.role === 'tool') return null;
                  const isUser          = m.role === 'user';
                  const isLastAsst      = !isUser && idx === messages.length - 1;
                  const isStreamingThis = isStreaming && isLastAsst && m.content === '';
                  const isEditing       = editingMsgId === m.id;
                  const sources: SourceDocument[] = !isUser
                    ? (m.developer_metrics?.source_documents?.filter((s: any) =>
                        s.used !== false &&
                        // Hide broken/failed web search results (duckduckgo errors, System Notice)
                        !(typeof s.content === 'string' && s.content.trimStart().startsWith('[System Notice:')) &&
                        // Hide entries with no meaningful filename
                        s.filename && s.filename.trim().length > 0
                      ) ?? [])
                    : [];

                  const responseMeta = !isUser && !isStreamingThis ? getResponseMeta(m.content) : null;

                  return (
                    <div
                      key={m.id}
                      ref={(el) => { messageRefs.current[m.id] = el; }}
                      className={`flex gap-4 group/msg animate-message-in ${isUser ? 'justify-end' : 'justify-start'} message-gap ${
                        highlightedMsgId === m.id ? 'message-highlight' : ''
                      }`}
                    >
                      <div className={`max-w-[88%] sm:max-w-[82%] flex flex-col gap-1 ${isUser ? 'items-end' : 'items-start'}`}>
                        {/* User message block */}
                        {isUser && (
                          isEditing ? (
                            <div className="w-full min-w-[320px] sm:min-w-[500px] md:min-w-[620px] bg-[#212121] rounded-2xl p-4 shadow-2xl animate-fade-in-up">
                              {/* Image previews inside edit box */}
                              {editImages.length > 0 && (
                                <div className="flex flex-wrap gap-2.5 mb-3">
                                  {editImages.map((img) => (
                                    <div key={img.id} className="relative group/editImg">
                                      <img
                                        src={img.previewUrl}
                                        alt="attached image"
                                        className="w-20 h-20 sm:w-24 sm:h-24 rounded-xl object-cover"
                                      />
                                      <button
                                        type="button"
                                        onClick={() => setEditImages((prev) => prev.filter((i) => i.id !== img.id))}
                                        className="absolute -top-1.5 -right-1.5 p-1 rounded-full bg-[#212121] hover:bg-red-600 text-[#F2F2F2] transition-colors shadow-md"
                                        title="Remove image"
                                      >
                                        <X className="w-3.5 h-3.5" />
                                      </button>
                                    </div>
                                  ))}
                                </div>
                              )}

                              <textarea
                                ref={editTextareaRef}
                                value={editValue}
                                onChange={(e) => setEditValue(e.target.value)}
                                onPaste={handleEditPaste}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter' && !e.shiftKey) {
                                    e.preventDefault();
                                    handleSubmitEdit(m.id);
                                  }
                                  if (e.key === 'Escape') handleCancelEdit();
                                }}
                                rows={Math.max(2, editValue.split('\n').length)}
                                className="w-full bg-transparent text-sm text-[#F2F2F2] placeholder-[#BDBDBD] focus:outline-none resize-none leading-relaxed border-none p-0 focus:ring-0 custom-scrollbar"
                                style={{ minHeight: '60px', maxHeight: '220px' }}
                                placeholder="Edit message…"
                              />

                              <input
                                ref={editFileInputRef}
                                type="file"
                                multiple
                                accept="image/*"
                                className="hidden"
                                onChange={handleEditFileSelect}
                              />

                              <div className="flex items-center justify-between gap-2 mt-3 pt-2">
                                <button
                                  type="button"
                                  onClick={() => editFileInputRef.current?.click()}
                                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium text-[#BDBDBD] hover:text-[#F2F2F2] bg-[#2a2a2a] hover:bg-[#333] transition-colors"
                                  title="Add image"
                                >
                                  <Plus className="w-3.5 h-3.5" />
                                  <span>Add image</span>
                                </button>

                                <div className="flex items-center gap-2">
                                  <button
                                    type="button"
                                    onClick={handleCancelEdit}
                                    className="inline-flex items-center justify-center px-4 py-1.5 rounded-xl text-xs font-medium text-[#BDBDBD] bg-[#2a2a2a] hover:bg-[#333] transition-colors active:scale-[0.97] flex-shrink-0 whitespace-nowrap"
                                  >
                                    Cancel
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => handleSubmitEdit(m.id)}
                                    disabled={!editValue.trim() && editImages.length === 0}
                                    className="inline-flex items-center justify-center px-5 py-1.5 rounded-xl text-xs font-bold text-[#000000] bg-[#FFFFFF] hover:bg-[#E8E8E8] disabled:opacity-30 disabled:cursor-not-allowed transition-colors active:scale-[0.97] shadow-sm flex-shrink-0 whitespace-nowrap min-w-[60px]"
                                  >
                                    Send
                                  </button>
                                </div>
                              </div>
                            </div>
                          ) : (() => {
                            const { prompt: userPrompt, files: userAttachedFiles, refTitle } = parseUserMessageFiles(m.content, (m as any).attachedFiles);
                            const displayImageUrls = (m.imagePreviewUrls && m.imagePreviewUrls.length > 0)
                              ? m.imagePreviewUrls
                              : (m.images && m.images.length > 0
                                ? m.images.map((img) => img.base64.startsWith('data:') ? img.base64 : `data:${img.mimeType || 'image/png'};base64,${img.base64}`)
                                : []);

                            const hasAttachments = displayImageUrls.length > 0 || userAttachedFiles.length > 0;

                             return (
                              <div className={`user-bubble rounded-2xl rounded-tr-sm px-4 py-3 sm:px-4.5 sm:py-3.5 text-sm flex flex-col gap-2.5 transition-all ${
                                hasAttachments ? 'w-fit max-w-full min-w-[160px] sm:min-w-[220px]' : ''
                              }`}>
                                {refTitle && (
                                  <div className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#2a2a2a] border border-[#2B2B2B] text-[11px] font-medium text-[#BDBDBD] mb-0.5 w-fit">
                                    <Link className="w-3 h-3 text-[#BDBDBD]" />
                                    <span>Reference: <strong className="font-medium text-[#F2F2F2]">{refTitle}</strong></span>
                                  </div>
                                )}
                                {displayImageUrls.length > 0 && (
                                  <div className="flex flex-wrap gap-2 my-0.5 max-w-full">
                                    {displayImageUrls.map((url, idx) => (
                                      <div
                                        key={idx}
                                        className="relative group/userImg overflow-hidden rounded-xl border border-white/10 bg-[#161616] shadow-sm transition-all hover:border-white/20"
                                      >
                                        <img
                                          src={url}
                                          alt="attached image"
                                          className="max-h-[220px] sm:max-h-[260px] w-auto max-w-[280px] sm:max-w-[340px] rounded-xl object-contain cursor-pointer hover:scale-[1.015] transition-transform duration-200"
                                          onClick={() => setSelectedLightboxImage(url)}
                                        />
                                        <div className="absolute inset-0 bg-black/0 group-hover/userImg:bg-black/25 transition-colors pointer-events-none flex items-center justify-center">
                                          <span className="opacity-0 group-hover/userImg:opacity-100 transition-opacity bg-black/75 backdrop-blur-sm text-white px-2.5 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 shadow-md border border-white/10">
                                            <Eye className="w-3.5 h-3.5" /> View
                                          </span>
                                        </div>
                                      </div>
                                    ))}
                                  </div>
                                )}
                                {userAttachedFiles.length > 0 && (
                                  <div className="flex flex-col gap-2 my-0.5">
                                    {userAttachedFiles.map((file, fIdx) => {
                                      const isUploadedDoc = file.content.startsWith('(Uploaded to workspace');
                                      return (
                                        <div key={fIdx} className="flex items-center justify-between gap-3 p-3 rounded-xl bg-[#2a2a2a] border border-[#383838]">
                                          <div className="flex items-center gap-2.5 min-w-0">
                                            <FileText className="w-4 h-4 text-[#BDBDBD] flex-shrink-0" />
                                            <div className="min-w-0">
                                              <p className="text-xs font-medium text-[#F2F2F2] truncate">{file.name}</p>
                                              <p className="text-[10px] text-[#BDBDBD]">
                                                {isUploadedDoc ? 'Uploaded to workspace' : `${file.content.length.toLocaleString()} chars`}
                                              </p>
                                            </div>
                                          </div>
                                          {!isUploadedDoc && (
                                            <button
                                              type="button"
                                              onClick={() => setSelectedUserFile(file)}
                                              className="px-3 py-1 text-xs font-medium rounded-lg bg-[#333] hover:bg-[#444] text-[#F2F2F2] border border-[#444] transition-colors flex items-center gap-1 flex-shrink-0"
                                            >
                                              View
                                            </button>
                                          )}
                                        </div>
                                      );
                                    })}
                                  </div>
                                )}
                                {userPrompt && (
                                  <p className="whitespace-pre-wrap break-words leading-relaxed font-medium text-white selection:bg-[#3b82f6]/30">
                                    {userPrompt}
                                  </p>
                                )}
                              </div>
                            );
                          })()
                        )}

                        {/* Assistant message block */}
                        {!isUser && (() => {
                          let prevUserMsgObj: any = null;
                          for (let i = idx - 1; i >= 0; i--) {
                            if (messages[i].role === 'user') {
                              prevUserMsgObj = messages[i];
                              break;
                            }
                          }
                          if (isStreamingThis) {
                            const userPromptText = prevUserMsgObj?.content || '';
                            const hasFiles = (prevUserMsgObj?.files?.length > 0) || (prevUserMsgObj?.attachedFiles?.length > 0) || (chatDocuments?.length > 0);
                            return <TypingIndicator userPrompt={userPromptText} hasFiles={hasFiles} serverStep={currentServerStep || undefined} routing={currentRouting} />;
                          }
                          const { clean, error } = parseErrorFromContent(m.content);
                          const displayContent = sanitizeAssistantContent(clean || (error ? '' : m.content));
                          // Drive TimeWidget display strictly from backend tool execution events
                          const isTimeQuery = Array.isArray(m.tool_calls) && m.tool_calls.some((t: any) => {
                            const name = (t?.name || t?.function?.name || '').toLowerCase();
                            return name.includes('time') || name.includes('clock') || name.includes('date');
                          });

                          return (
                            <div className={`assistant-bubble text-foreground rounded-2xl rounded-bl-sm px-4 py-3 text-sm w-full transition-all ${
                              developerMode && selectedMessageId === m.id ? 'ring-2 ring-accent/60 bg-accent/[0.03] shadow-sm' : ''
                            }`}>
                              <ExecutionThoughtDisclosure
                                metrics={m.developer_metrics}
                                hasAnswer={Boolean(displayContent.trim()) && !error}
                              />
                              {/* Response meta bar — premium editorial style */}
                              {responseMeta?.isLong && !isStreaming && (
                                <div className="response-meta-bar">
                                  <span className="response-meta-dot" />
                                  <span className="response-meta-text">
                                    {responseMeta.words.toLocaleString()} words
                                  </span>
                                  <span className="response-meta-sep">&middot;</span>
                                  <span className="response-meta-text">
                                    {responseMeta.readTime}
                                  </span>
                                  {responseMeta.sections > 0 && (
                                    <>
                                      <span className="response-meta-sep">&middot;</span>
                                      <span className="response-meta-text">
                                        {responseMeta.sections} section{responseMeta.sections !== 1 ? 's' : ''}
                                      </span>
                                    </>
                                  )}
                                </div>
                              )}
                              {isTimeQuery && <TimeWidget />}
                              {displayContent && (
                                <CitedContent
                                  content={displayContent}
                                  sources={sources}
                                  isStreaming={isStreaming && isLastAsst && m.content !== ''}
                                />
                              )}
                              {error && (
                                <SleekErrorCard
                                  error={error}
                                  onRetry={() => handleRetry(idx)}
                                  onOpenSettings={() => navigate('/settings')}
                                />
                              )}
                              {!displayContent && !error && !isStreamingThis && (
                                <div className="p-3.5 rounded-xl bg-surface-2 border border-border text-foreground-2 text-xs flex items-center gap-2 my-1">
                                  <AlertCircle className="w-4 h-4 text-warning flex-shrink-0" />
                                  <span>No response content produced. Please try re-sending or select a different model.</span>
                                </div>
                              )}
                            </div>
                          );
                        })()}

                        {/* Action trigger bars */}
                        <div className="message-action-bar mt-1">
                          {isUser && !isEditing && (
                            <>
                              <ActionBtn icon={copiedMsgId === m.id ? Check : Copy} label={copiedMsgId === m.id ? 'Copied' : 'Copy'} onClick={() => handleCopyMessage(m.id, m.content)} active={copiedMsgId === m.id} />
                              <ActionBtn icon={Pencil} label="Edit" onClick={() => handleStartEdit(m)} />
                              <ActionBtn icon={Trash2} label="Delete" danger onClick={() => handleDeleteMessage(m.id)} />
                            </>
                          )}
                          {!isUser && m.content && !isStreamingThis && (
                            <>
                              <ActionBtn icon={copiedMsgId === m.id ? Check : Copy} label={copiedMsgId === m.id ? 'Copied' : 'Copy'} onClick={() => handleCopyMessage(m.id, m.content)} active={copiedMsgId === m.id} />
                              <div className="w-px h-3.5 bg-border mx-0.5" />
                              <ActionBtn
                                icon={PenLine}
                                label="Start writing"
                                onClick={() => openCanvas(m.id, m.content)}
                                active={canvasMsgId === m.id && canvasOpen}
                              />
                              <div className="w-px h-3.5 bg-border mx-0.5" />
                              <ActionBtn icon={RefreshCw} label="Regenerate" onClick={() => handleRetry(idx)} />
                              {developerMode && (
                                <>
                                  <div className="w-px h-3.5 bg-border mx-0.5" />
                                  <ActionBtn
                                    icon={Terminal}
                                    label="Telemetry"
                                    onClick={() => setSelectedMessageId(m.id)}
                                    active={selectedMessageId === m.id}
                                  />
                                </>
                              )}
                              <div className="w-px h-3.5 bg-border mx-0.5" />
                              <AnswerContextMenu
                                createdAt={m.created_at}
                                content={m.content}
                                onOpenSources={() => {
                                  const items: SourceItem[] = sources.map((s: any, sIdx: number) => ({
                                    id: String(sIdx),
                                    title: s.filename || s.title || 'Source Reference',
                                    url: s.url,
                                    domain: s.domain || (s.url ? (s.url.startsWith('http') ? new URL(s.url).hostname : undefined) : undefined),
                                    snippet: s.snippet || s.content,
                                    type: s.url ? 'web' : 'document',
                                  }));
                                  setSourcesDrawerItems(items);
                                  setSourcesActivity({
                                    executionTimeSeconds: m.developer_metrics?.latency_ms ? +(m.developer_metrics.latency_ms / 1000).toFixed(1) : 1.4,
                                    domainChips: items.map(i => i.domain).filter(Boolean) as string[],
                                  });
                                  setSourcesDrawerOpen(true);
                                }}
                                onBranch={() => {
                                  if (activeChat) {
                                    setConnectedChat({ id: activeChat.id, title: activeChat.title || 'Untitled Chat' });
                                    handleCreateChat();
                                  }
                                }}
                                onShare={() => {
                                  setShareModalContent(m.content);
                                  setShareModalOpen(true);
                                }}
                              />
                            </>
                          )}
                        </div>

                        {/* ── Canvas / Edit panel (shown inline below AI message) ── */}
                        {!isUser && canvasMsgId === m.id && (
                          <CanvasPanel
                            isOpen={canvasOpen}
                            content={canvasContent}
                            messageId={m.id}
                            onClose={() => { setCanvasOpen(false); setCanvasMsgId(null); }}
                            onApplyChanges={(newContent) => handleCanvasApply(m.id, newContent)}
                          />
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
              <div ref={messagesEndRef} />
              </div>

              {showScrollBtn && (
                <button onClick={scrollToBottom}
                  className="scroll-btn p-2.5 rounded-full bg-surface border border-border shadow-lg text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all animate-fade-in"
                  style={{ bottom: '16px' }}
                  aria-label="Scroll to bottom">
                  <ArrowDown className="w-4.5 h-4.5" />
                </button>
              )}
              </div>

              {/* Input Bar Docked Footer */}
              <footer className="flex-shrink-0 px-4 pt-2 pb-4 bg-background border-t border-border/30 z-10">
                <div className="max-w-chat mx-auto space-y-2">

                {/* ── Mission Mode Banner ── */}
                <MissionModeBanner
                  isActive={missionModeEnabled || isMissionActive}
                  status={mission.status}
                  agentSteps={mission.agentSteps}
                  critcResult={mission.critcResult}
                  hitlRequest={mission.hitlRequest}
                  artifactCount={mission.artifacts.length}
                  error={mission.error}
                  missionId={mission.missionId}
                  onToggle={() => setMissionModeEnabled(p => !p)}
                  onApprove={handleMissionApprove}
                  onReject={handleMissionReject}
                  onDismiss={() => { resetMission(); setMissionModeEnabled(false); }}
                />


                <ChatInput
                  key={activeChatId ?? 'new'}
                  onSend={(text, images, attachedFiles) => handleSendMessage(text, images, attachedFiles ?? [])}
                  isLocked={isLocked || isMissionActive}
                  isStreaming={isStreaming}
                  onStop={handleStopGeneration}
                  activeModel={activeModel}
                  placeholder={missionModeEnabled ? '⚡ Mission Mode: describe a complex task...' : 'Ask anything'}
                  className="w-full"
                  chats={chats}
                  connectedChat={connectedChat}
                  onSelectConnectedChat={setConnectedChat}
                />
              </div>
            </footer>

            </div>

            {/* Inline Sources / Activity panel */}
            <SourcesDrawer
              isOpen={sourcesDrawerOpen}
              onClose={() => setSourcesDrawerOpen(false)}
              sources={sourcesDrawerItems}
              activity={sourcesActivity}
            />

            {/* ── Workspace Artifact Browser (Mission Mode) ── */}
            {(mission.artifacts.length > 0 || mission.status === 'complete') && (
              <div className="absolute top-4 right-4 w-80 z-20 max-h-[60vh] overflow-y-auto">
                <ArtifactBrowser />
              </div>
            )}
          </div>

        )}
      </div>

      {/* ══════════ DEV HUD TELEMETRY PANEL ══════════ */}
      {developerMode && (
        <aside
          className="fixed inset-0 z-50 md:static md:inset-auto md:z-auto w-full md:w-[var(--hud-width)] border-l border-border bg-surface flex flex-col flex-shrink-0 animate-slide-right overflow-hidden"
          style={{ ['--hud-width' as any]: hudMinimized ? '48px' : `${hudWidth}px` }}
        >
          {/* Drag resize handle */}
          {!hudMinimized && <div className="devhud-resize-handle" onMouseDown={handleMouseDown} />}

          {hudMinimized ? (
            <div className="flex-1 flex flex-col items-center py-4 px-1 gap-4 justify-between bg-surface-2">
              <div className="flex flex-col items-center gap-3">
                <button onClick={() => setHudMinimized(false)} className="p-1.5 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-3 transition-all" title="Maximize Telemetry HUD">
                  <ChevronLeft className="w-4 h-4" />
                </button>
                <div className="w-px h-6 bg-border" />
                <Terminal className="w-4 h-4 text-accent animate-pulse-ring" />
              </div>
              <div className="rotate-90 origin-center whitespace-nowrap text-[9px] font-bold uppercase tracking-widest text-foreground-3 pb-8">
                Telemetry
              </div>
            </div>
          ) : (
            <>
              <div className="h-[var(--header-height)] px-4 flex items-center justify-between flex-shrink-0 bg-surface-2">
                <div className="flex items-center gap-2"><Terminal className="w-3.5 h-3.5 text-accent" /><span className="text-xs font-semibold text-foreground">Execution Telemetry</span></div>
                <div className="flex items-center gap-1.5">
                  <Tooltip content="Minimize to bar" side="bottom">
                    <button onClick={() => setHudMinimized(true)} className="p-1 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-3 transition-all" aria-label="Minimize to bar"><ChevronRight className="w-3.5 h-3.5" /></button>
                  </Tooltip>
                  <Tooltip content="Close telemetry" side="bottom">
                    <button onClick={toggleDeveloperMode} className="p-1 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-3 transition-all" aria-label="Close telemetry"><X className="w-3.5 h-3.5" /></button>
                  </Tooltip>
                </div>
              </div>

              <div className="flex-1 overflow-y-auto p-4 space-y-4">

                {/* ── Cost & Provider Dashboard ── */}
                <CostDashboard />

                {(() => {
                  const msg = messages.find((m) => m.id === selectedMessageId) || messages.slice().reverse().find((m) => m.role === 'assistant');
                  if (!msg) return (
                    <div className="h-full flex flex-col items-center justify-center text-center p-6 space-y-2">
                      <Database className="w-8 h-8 text-foreground-3/30 animate-float" />
                      <p className="text-xs text-foreground-3">Select an assistant message to inspect telemetry metrics</p>
                    </div>
                  );
                  const mx: DeveloperMetrics = msg.developer_metrics || {
                    steps: ['classify_intent', 'check_retrieval', 'generate_response'],
                    model_used: activeModel,
                    latency_ms: 0,
                    cost_estimate: 0,
                    tokens_input: 0,
                    tokens_output: 0,
                    memory_hits: 0,
                    chunks_used: 0,
                    confidence_score: 0,
                  };
                  const steps   = mx.steps || ['classify_intent', 'check_retrieval', 'generate_response'];
                  const hasTool = msg.tool_calls && msg.tool_calls.length > 0;
                  return (
                    <div className="space-y-4 animate-scale-in">

                      {/* Fallback warning badge — shown when actual model ≠ selected model */}
                      {(() => {
                        const actualModelUsed = mx.model_used || '';
                        if (!actualModelUsed || actualModelUsed === activeModel) return null;
                        return (
                          <div className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-amber-500/10 border border-amber-500/30 text-amber-400">
                            <svg className="w-3 h-3 flex-shrink-0" fill="currentColor" viewBox="0 0 20 20"><path fillRule="evenodd" d="M8.485 2.495c.673-1.167 2.357-1.167 3.03 0l6.28 10.875c.673 1.167-.17 2.625-1.516 2.625H3.72c-1.347 0-2.189-1.458-1.515-2.625L8.485 2.495zM10 5a.75.75 0 01.75.75v3.5a.75.75 0 01-1.5 0v-3.5A.75.75 0 0110 5zm0 9a1 1 0 100-2 1 1 0 000 2z" clipRule="evenodd" /></svg>
                            <span className="text-[9px] font-semibold leading-tight">Fallback used — selected model unavailable</span>
                          </div>
                        );
                      })()}
                      {/* Telemetry metadata Grid */}
                      <div className="grid grid-cols-2 gap-2">
                        {(() => {
                          const actualModelUsed = mx.model_used || '';
                          const derivedProvider = (() => {
                            if (!actualModelUsed) return currentModel.provider;
                            const m = actualModelUsed.toLowerCase();
                            if (m.startsWith('openrouter/') || m === 'openrouter') return 'OpenRouter';
                            if (m.includes('gemini') || m.includes('google')) return 'Google Gemini';
                            if (m.includes('llama') || m.includes('mixtral') || m.includes('gpt-oss') || m.includes('groq')) return 'Groq';
                            if (m.includes('gpt') || m.includes('o1-') || m.includes('o3-') || m.includes('o4-')) return 'OpenAI';
                            if (m.includes('claude')) return 'Anthropic';
                            if (m.includes('deepseek')) return 'DeepSeek';
                            if (m.includes('qwen') || m.includes('glm')) return 'Alibaba';
                            return currentModel.provider;
                          })();
                          return [
                            { label: 'Provider',   val: derivedProvider, color: '' },
                            { label: 'Model',      val: actualModelUsed || currentModel.name, color: '' },
                            { label: 'Latency',    val: mx.latency_ms >= 1000 ? `${(mx.latency_ms/1000).toFixed(2)}s` : `${mx.latency_ms}ms`, color: '' },
                            { label: 'Est. Cost',  val: `$${(mx.cost_estimate ?? 0).toFixed(6)}`, color: 'text-green-400' },
                            { label: 'Tokens In',  val: mx.tokens_input?.toLocaleString(),  color: '' },
                            { label: 'Tokens Out', val: mx.tokens_output?.toLocaleString(), color: '' },
                            { label: 'Mem Hits',   val: String(mx.memory_hits ?? 0), color: '' },
                            { label: 'RAG Chunks', val: String(mx.chunks_used ?? 0), color: '' },
                            { label: 'Intent',     val: mx.intent ? humanizeRoutingLabel(mx.intent) : '—', color: 'text-accent' },
                            { label: 'Pipeline',   val: mx.routing_next_step ? humanizeRoutingLabel(mx.routing_next_step) : '—', color: 'text-blue-400' },
                          ];
                        })().map(({ label, val, color }) => (
                          <div key={label} className="p-2.5 rounded-xl border border-border bg-surface-2 space-y-1">
                            <span className="text-[9px] font-semibold uppercase tracking-wider text-foreground-3">{label}</span>
                            <p className={`text-xs font-bold truncate ${color || 'text-foreground'}`}>{val ?? '—'}</p>
                          </div>
                        ))}
                      </div>

                      {/* System Inconsistency Banner */}
                      {mx.inconsistencies && mx.inconsistencies.length > 0 && (
                        <div className="p-3 rounded-xl border border-red-500/40 bg-red-500/10 space-y-1">
                          <div className="flex items-center gap-1.5 text-red-400 font-bold text-xs uppercase tracking-wider">
                            <AlertCircle className="w-4 h-4" /> SYSTEM INCONSISTENCY DETECTED
                          </div>
                          {mx.inconsistencies.map((inc: string, i: number) => (
                            <p key={i} className="text-[10px] text-red-300 font-mono">
                              • {inc}
                            </p>
                          ))}
                        </div>
                      )}

                      {/* Runtime Metrics Overview */}
                      <div className="grid grid-cols-3 gap-2">
                        {[
                          { label: 'Latency',    val: mx.latency_ms >= 1000 ? `${(mx.latency_ms/1000).toFixed(2)}s` : `${mx.latency_ms}ms`, color: '' },
                          { label: 'Est. Cost',  val: `$${(mx.cost_estimate ?? 0).toFixed(6)}`, color: 'text-green-400' },
                          { label: 'Tokens In',  val: mx.tokens_input?.toLocaleString(),  color: '' },
                          { label: 'Tokens Out', val: mx.tokens_output?.toLocaleString(), color: '' },
                          { label: 'Mem Health', val: mx.memory_status?.lookup_status ?? (mx.memory_hits ? `MEMORY CHECKED → ${mx.memory_hits} HITS` : 'MEMORY NOT CHECKED'), color: 'text-blue-400' },
                          { label: 'RAG Status', val: mx.semantic_status?.retrieval_status ?? (mx.chunks_used ? 'RETRIEVAL EXECUTED WITH RESULTS' : 'RETRIEVAL NOT NEEDED'), color: 'text-purple-400' },
                        ].map(({ label, val, color }) => (
                          <div key={label} className="p-2.5 rounded-xl border border-border bg-surface-2 space-y-1">
                            <span className="text-[9px] font-semibold uppercase tracking-wider text-foreground-3">{label}</span>
                            <p className={`text-xs font-bold truncate ${color || 'text-foreground'}`}>{val ?? '—'}</p>
                          </div>
                        ))}
                      </div>

                      {/* Web Search & Memory Summary Strip */}
                      <div className="grid grid-cols-2 gap-2 text-[9px] font-mono">
                        <div className="p-2 rounded-lg border border-border bg-surface-2 space-y-0.5">
                          <span className="text-foreground-3 font-semibold uppercase text-[8px]">Web Search Status</span>
                          <p className={mx.web_status?.executed ? "text-emerald-400 font-bold" : "text-foreground-3"}>
                            {mx.web_status?.executed ? `EXECUTED (${mx.web_status.results_count ?? 0} results)` : 'NOT REQUIRED'}
                          </p>
                          {mx.web_status?.reason && <p className="text-foreground-3 text-[8px] truncate">{mx.web_status.reason}</p>}
                        </div>
                        <div className="p-2 rounded-lg border border-border bg-surface-2 space-y-0.5">
                          <span className="text-foreground-3 font-semibold uppercase text-[8px]">Memory Status</span>
                          <p className={mx.memory_status?.write_executed ? "text-amber-400 font-bold" : "text-foreground-3"}>
                            {mx.memory_status?.write_executed ? `WRITE EXECUTED` : (mx.memory_status?.lookup_status || 'MEMORY CHECKED → 0 HITS')}
                          </p>
                          {mx.memory_status?.persisted_content && <p className="text-foreground-3 text-[8px] truncate">Saved: "{mx.memory_status.persisted_content}"</p>}
                        </div>
                      </div>

                      {/* Tabs */}
                      <div className="flex border-b border-border">
                        {(['flow', 'context', 'logs'] as const).map((tab) => (
                          <button key={tab} onClick={() => setActiveHudTab(tab)}
                            className={`flex-1 pb-1.5 text-[9px] font-bold uppercase tracking-wider transition-all ${activeHudTab === tab ? 'border-b-2 border-accent text-accent' : 'text-foreground-3 hover:text-foreground border-b-2 border-transparent'}`}>
                            {tab}
                          </button>
                        ))}
                      </div>

                      {/* Tab 1: Flow / Runtime Execution Trace */}
                      {activeHudTab === 'flow' && (
                        <div className="pl-5 space-y-4 relative before:absolute before:left-2 before:top-1 before:bottom-1 before:w-px before:bg-border">
                          {(mx.execution_trace && mx.execution_trace.length > 0 ? mx.execution_trace : [
                            { node: 'classify_intent',    status: steps.includes('classify_intent') ? 'EXECUTED' : 'BYPASSED', reason: 'Intent classification & query routing' },
                            { node: 'plan',               status: steps.includes('plan') ? 'EXECUTED' : 'BYPASSED', reason: 'Decompose execution paths' },
                            { node: 'check_retrieval',    status: steps.includes('check_retrieval') ? 'EXECUTED' : 'BYPASSED', reason: 'Self-RAG retrieval necessity evaluation' },
                            { node: 'retrieve_context',   status: steps.includes('retrieve_context') ? 'EXECUTED' : 'BYPASSED', reason: `Hits: ${mx.memory_hits ?? 0} memory / ${mx.chunks_used ?? 0} RAG chunk` },
                            { node: 'grade_documents',    status: steps.includes('grade_documents') ? 'EXECUTED' : 'BYPASSED', reason: 'CRAG document grading & web search fallback' },
                            { node: 'generate_response',  status: steps.includes('generate_response') ? 'EXECUTED' : 'BYPASSED', reason: 'Processed prompt + system instructions' },
                            { node: 'execute_tools',      status: (hasTool || steps.includes('execute_web_search')) ? 'EXECUTED' : 'BYPASSED', reason: (hasTool || steps.includes('execute_web_search')) ? `${hasTool ? msg.tool_calls!.length : 1} tool call(s) executed` : 'Bypassed (No system tools required)' },
                            { node: 'reflect',            status: steps.includes('reflect') ? 'EXECUTED' : 'BYPASSED', reason: 'Self-reflection quality critique' },
                            { node: 'memory_write',       status: steps.includes('memory_write') ? 'EXECUTED' : 'BYPASSED', reason: 'Semantic memory indexing' },
                          ]).map((tr: any, index: number) => {
                            const isExecuted = tr.status === 'EXECUTED';
                            const isFailed = tr.status === 'FAILED';
                            const nodeName = tr.name || tr.node || 'unknown_node';
                            return (
                              <div key={`${nodeName}-${tr.timestamp ?? index}`} className="relative">
                                <div className={`absolute -left-5 w-4 h-4 rounded-full border flex items-center justify-center ${isExecuted ? 'border-emerald-500 bg-emerald-500/10 text-emerald-400' : isFailed ? 'border-red-500 bg-red-500/10 text-red-400' : 'border-border bg-surface text-foreground-3 opacity-40'}`}>
                                  {isExecuted ? <CheckCircle2 className="w-2.5 h-2.5" /> : isFailed ? <AlertCircle className="w-2.5 h-2.5" /> : <GitBranch className="w-2.5 h-2.5" />}
                                </div>
                                <div className="flex items-center justify-between gap-2">
                                  <h4 className={`text-[10px] font-semibold font-mono ${isExecuted ? 'text-foreground font-bold' : isFailed ? 'text-red-400 font-bold' : 'text-foreground-3'}`}>{nodeName}</h4>
                                  <div className="flex items-center gap-1.5">
                                    {tr.duration_ms != null && <span className="text-[8px] font-mono text-foreground-3">{tr.duration_ms.toFixed(1)}ms</span>}
                                    <span className={`text-[8px] font-bold uppercase tracking-wider px-1.5 py-0.5 rounded ${isExecuted ? 'bg-emerald-500/10 text-emerald-400 border border-emerald-500/30' : isFailed ? 'bg-red-500/10 text-red-400 border border-red-500/30' : 'bg-surface-3 text-foreground-3 border border-border'}`}>
                                      {tr.status}
                                    </span>
                                  </div>
                                </div>
                                <p className="text-[9px] text-foreground-3 mt-0.5 leading-relaxed font-mono">{tr.reason}</p>
                              </div>
                            );
                          })}
                        </div>
                      )}

                      {/* Tab 2: Context / Documents */}
                      {activeHudTab === 'context' && (
                        <div className="space-y-2">
                          {mx.retrieved_context && mx.retrieved_context.length > 0 ? mx.retrieved_context.map((item: any, i: number) => (
                            <div key={i} className="p-2.5 rounded-lg border border-border bg-surface-2 text-[10px] space-y-1">
                              <div className="flex items-center justify-between">
                                <span className={`px-1.5 py-0.5 rounded-full text-[8px] font-bold uppercase ${item.type === 'memory' ? 'bg-accent/10 text-accent border border-accent/20' : 'bg-surface-3 text-foreground-2'}`}>
                                  {item.type === 'memory' ? 'Memory' : 'RAG Document'}
                                </span>
                                {item.distance != null && <span className="text-foreground-3 font-mono">dist: {Number(item.distance).toFixed(4)}</span>}
                              </div>
                              {item.filename && <p className="font-semibold text-foreground truncate">File: {item.filename}</p>}
                              <p className="text-foreground-3 leading-relaxed font-mono whitespace-pre-wrap break-all border-l-2 border-border pl-2 text-[9px]">{item.content}</p>
                            </div>
                          )) : (
                            <div className="text-center py-8 border border-dashed border-border rounded-xl text-foreground-3 text-xs">No documents or memories retrieved.</div>
                          )}
                        </div>
                      )}

                      {/* Tab 3: Search Logs */}
                      {activeHudTab === 'logs' && (
                        <div className="space-y-3">
                          {mx.web_status && (
                            <div>
                              <h4 className="text-[9px] font-bold uppercase tracking-wider text-foreground-3 mb-1.5">Web Search Status</h4>
                              <div className="p-2.5 rounded-lg border border-border bg-surface-2 font-mono text-[10px] space-y-1">
                                <div className="text-foreground"><span className="text-foreground-3">Status: </span><span className={mx.web_status.executed ? "text-emerald-400 font-bold" : "text-foreground-3"}>{mx.web_status.executed ? 'EXECUTED' : 'NOT EXECUTED'}</span></div>
                                <div className="text-foreground-3">Reason: {mx.web_status.reason || 'N/A'}</div>
                                <div className="text-foreground-3">Results Count: {mx.web_status.results_count ?? 0}</div>
                                {mx.web_status.queries && mx.web_status.queries.map((q: string, i: number) => (
                                  <div key={i} className="text-foreground-2"><span className="text-foreground-3">› Query: </span><span className="text-accent">"{q}"</span></div>
                                ))}
                              </div>
                            </div>
                          )}
                          <div>
                            <h4 className="text-[9px] font-bold uppercase tracking-wider text-foreground-3 mb-1.5">Memory Pipeline Status</h4>
                            <div className="p-2.5 rounded-lg border border-border bg-surface-2 font-mono text-[9px] text-foreground-3 space-y-1">
                              <div className="flex items-center gap-1.5 text-blue-400 font-sans text-[10px]"><CheckCircle2 className="w-3 h-3" /><span className="font-semibold">{mx.memory_status?.lookup_status || 'MEMORY CHECKED'}</span></div>
                              <div>› Injected into Prompt: {mx.memory_status?.injected_into_prompt ? 'YES' : 'NO'}</div>
                              <div>› Write Executed: {mx.memory_status?.write_executed ? 'YES' : 'NO'}</div>
                              {mx.memory_status?.persisted_content && <div>› Persisted Fact: "{mx.memory_status.persisted_content}"</div>}
                            </div>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })()}
              </div>
            </>
          )}
        </aside>
      )}

      {filesModalOpen && (
        <ChatFilesModal
          onClose={() => setFilesModalOpen(false)}
          documents={chatDocuments}
          onRefresh={() => activeChatId ? fetchChatDocuments(activeChatId) : fetchDocuments()}
          token={token || ''}
          chatId={activeChatId || undefined}
          onSuccess={(msg) => addToast(msg, 'success')}
          onError={(msg) => addToast(msg, 'error')}
        />
      )}

      {/* Attached text file viewer modal */}
      <UserFileModal file={selectedUserFile} onClose={() => setSelectedUserFile(null)} />

      {/* High-res Image Lightbox Preview Modal */}
      <ImageLightboxModal imageUrl={selectedLightboxImage} onClose={() => setSelectedLightboxImage(null)} />

      {/* Per-Answer Share Modal */}
      <ShareModal
        isOpen={shareModalOpen}
        onClose={() => setShareModalOpen(false)}
        content={shareModalContent}
      />

      {/* Activity & Sources panel is now inline — removed from here */}

      {/* Text Selection Tooltip */}
      <TextSelectionTooltip
        containerRef={chatScrollRef}
        onAsk={(selectedText) => {
          const el = document.querySelector('textarea[aria-label="Message input"]') as HTMLTextAreaElement;
          if (el) {
            const nativeInputValueSetter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')?.set;
            nativeInputValueSetter?.call(el, `Regarding: "${selectedText}"\n`);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.focus();
          }
        }}
        onStartWriting={(selectedText) => {
          const el = document.querySelector('textarea[aria-label="Message input"]') as HTMLTextAreaElement;
          if (el) {
            const nativeInputValueSetter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')?.set;
            nativeInputValueSetter?.call(el, `Write a detailed draft expanding on: "${selectedText}"`);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.focus();
          }
        }}
      />
    </div>
  );

  // ── Chat Row Renderer (ChatGPT Inspired) ───────────────────────────
  function renderChatRow(c: any, isPinned = false) {
    const active = activeChatId === c.id;
    const isMenuOpen = activeRowMenuId === c.id;
    // formatChatTitle is expensive (regex); use the raw title for sidebar rows
    // to keep switching instant. Full formatting only on initial title save.
    const formattedTitle = c.title ? c.title : 'New Chat';

    return (
      <div key={c.id} className="group relative transition-all duration-150 ease-in-out">
        {renamingId === c.id ? (
          <div className="px-1 py-1">
            <input
              autoFocus
              value={renameValue}
              onChange={(e) => setRenameValue(e.target.value)}
              onBlur={() => handleRenameChat(c.id)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') handleRenameChat(c.id);
                if (e.key === 'Escape') setRenamingId(null);
              }}
              className="w-full bg-surface-2 border border-accent rounded-[14px] px-3 py-2 text-sm font-medium text-foreground focus:outline-none shadow-sm"
            />
          </div>
        ) : (
          <div className="relative flex items-center">
            <button
              onClick={() => {
                if (isStreaming) {
                  handleStopGeneration();
                }
                if (activeChatId !== c.id) {
                  setActiveChatId(c.id);
                }
                navigate(`/c/${c.id}`);
                setMobileNavOpen(false);
              }}
              className={`w-full min-h-[36px] px-3 py-1.5 rounded-[12px] flex items-center justify-between text-left transition-all duration-150 ease-in-out ${
                active
                  ? 'bg-surface-3/90 text-foreground font-semibold shadow-sm'
                  : 'text-foreground-2 hover:text-foreground hover:bg-surface-2/70'
              }`}
            >
              {/* Title with speech bubble icon for pinned items */}
              <div className="flex items-center min-w-0 flex-1 pr-2">
                {isPinned && (
                  <MessageSquare className="w-3.5 h-3.5 text-foreground-3 opacity-60 flex-shrink-0 mr-2" />
                )}
                <span className="text-[14px] font-medium leading-[18px] truncate flex-1 text-foreground">
                  {formattedTitle}
                </span>
              </div>

              {/* Relative timestamp */}
              <span className={`text-[11px] font-medium opacity-45 text-foreground-3 whitespace-nowrap flex-shrink-0 transition-opacity duration-150 ${
                isMenuOpen ? 'opacity-0' : 'group-hover:opacity-0'
              }`}>
                {formatRelativeTime(c.updated_at || c.created_at)}
              </span>
            </button>

            {/* Hover Actions: ⋯ dropdown button */}
            <div className={`absolute right-2 top-1/2 -translate-y-1/2 flex items-center z-10 transition-all duration-150 ${
              active || isMenuOpen
                ? 'opacity-100'
                : 'opacity-0 group-hover:opacity-100'
            }`}>
              <button
                onClick={(e) => {
                  e.stopPropagation();
                  setActiveRowMenuId(isMenuOpen ? null : c.id);
                }}
                className={`p-1.5 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-3 transition-all duration-150 ${
                  isMenuOpen ? 'bg-surface-3 text-foreground' : ''
                }`}
                aria-label="Conversation options"
              >
                <MoreHorizontal className="w-4 h-4" />
              </button>
            </div>

            {/* Floating Dropdown Menu */}
            {isMenuOpen && (
              <>
                <div
                  className="fixed inset-0 z-40"
                  onClick={(e) => {
                    e.stopPropagation();
                    setActiveRowMenuId(null);
                  }}
                />
                <div
                  onClick={(e) => e.stopPropagation()}
                  className="absolute right-2 top-full mt-1 w-48 bg-surface border border-border-2 rounded-2xl shadow-2xl p-1.5 z-50 animate-scale-in space-y-0.5"
                  style={{ animationDuration: '180ms' }}
                >
                  <button
                    onClick={() => {
                      setActiveRowMenuId(null);
                      setRenamingId(c.id);
                      setRenameValue(c.title || '');
                    }}
                    className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150 text-left"
                  >
                    <Pencil className="w-3.5 h-3.5 text-foreground-3" />
                    <span>Rename</span>
                  </button>

                  <button
                    onClick={(e) => {
                      setActiveRowMenuId(null);
                      togglePinChat(c.id, e);
                    }}
                    className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150 text-left"
                  >
                    <Pin className={`w-3.5 h-3.5 ${isPinned ? 'text-accent fill-accent' : 'text-foreground-3'}`} />
                    <span>{isPinned ? 'Unpin' : 'Pin'}</span>
                  </button>

                  <button
                    onClick={() => {
                      setActiveRowMenuId(null);
                      setActiveChatId(c.id);
                      setMenuOpen(true);
                    }}
                    className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150 text-left"
                  >
                    <Share2 className="w-3.5 h-3.5 text-foreground-3" />
                    <span>Share</span>
                  </button>

                  <button
                    onClick={(e) => {
                      setActiveRowMenuId(null);
                      toggleArchiveChat(c.id, e);
                    }}
                    className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150 text-left"
                  >
                    <Archive className="w-3.5 h-3.5 text-foreground-3" />
                    <span>{archivedChats.includes(c.id) ? 'Unarchive' : 'Archive'}</span>
                  </button>

                  <button
                    onClick={() => {
                      setActiveRowMenuId(null);
                      setConnectedChat({ id: c.id, title: c.title || 'Untitled Chat' });
                      handleCreateChat();
                    }}
                    className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-foreground-2 hover:text-foreground hover:bg-surface-2 transition-all duration-150 text-left"
                  >
                    <GitBranch className="w-3.5 h-3.5 text-foreground-3" />
                    <span>Connect to New Chat</span>
                  </button>

                  <div className="my-1 border-t border-border/60" />

                  <button
                    onClick={() => {
                      setActiveRowMenuId(null);
                      handleDeleteChat(c.id);
                    }}
                    className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-rose-400 hover:text-rose-300 hover:bg-rose-500/10 transition-all duration-150 text-left"
                  >
                    <Trash2 className="w-3.5 h-3.5 text-rose-400" />
                    <span>Delete</span>
                  </button>
                </div>
              </>
            )}
          </div>
        )}
      </div>
    );
  }
}

type ExecutionTraceItem = NonNullable<DeveloperMetrics['execution_trace']>[number];

const EXECUTION_STEP_LABELS: Record<string, string> = {
  supervisor_classify: 'Planned specialist agent work',
  parallel_dispatch: 'Ran specialist agents',
  result_collector: 'Combined agent outputs',
  critic_verification: 'Reviewed output quality',
  synthesizer: 'Prepared the final response',
  classify_intent: 'Classified the request and selected a route',
  contextual_query_resolution: 'Resolved the follow-up from conversation context',
  query_rewriter: 'Checked whether the query needed rewriting',
  plan: 'Prepared an execution plan',
  planner: 'Prepared an execution plan',
  tool_planner: 'Selected tools for the request',
  parallel_tool_execution: 'Ran selected tools',
  check_retrieval: 'Checked whether document retrieval was needed',
  retrieve_context: 'Searched saved documents and memory',
  grade_documents: 'Checked retrieved evidence (CRAG)',
  execute_web_search: 'Searched the web',
  execute_tools: 'Executed tools',
  generate_response: 'Generated the response',
  evidence_checker: 'Checked the answer against available evidence',
  reflect: 'Reviewed the answer quality',
  memory_write: 'Saved a memory',
  clarification: 'Prepared a clarification request',
};

function formatExecutionDuration(durationMs: number): string {
  if (durationMs < 1000) return '<1 sec';
  const totalSeconds = Math.max(0, Math.round(durationMs / 1000));
  if (totalSeconds < 60) return `${totalSeconds} sec`;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return seconds ? `${minutes}m ${seconds}s` : `${minutes}m`;
}

/** Shows server-measured elapsed time and recorded execution stages, never hidden chain-of-thought. */
function ExecutionThoughtDisclosure({
  metrics,
  hasAnswer,
}: {
  metrics: DeveloperMetrics | null;
  hasAnswer: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const trace = (metrics?.execution_trace || []).filter((item) => item?.name);
  const traceDuration = trace.reduce(
    (total, item) => total + (Number(item.duration_ms) || 0),
    0,
  );
  const measuredDuration = Math.max(Number(metrics?.latency_ms) || 0, traceDuration);
  if (!hasAnswer || measuredDuration <= 0) return null;

  return (
    <section className="mb-3 text-foreground-3">
      <button
        type="button"
        aria-expanded={expanded}
        onClick={() => setExpanded((current) => !current)}
        className="inline-flex items-center gap-1.5 rounded-md py-1 text-[13px] hover:text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
      >
        <span>Thought for {formatExecutionDuration(measuredDuration)}</span>
        <ChevronRight className={`h-3.5 w-3.5 transition-transform ${expanded ? 'rotate-90' : ''}`} />
      </button>

      {expanded && (
        <ol className="mt-2 ml-1 space-y-0.5" aria-label="Actual execution path">
          {trace.length === 0 ? (
            <li className="py-1 text-[12px] text-foreground-3">
              The server did not return an execution path for this response.
            </li>
          ) : trace.map((item: ExecutionTraceItem, index) => {
            const label = item.name === 'query_rewriter' && item.status === 'EXECUTED'
              ? item.metadata?.rewritten
                ? 'Resolved the follow-up using conversation context'
                : 'Checked the query; original wording was retained'
              : EXECUTION_STEP_LABELS[item.name] || item.name.replaceAll('_', ' ');
            const skipped = item.status === 'BYPASSED';
            const failed = item.status === 'FAILED';
            return (
              <li key={`${item.name}-${index}`} className="relative flex gap-3 pb-3 last:pb-0">
                {index < trace.length - 1 && (
                  <span aria-hidden="true" className="absolute left-[8px] top-5 bottom-0 w-px bg-border/70" />
                )}
                <span className={`relative z-10 mt-0.5 flex h-[17px] w-[17px] shrink-0 items-center justify-center rounded-full bg-background ${failed ? 'text-rose-400' : skipped ? 'text-foreground-3/60' : 'text-foreground-3'}`}>
                  <Clock3 className="h-3.5 w-3.5" />
                </span>
                <span className="min-w-0">
                  <span className={`block text-[13px] leading-5 ${skipped ? 'text-foreground-3/70' : 'text-foreground-2'}`}>
                    {label}{skipped ? ' · skipped' : failed ? ' · failed' : ''}
                    {item.duration_ms ? <span className="ml-2 text-[11px] text-foreground-3">{Math.round(item.duration_ms)} ms</span> : null}
                  </span>
                  {skipped && <span className="mt-0.5 block text-[11px] leading-4 text-foreground-3">Not needed for this request.</span>}
                  {failed && <span className="mt-0.5 block text-[11px] leading-4 text-foreground-3">This stage reported a failure.</span>}
                </span>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}

interface ChatFilesModalProps {
  onClose: () => void;
  documents: any[];
  onRefresh: () => Promise<void>;
  token: string;
  chatId?: string;
  onSuccess?: (msg: string) => void;
  onError?: (msg: string) => void;
}

function ChatFilesModal({ onClose, documents, onRefresh, token, chatId, onSuccess, onError }: ChatFilesModalProps) {
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState('');
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [dragActive, setDragActive] = useState(false);
  const [artifacts, setArtifacts] = useState<any[]>([]);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const fetchArtifacts = useCallback(async () => {
    try {
      const endpoint = chatId ? `/artifacts/session/${chatId}` : '/artifacts';
      const res = await apiRequest<{ artifacts?: any[] }>(endpoint);
      setArtifacts(Array.isArray(res?.artifacts) ? res.artifacts : []);
    } catch {
      setArtifacts([]);
    }
  }, [chatId]);

  useEffect(() => {
    fetchArtifacts();
  }, [fetchArtifacts, documents]);

  const handleDeleteArtifact = async (artId: string, filename: string) => {
    if (!confirm(`Delete "${filename}"? This cannot be undone.`)) return;
    try {
      await apiRequest(`/artifacts/${artId}`, { method: 'DELETE' });
      await fetchArtifacts();
      onSuccess?.(`"${filename}" deleted`);
    } catch (err: any) {
      onError?.(err.message || 'Failed to delete generated file');
    }
  };

  const formatBytes = (bytes: number) => {
    if (bytes === 0) return '0 Bytes';
    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
  };

  const handleUpload = async (file: File) => {
    setUploading(true);
    setUploadError(null);
    try {
      const indexed = await uploadAndIndexDocument(file, chatId, (doc) => {
        setUploadProgress(`${doc.progress}% — ${doc.stage}`);
      });

      await onRefresh();
      onSuccess?.(`"${file.name}" uploaded and indexed (${indexed.chunk_count} searchable chunks)`);
    } catch (err: any) {
      const msg = err.message || 'Failed to upload document';
      setUploadError(msg);
      onError?.(msg);
    } finally {
      setUploading(false);
      setUploadProgress('');
    }
  };

  const handleDelete = async (docId: string, filename: string) => {
    if (!confirm(`Delete "${filename}"? This cannot be undone.`)) return;
    try {
      const response = await fetch(`${BASE_URL}/documents/${docId}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${token}` }
      });
      if (!response.ok) throw new Error('Failed to delete document');
      await onRefresh();
      onSuccess?.(`"${filename}" deleted`);
    } catch (err: any) {
      onError?.(err.message || 'Failed to delete document');
    }
  };

  const handleDownload = async (docId: string, filename: string) => {
    try {
      const response = await fetch(`${BASE_URL}/documents/${docId}/download`, {
        headers: {
          Authorization: `Bearer ${token}`
        }
      });
      if (!response.ok) throw new Error('Download failed');
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err: any) {
      alert(err.message || 'Failed to download document');
    }
  };

  const handleDrag = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.type === "dragenter" || e.type === "dragover") {
      setDragActive(true);
    } else if (e.type === "dragleave") {
      setDragActive(false);
    }
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setDragActive(false);
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      handleUpload(e.dataTransfer.files[0]);
    }
  };

  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files[0]) {
      handleUpload(e.target.files[0]);
    }
  };

  return (
    <div className="fixed inset-0 bg-black/60 backdrop-blur-sm z-50 flex items-center justify-center p-4 animate-fade-in">
      <div className="bg-surface border border-border rounded-2xl w-full max-w-2xl shadow-2xl overflow-hidden flex flex-col max-h-[85vh] animate-scale-in">
        {/* Header */}
        <div className="px-6 py-4 border-b border-border flex items-center justify-between bg-surface-2/30">
          <div className="flex items-center gap-2">
            <FolderClosed className="w-5 h-5 text-accent" />
            <div>
              <h3 className="text-sm font-bold text-foreground">
                {chatId ? 'Files in This Chat' : 'Workspace Files'}
              </h3>
              <p className="text-[10px] text-foreground-3">
                {documents.length + artifacts.length} file{(documents.length + artifacts.length) !== 1 ? 's' : ''} {chatId ? 'in this chat' : 'total'}
              </p>
            </div>
          </div>
          <button onClick={onClose} className="p-1 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-2 transition-all">
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Upload box */}
        <div className="p-6 border-b border-border bg-surface-2/10">
          <input ref={fileInputRef} type="file" className="hidden" onChange={handleFileSelect} />
          
          {uploading ? (
            <div className="border border-dashed border-accent/30 bg-accent/5 rounded-xl p-8 flex flex-col items-center justify-center gap-3">
              <RefreshCw className="w-8 h-8 text-accent animate-spin" />
              <div className="text-center">
                <p className="text-xs font-semibold text-foreground">Uploading file...</p>
                <p className="text-[10px] text-foreground-3 mt-1">{uploadProgress || 'Scanning, extracting, embedding, and indexing contents'}</p>
              </div>
            </div>
          ) : (
            <div 
              onClick={() => fileInputRef.current?.click()}
              onDragEnter={handleDrag}
              onDragLeave={handleDrag}
              onDragOver={handleDrag}
              onDrop={handleDrop}
              className={`border border-dashed rounded-xl p-6 text-center cursor-pointer transition-all flex flex-col items-center justify-center gap-2 ${
                dragActive 
                  ? 'border-accent bg-accent/5 scale-[1.01]' 
                  : 'border-border/80 hover:border-accent/40 bg-surface-2/45 hover:bg-surface-2/80'
              }`}
            >
              <Upload className="w-6 h-6 text-foreground-3" />
              <div className="space-y-0.5">
                <p className="text-xs font-semibold text-foreground">Drag file here or click to browse</p>
                <p className="text-[10px] text-foreground-3">Supports PDF, DOCX, XLSX, PPTX, TXT, MD, CSV, Images (Max 10MB)</p>
              </div>
            </div>
          )}

          {uploadError && (
            <div className="mt-3 p-2.5 rounded-lg border border-red-500/20 bg-red-500/5 text-[10px] font-medium text-red-400">
              {uploadError}
            </div>
          )}
        </div>

        {/* Scrollable File List */}
        <div className="flex-1 overflow-y-auto px-6 py-4 space-y-2">
          {documents.length === 0 && artifacts.length === 0 ? (
            <div className="py-12 text-center text-foreground-3 text-xs italic flex flex-col items-center gap-2">
              <Files className="w-8 h-8 text-foreground-3/55" />
              <span>No files uploaded or generated in this workspace yet.</span>
            </div>
          ) : (
            <>
              {artifacts.map((art) => (
                <div key={`art-${art.id}`} className="flex items-center justify-between p-3 rounded-xl border border-border bg-surface-2/50 hover:bg-surface-2 hover:border-accent/20 transition-all duration-150">
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="w-8 h-8 rounded-lg bg-purple-500/10 flex items-center justify-center text-purple-400 flex-shrink-0">
                      <FileText className="w-4 h-4" />
                    </div>
                    <div className="min-w-0">
                      <p className="text-xs font-semibold text-foreground truncate max-w-[280px] sm:max-w-[360px]" title={art.filename}>
                        {art.filename}
                      </p>
                      <div className="flex items-center gap-2 mt-0.5">
                        <span className="text-[9px] text-foreground-3">{formatBytes(art.size_bytes || 0)}</span>
                        <span className="w-1 h-1 rounded-full bg-border" />
                        <span className="px-1.5 py-0.5 rounded-full text-[8px] font-bold uppercase tracking-wider bg-purple-500/10 text-purple-300 border border-purple-500/20">
                          {art.type || 'generated'}
                        </span>
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-1 flex-shrink-0">
                    <Tooltip content="Download file" side="top">
                      <button
                        onClick={() => downloadAuthenticatedArtifact(`/api/v1/artifacts/${art.id}/download`, art.filename).catch((err) => onError?.(err.message || 'Download failed'))}
                        className="p-1.5 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-3 transition-all"
                        aria-label="Download generated file"
                      >
                        <Download className="w-3.5 h-3.5" />
                      </button>
                    </Tooltip>
                    <Tooltip content="Delete file" side="top">
                      <button
                        onClick={() => handleDeleteArtifact(art.id, art.filename)}
                        className="p-1.5 rounded-lg text-foreground-3 hover:text-red-400 hover:bg-red-500/10 transition-all"
                        aria-label="Delete generated file"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </Tooltip>
                  </div>
                </div>
              ))}
              {documents.map((doc) => (
              <div key={doc.id} className="flex items-center justify-between p-3 rounded-xl border border-border bg-surface-2/50 hover:bg-surface-2 hover:border-accent/20 transition-all duration-150">
                <div className="flex items-center gap-3 min-w-0">
                  <div className="w-8 h-8 rounded-lg bg-accent/10 flex items-center justify-center text-accent flex-shrink-0">
                    <FileText className="w-4 h-4" />
                  </div>
                  <div className="min-w-0">
                    <p className="text-xs font-semibold text-foreground truncate max-w-[280px] sm:max-w-[360px]" title={doc.filename}>
                      {doc.filename}
                    </p>
                    <div className="flex items-center gap-2 mt-0.5">
                      <span className="text-[9px] text-foreground-3">{formatBytes(doc.size_bytes)}</span>
                      <span className="w-1 h-1 rounded-full bg-border" />
                      <span className={`px-1.5 py-0.5 rounded-full text-[8px] font-bold uppercase tracking-wider ${
                        doc.status === 'ready' 
                          ? 'bg-green-500/10 text-green-400 border border-green-500/15'
                          : doc.status === 'failed'
                          ? 'bg-red-500/10 text-red-400 border border-red-500/15'
                          : 'bg-yellow-500/10 text-yellow-400 border border-yellow-500/15 animate-pulse'
                      }`}>
                        {doc.status}
                      </span>
                    </div>
                  </div>
                </div>

                <div className="flex items-center gap-1 flex-shrink-0">
                  <Tooltip content="Download file" side="top">
                    <button onClick={() => handleDownload(doc.id, doc.filename)} className="p-1.5 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-3 transition-all" aria-label="Download document">
                      <Download className="w-3.5 h-3.5" />
                    </button>
                  </Tooltip>
                  <Tooltip content="Delete file" side="top">
                    <button onClick={() => handleDelete(doc.id, doc.filename)} className="p-1.5 rounded-lg text-foreground-3 hover:text-red-400 hover:bg-red-500/10 transition-all" aria-label="Delete document">
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </Tooltip>
                </div>
              </div>
              ))}
            </>
          )}
        </div>
      </div>
    </div>
  );
}

// Global user file modal portal helper component
export const UserFileModal = React.memo(function UserFileModal({
  file,
  onClose,
}: {
  file: { name: string; content: string } | null;
  onClose: () => void;
}) {
  if (!file) return null;
  return (
    <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4 animate-fade-in">
      <div className="bg-surface border border-border-2 rounded-2xl max-w-3xl w-full p-5 space-y-4 shadow-2xl">
        <div className="flex items-center justify-between border-b border-border pb-3">
          <div className="flex items-center gap-2">
            <FileText className="w-4 h-4 text-accent" />
            <span className="font-bold text-sm text-foreground">{file.name}</span>
            <span className="text-xs text-foreground-3">({file.content.length.toLocaleString()} chars)</span>
          </div>
          <button
            onClick={onClose}
            className="p-1 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-2 transition-all"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
        <pre className="w-full max-h-[60vh] overflow-y-auto rounded-xl bg-surface-2 p-4 text-xs font-mono text-foreground border border-border whitespace-pre-wrap break-words leading-relaxed select-text">
          {file.content}
        </pre>
        <div className="flex justify-end">
          <button
            onClick={onClose}
            className="px-4 py-1.5 rounded-lg bg-accent text-white text-xs font-semibold hover:opacity-90 transition-all"
          >
            Close
          </button>
        </div>
      </div>
    </div>
  );
});

// Image Lightbox Modal helper component
export const ImageLightboxModal = React.memo(function ImageLightboxModal({
  imageUrl,
  onClose,
}: {
  imageUrl: string | null;
  onClose: () => void;
}) {
  if (!imageUrl) return null;

  const handleOpenOriginal = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();

    if (imageUrl.startsWith('data:')) {
      try {
        const parts = imageUrl.split(';base64,');
        const mime = parts[0].replace('data:', '') || 'image/png';
        const bstr = atob(parts[1]);
        let n = bstr.length;
        const u8arr = new Uint8Array(n);
        while (n--) {
          u8arr[n] = bstr.charCodeAt(n);
        }
        const blob = new Blob([u8arr], { type: mime });
        const blobUrl = URL.createObjectURL(blob);
        const win = window.open(blobUrl, '_blank');
        if (!win) {
          const a = document.createElement('a');
          a.href = blobUrl;
          a.download = `image-${Date.now()}.${mime.split('/')[1] || 'png'}`;
          a.click();
        }
      } catch {
        window.open(imageUrl, '_blank');
      }
    } else {
      window.open(imageUrl, '_blank');
    }
  };

  const handleDownload = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    const a = document.createElement('a');
    a.href = imageUrl;
    a.download = `image-${Date.now()}.png`;
    a.click();
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-black/90 backdrop-blur-md flex flex-col items-center justify-center p-4 sm:p-6 animate-fade-in select-none"
      onClick={onClose}
    >
      {/* Top action bar */}
      <div
        className="w-full max-w-5xl flex items-center justify-between mb-3 px-2 z-10"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-2">
          <span className="text-xs font-medium text-[#BDBDBD] bg-white/10 px-3 py-1 rounded-full border border-white/10 backdrop-blur-sm">
            Image Preview
          </span>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleDownload}
            className="px-3 py-1.5 rounded-xl bg-white/10 hover:bg-white/20 text-white border border-white/15 transition-all shadow-md flex items-center gap-1.5 text-xs font-medium backdrop-blur-sm active:scale-95"
            title="Download Image"
          >
            <Download className="w-3.5 h-3.5" />
            <span>Download</span>
          </button>
          <button
            type="button"
            onClick={handleOpenOriginal}
            className="px-3 py-1.5 rounded-xl bg-white/10 hover:bg-white/20 text-white border border-white/15 transition-all shadow-md flex items-center gap-1.5 text-xs font-medium backdrop-blur-sm active:scale-95"
            title="Open original image in new tab"
          >
            <ExternalLink className="w-3.5 h-3.5" />
            <span>Open Original</span>
          </button>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-xl bg-white/10 hover:bg-white/20 text-white border border-white/15 transition-all shadow-md backdrop-blur-sm active:scale-95"
            title="Close (Esc)"
          >
            <X className="w-5 h-5" />
          </button>
        </div>
      </div>

      {/* Image container — sleek & screen proportional */}
      <div
        className="relative max-w-5xl max-h-[82vh] flex items-center justify-center"
        onClick={(e) => e.stopPropagation()}
      >
        <img
          src={imageUrl}
          alt="Expanded preview"
          className="max-h-[80vh] max-w-full rounded-2xl object-contain shadow-2xl border border-white/15 animate-scale-up"
        />
      </div>
    </div>
  );
});


