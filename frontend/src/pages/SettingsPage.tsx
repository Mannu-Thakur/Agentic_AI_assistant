import { useState, useEffect, useRef, useCallback, memo, useMemo } from 'react';
import { useSearchParams, useNavigate } from 'react-router-dom';
import { useUIStore } from '../store/uiStore';
import { useAuthStore } from '../store/authStore';
import { useChatStore, Provider } from '../store/chatStore';
import { Tooltip } from '../components/ui/Tooltip';
import { CustomSelect, SelectOption } from '../components/ui/CustomSelect';
import { ToastContainer } from '../components/ui/Toast';
import { useToast } from '../hooks/useToast';
import type { ToastType } from '../hooks/useToast';
import {
  User, Sliders, Key,
  Brain, Zap, Save, Eye, EyeOff,
  Check, Trash2, LogOut, Cpu, AlertCircle, Shield, Loader2, Download,
  RefreshCw, ArrowLeft, FolderClosed, UploadCloud, CheckCircle2,
  XCircle, FileText, FileCode, Sparkles, Calendar, Info, ChevronRight,
  Database, Layers, Scissors, HardDrive, Plus, Monitor,
  Sun, Moon, Globe, Type, Archive, Link2, RotateCcw,
  Copy, CheckCheck, Radio, PlusCircle, BarChart2,
  Bell, Mic, MicOff, Volume2, ExternalLink, GitBranch
} from 'lucide-react';
import { apiRequest, apiRequestWithWakeup, BASE_URL } from '../services/api';
import { ProviderKeyManager } from '../services/providerKeyManager';
import { performLogout } from '../services/ssoApi';
import { SsoAccountSection } from '../components/auth/SsoAccountSection';

// -------------------------------------------------------------
// Types & Constants
// -------------------------------------------------------------

type SettingsTab = 'general' | 'datacontrols' | 'models' | 'generation' | 'features' | 'mcpservers' | 'documents' | 'memories' | 'account' | 'appearance' | 'personalization' | 'voice' | 'storage' | 'notifications' | 'shortcuts' | 'usage' | 'profile' | 'connections' | 'git' | 'environments';

const TABS: { id: SettingsTab | 'chat'; label: string; icon: React.ElementType; group?: string }[] = [
  { id: 'chat',            label: 'Back to Chat',       icon: ArrowLeft,    },
  // ── Personal ──────────────────────────────────────────────────────────
  { id: 'general',         label: 'General',            icon: Sliders,      group: 'Personal' },
  { id: 'profile',         label: 'Profile',            icon: User,         group: 'Personal' },
  { id: 'appearance',      label: 'Appearance',         icon: Monitor,      group: 'Personal' },
  { id: 'personalization', label: 'Personalization',    icon: Sparkles,     group: 'Personal' },
  { id: 'notifications',   label: 'Notifications',      icon: Radio,        group: 'Personal' },
  { id: 'voice',           label: 'Voice',              icon: Radio,        group: 'Personal' },
  { id: 'shortcuts',       label: 'Keyboard Shortcuts', icon: Zap,          group: 'Personal' },
  { id: 'usage',           label: 'Usage & Free Limits', icon: BarChart2,   group: 'Personal' },
  { id: 'storage',         label: 'Storage',            icon: HardDrive,    group: 'Personal' },
  { id: 'datacontrols',    label: 'Data Controls',      icon: Database,     group: 'Personal' },
  { id: 'memories',        label: 'Semantic Memory',    icon: Brain,        group: 'Personal' },
  { id: 'account',         label: 'Account & Security', icon: Shield,       group: 'Personal' },
  // ── Integrations ──────────────────────────────────────────────────────
  { id: 'models',          label: 'AI Models',          icon: Cpu,          group: 'Integrations' },
  { id: 'generation',      label: 'Generation',         icon: Zap,          group: 'Integrations' },
  { id: 'features',        label: 'AI Features',        icon: Sparkles,     group: 'Integrations' },
  { id: 'mcpservers',      label: 'MCP Servers',        icon: Link2,        group: 'Integrations' },
  { id: 'connections',     label: 'Connections',        icon: Link2,        group: 'Integrations' },
  { id: 'documents',       label: 'Documents & RAG',    icon: FolderClosed, group: 'Integrations' },
  // ── Coding ────────────────────────────────────────────────────────────
  { id: 'git',             label: 'Git',                icon: FileCode,     group: 'Coding' },
  { id: 'environments',    label: 'Environments',       icon: Layers,       group: 'Coding' },
];


const PROVIDER_METADATA: Record<string, { name: string; label: string; placeholder: string; desc: string }> = {
  alibaba:    { name: 'Alibaba',        label: 'Alibaba API Key',       placeholder: 'Enter Alibaba DashScope API Key...',      desc: 'Flagship Qwen reasoning & chat models' },
  openai:     { name: 'OpenAI',         label: 'OpenAI API Key',        placeholder: 'Enter OpenAI API Key (sk-...)...',        desc: 'Flagship GPT-4, GPT-5 & o1 reasoning models' },
  google:     { name: 'Google Gemini',  label: 'Google Gemini API Key', placeholder: 'Enter Google Gemini API Key (AIza...)...', desc: 'Google Gemini multimodal reasoning models' },
  anthropic:  { name: 'Anthropic',      label: 'Anthropic API Key',     placeholder: 'Enter Anthropic API Key (sk-ant-...)...',  desc: 'Claude reasoning & text analysis models' },
  deepseek:   { name: 'DeepSeek',       label: 'DeepSeek API Key',      placeholder: 'Enter DeepSeek API Key (sk-...)...',       desc: 'Highly optimized deep reasoning chat models' },
  glm:        { name: 'GLM',            label: 'GLM API Key',           placeholder: 'Enter GLM API Key (e.g. identifier.secret)...', desc: 'Zhipu AI flagship multilingual chat models' },
  groq:       { name: 'Groq',           label: 'Groq API Key',          placeholder: 'Enter Groq API Key (gsk-...)...',          desc: 'Ultra-fast Llama-3 & Mixtral models' },
  openrouter: { name: 'OpenRouter',     label: 'OpenRouter API Key',    placeholder: 'Enter OpenRouter API Key (sk-or-...)...',  desc: 'Access hundreds of models under a unified API key' },
};

const SEARCH_PROVIDER_IDS = ['tavily', 'serpapi', 'exa'];

const SEARCH_PROVIDER_METADATA: Record<string, { name: string; label: string; placeholder: string; desc: string; docsUrl: string }> = {
  tavily:  { name: 'Tavily',  label: 'Tavily API Key',  placeholder: 'tvly-...',             desc: 'AI-curated web search. Best quality results.',      docsUrl: 'https://app.tavily.com/home' },
  serpapi: { name: 'SerpAPI', label: 'SerpAPI Key',     placeholder: 'Enter SerpAPI key...', desc: 'Real Google Search results via JSON API.',          docsUrl: 'https://serpapi.com/manage-api-key' },
  exa:     { name: 'Exa AI',  label: 'Exa AI API Key',  placeholder: 'Enter Exa API key...', desc: 'Neural semantic search — best for deep research.',  docsUrl: 'https://dashboard.exa.ai/api-keys' },
};

interface DocumentFile {
  id: string;
  filename: string;
  file_type: string;
  size_bytes: number;
  status: 'processing' | 'ready' | 'failed';
  stage: string;
  progress: number;
  chunk_count: number;
  error_message?: string;
  uploaded_at: string;
}

interface SemanticMemory {
  id: string;
  category: 'fact' | 'preference' | 'goal' | 'topic';
  content: string;
  importance_score: number;
  created_at: string;
}

interface RemoteMcpServerItem {
  id: string;
  name: string;
  url: string;
  transport_type: string;
  auth_header?: string | null;
  is_enabled: boolean;
  created_at: string;
  tool_count: number;
  discovered_tools?: { name: string; description: string; schema: any }[];
}


type IngestionStep = {
  id: string;
  icon: React.ElementType;
  label: string;
  detail: string;
};

const INGESTION_STEPS: IngestionStep[] = [
  { id: 'connecting', icon: Zap,         label: 'Connecting to server', detail: 'Waiting for the backend before sending the file' },
  { id: 'queued',     icon: UploadCloud, label: 'Upload received',     detail: 'The file is stored and queued for ingestion' },
  { id: 'extracting', icon: FileText,    label: 'Extracting text',     detail: 'Reading text and page structure from the document' },
  { id: 'chunking',   icon: Scissors,    label: 'Preparing chunks',    detail: 'Splitting extracted text into searchable passages' },
  { id: 'embedding',  icon: Cpu,         label: 'Creating embeddings', detail: 'Encoding passages for semantic retrieval' },
  { id: 'indexing',   icon: HardDrive,   label: 'Updating indexes',   detail: 'Writing semantic vectors and BM25 keyword entries' },
  { id: 'ready',      icon: Database,    label: 'Ready for chat',      detail: 'Hybrid retrieval can use this document now' },
];

// ── Curated model list — only reliably-working providers ────────────────────
// Gemini (direct via Google API key) and Groq production models.
// Do NOT add OpenRouter/OpenAI/Anthropic/DeepSeek here — they require paid keys
// and their availability varies. Users with those keys can use the API key settings.
const ALL_MODELS = [
  // ── Google Gemini (Direct) ─────────────────────────────────────────────────
  { id: 'gemini-3.8-flash',            label: 'Gemini 3.8 Flash',      provider: 'Google Gemini', apiProvider: 'google', badge: 'Recommended' },
  { id: 'gemini-3.6-flash',            label: 'Gemini 3.6 Flash',      provider: 'Google Gemini', apiProvider: 'google', badge: 'Fast' },
  { id: 'gemini-3.5-flash-lite',       label: 'Gemini 3.5 Flash-Lite', provider: 'Google Gemini', apiProvider: 'google', badge: 'Lowest cost' },

  // ── Groq production models ────────────────────────────────────────────────
  { id: 'openai/gpt-oss-20b',          label: 'GPT-OSS 20B',            provider: 'Groq',          apiProvider: 'groq',   badge: 'Fast' },
  { id: 'openai/gpt-oss-120b',         label: 'GPT-OSS 120B',           provider: 'Groq',          apiProvider: 'groq',   badge: 'Powerful' },

  // ── OpenAI ────────────────────────────────────────────────────────────────
  { id: 'gpt-4o-mini',                 label: 'GPT-4o mini',            provider: 'OpenAI',        apiProvider: 'openai', badge: 'Reliable' },
];

const MCP_TRANSPORT_OPTIONS: SelectOption[] = [
  {
    value: 'http_jsonrpc',
    label: 'HTTP POST (JSON-RPC 2.0)',
    description: 'Standard stateless JSON-RPC over HTTP',
    icon: Zap,
  },
  {
    value: 'http_sse',
    label: 'Server-Sent Events (SSE)',
    description: 'Streaming event stream transport',
    icon: Radio,
  },
];


import { detectUserLocation } from '../services/locationService';
export { detectUserLocation };

// -------------------------------------------------------------
// -- Premium Toggle Switch ------------------------------------
// -------------------------------------------------------------

const Toggle = memo(function Toggle({
  checked,
  onChange,
  label,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label?: string;
}) {
  const handleKeyDown = useCallback((e: React.KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      onChange(!checked);
    }
  }, [checked, onChange]);

  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      onClick={(e) => {
        e.stopPropagation();
        onChange(!checked);
      }}
      onKeyDown={handleKeyDown}
      className={`relative inline-flex w-11 h-6 rounded-full flex-shrink-0 cursor-pointer p-0.5
        transition-colors duration-200 ease-in-out outline-none
        focus-visible:ring-2 focus-visible:ring-blue-500/40 active:scale-[0.96]
        ${checked
          ? 'bg-blue-600 shadow-[0_0_12px_rgba(37,99,235,0.35)]'
          : 'bg-[#222225] border border-[#333338] hover:bg-[#2a2a2e]'
        }`}
    >
      <span
        className={`pointer-events-none inline-block w-5 h-5 rounded-full bg-white shadow-md transform
          transition-transform duration-200 ease-in-out
          ${checked ? 'translate-x-5' : 'translate-x-0 bg-[#8e8e93]'}`}
      />
    </button>
  );
});

// -------------------------------------------------------------
// -- Setting Row -----------------------------------------------
// -------------------------------------------------------------

const SettingRow = memo(function SettingRow({
  label, desc, children, danger,
}: { label: string; desc?: string; children: React.ReactNode; danger?: boolean }) {
  return (
    <div className={`settings-row flex items-center justify-between py-4.5 border-b border-border/60 last:border-0 gap-6 transition-colors duration-150 relative
      ${danger ? 'text-rose-400' : 'text-foreground'}`}
    >
      <div className="min-w-0 flex-1 pr-4">
        <p className="text-sm font-semibold text-foreground tracking-tight">{label}</p>
        {desc && <p className="text-xs text-foreground-3 mt-1 leading-relaxed">{desc}</p>}
      </div>
      <div className="flex-shrink-0 flex items-center">{children}</div>
    </div>
  );
});

// ─────────────────────────────────────────────────────────────
// ── Section Card ─────────────────────────────────────────────
// ─────────────────────────────────────────────────────────────

const SectionCard = memo(function SectionCard({
  title, children, className = '',
}: { title: string; children: React.ReactNode; className?: string }) {
  return (
    <div className={`rounded-2xl border border-border/80 bg-surface/90 shadow-sm transition-colors duration-200 relative overflow-visible ${className}`}>
      <div className="settings-card-header px-6 py-4 bg-surface-2/40 border-b border-border/60 rounded-t-2xl flex items-center justify-between">
        <h3 className="text-[11px] font-bold uppercase tracking-wider text-foreground-3">{title}</h3>
      </div>
      <div className="settings-card-body px-6 py-2 divide-y divide-border/50">{children}</div>
    </div>
  );
});

// -------------------------------------------------------------
// -- Ingestion Progress ----------------------------------------
// -------------------------------------------------------------

const cleanErrorMessage = (raw: string): string => {
  if (!raw) return 'An unexpected error occurred during ingestion.';

  if (raw.includes('PERMISSION_DENIED') || raw.includes('denied access')) {
    return 'Google AI Studio denied project access for the configured Gemini key. The backend automatically switches to local neural embeddings on retry.';
  }

  // Distinguish a request timeout (the server was awake but processing took too long)
  // from a cold-start network failure (server was asleep / unreachable).
  // Timeouts show as AbortError AFTER the wake-up guard has already confirmed the
  // server is alive, so they are a different class of error.
  if (raw.toLowerCase().includes('abort') && !raw.toLowerCase().includes('reach')) {
    return 'The upload timed out — the server is running but the document is large or the connection is slow. Please try again; ingestion usually succeeds on the second attempt.';
  }

  if (
    raw.includes('Failed to fetch') ||
    raw.includes('NetworkError') ||
    raw.includes('Load failed') ||
    raw.includes('Unable to reach')
  ) {
    const isLocal =
      typeof window !== 'undefined' &&
      (window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1');

    if (isLocal) {
      return 'Unable to connect to the backend server. Please verify that your local backend is running on http://127.0.0.1:8000.';
    }

    const target = BASE_URL ? `(${BASE_URL})` : '';
    return `Unable to reach the backend server ${target}. If your backend is hosted on a free cloud platform (like Render), it may be waking up from sleep (cold start — please wait 30–60s and retry). Also check if your frontend domain is allowed in BACKEND_CORS_ORIGINS.`;
  }

  const jsonMatch = raw.match(/\{.*"message"\s*:\s*"([^"]+)".*\}/s);
  if (jsonMatch && jsonMatch[1]) {
    return jsonMatch[1];
  }
  return raw.replace(/^RuntimeError:\s*/i, '').replace(/^Indexing failed:\s*/i, '');
};

const IngestionProgress = memo(function IngestionProgress({
  filename, currentStep, done, error, progress,
}: {
  filename: string; currentStep: number; done: boolean; error: string | null; progress: number;
}) {
  return (
    <div className="mt-4 p-4 rounded-xl border border-border bg-surface-2/50 space-y-3">
      <div className="flex items-center gap-2">
        {done ? (
          <CheckCircle2 className="w-4 h-4 text-emerald-400 flex-shrink-0" />
        ) : error ? (
          <XCircle className="w-4 h-4 text-rose-400 flex-shrink-0" />
        ) : (
          <Loader2 className="w-4 h-4 text-blue-500 animate-spin flex-shrink-0" />
        )}
        <p className="text-xs font-semibold text-foreground truncate">
          {done ? 'Ingestion complete!' : error ? 'Ingestion failed' : `Processing: ${filename}`}
        </p>
      </div>

      {!error && (
        <div className="space-y-1">
          <div className="flex justify-between text-[10px] text-foreground-3">
            <span>Server indexing progress</span>
            <span>{progress}%</span>
          </div>
          <div className="h-1.5 rounded-full bg-surface-3 overflow-hidden">
            <div className="h-full rounded-full bg-blue-500 transition-all duration-500" style={{ width: `${Math.max(0, Math.min(100, progress))}%` }} />
          </div>
        </div>
      )}

      {error && (
        <div className="bg-rose-950/20 border border-rose-900/30 rounded-lg px-3 py-2.5 text-[10px] text-rose-300 leading-relaxed">
          <p className="font-semibold text-rose-400 mb-0.5">Indexing Notice</p>
          <p>{cleanErrorMessage(error)}</p>
        </div>
      )}

      {!error && (
        <div className="space-y-1.5">
          {INGESTION_STEPS.map((step, idx) => {
            const StepIcon = step.icon;
            const isActive = idx === currentStep && !done;
            const isDone   = done ? true : idx < currentStep;
            return (
              <div key={step.id} className="flex items-center gap-2.5">
                <div className={`w-5 h-5 rounded-full flex items-center justify-center flex-shrink-0 transition-all duration-300
                  ${isDone   ? 'bg-emerald-500/15 border border-emerald-500/30 text-emerald-400'
                  : isActive  ? 'bg-blue-500/15 border border-blue-500/30 text-blue-400'
                             : 'bg-surface-3 border border-border text-foreground-3 opacity-50'}`}>
                  {isDone
                    ? <Check className="w-2.5 h-2.5" />
                    : <StepIcon className="w-2.5 h-2.5" />
                  }
                </div>
                <div className="flex-1 min-w-0">
                  <p className={`text-[10px] font-semibold leading-none ${isDone ? 'text-emerald-400' : isActive ? 'text-blue-400' : 'text-foreground-3'}`}>
                    {step.label}
                  </p>
                  {isActive && (
                    <p className="text-[9px] text-foreground-3 mt-0.5 leading-normal">{step.detail}</p>
                  )}
                </div>
                {isActive && (
                  <div className="w-12 h-1 rounded-full bg-surface-3 overflow-hidden flex-shrink-0">
                    <div
                      className="h-full rounded-full animate-shimmer"
                      style={{
                        background: 'linear-gradient(90deg, rgba(59,130,246,0.3) 0%, rgba(59,130,246,1) 50%, rgba(59,130,246,0.3) 100%)',
                        backgroundSize: '200% 100%',
                      }}
                    />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
});

// -------------------------------------------------------------
// -- Pipeline Explainer ----------------------------------------
// -------------------------------------------------------------

const PipelineExplainer = memo(function PipelineExplainer() {
  const [open, setOpen] = useState(false);
  return (
    <div className="rounded-xl border border-border bg-surface-2/30 overflow-hidden transition-colors duration-200">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="w-full flex items-center gap-2.5 px-4 py-3 text-left hover:bg-surface-2/80 transition-colors duration-150"
      >
        <Info className="w-3.5 h-3.5 text-blue-400 flex-shrink-0" />
        <span className="text-xs font-semibold text-foreground flex-1">How document ingestion works</span>
        <ChevronRight className={`w-3.5 h-3.5 text-foreground-3 transition-transform duration-200 ${open ? 'rotate-90' : ''}`} />
      </button>
      {open && (
        <div className="px-4 pb-4 space-y-3 animate-slide-up">
          <div className="h-px bg-border" />
          <p className="text-[11px] text-foreground-2 leading-relaxed">
            When you upload a document, openChat runs a multi-stage ingestion pipeline to make it searchable by the AI:
          </p>
          <div className="grid gap-2">
            {[
              { icon: FileText, title: '1. Parse', body: 'The raw file (PDF, DOCX, XLSX) is read and its text content is extracted by a specialised parser.' },
              { icon: Scissors, title: '2. Chunk', body: 'The extracted text is split into smaller, overlapping segments (chunks) using a recursive character splitter to preserve sentence context.' },
              { icon: Cpu,      title: '3. Embed', body: 'Each chunk is passed through an embedding model which converts it into a high-dimensional vector capturing semantic meaning.' },
              { icon: Database, title: '4. Index', body: 'The vectors are stored in a local vector database. At query time, the AI retrieves similar chunks and injects them as context.' },
            ].map(({ icon: Icon, title, body }) => (
              <div key={title} className="flex gap-2.5 p-2.5 rounded-lg bg-surface border border-border">
                <div className="w-6 h-6 rounded-md bg-blue-500/10 border border-blue-500/20 flex items-center justify-center flex-shrink-0 mt-0.5">
                  <Icon className="w-3 h-3 text-blue-400" />
                </div>
                <div>
                  <p className="text-[10px] font-bold text-foreground">{title}</p>
                  <p className="text-[10px] text-foreground-3 leading-relaxed mt-0.5">{body}</p>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
});

// -------------------------------------------------------------
// -- API Key Field ---------------------------------------------
// -------------------------------------------------------------

const ApiKeyField = memo(function ApiKeyField({
  provider, initialMaskedKey, status, lastError, onSaveSuccess, onDeleteSuccess,
}: {
  provider: string;
  initialMaskedKey: string;
  status: string;
  lastError: string | null;
  onSaveSuccess: (updatedProvider: Provider) => void;
  onDeleteSuccess: () => void;
}) {
  const [val, setVal]             = useState(initialMaskedKey);
  const [show, setShow]           = useState(false);
  const [saveStep, setSaveStep]   = useState<string>('');
  const [loading, setLoading]     = useState(false);
  const [errorMsg, setErrorMsg]   = useState(lastError || '');
  const [isEditing, setIsEditing] = useState(false);

  useEffect(() => {
    const localHasKey = ProviderKeyManager.hasKey(provider);
    if (!isEditing) {
      setVal(initialMaskedKey || (localHasKey ? '••••••••••••••••' : ''));
    }
    setErrorMsg(lastError || '');
    setSaveStep('');
    setLoading(false);
  }, [initialMaskedKey, lastError, provider, isEditing]);

  const handleInputChange = useCallback((newVal: string) => {
    setVal(newVal);
    setErrorMsg('');
  }, []);

  const handleStartChange = useCallback(() => {
    setIsEditing(true);
    setVal('');
    setErrorMsg('');
    setShow(false);
    setTimeout(() => {
      document.getElementById(`key-input-${provider}`)?.focus();
    }, 50);
  }, [provider]);

  const handleCancelEdit = useCallback(() => {
    setIsEditing(false);
    const localHasKey = ProviderKeyManager.hasKey(provider);
    setVal(initialMaskedKey || (localHasKey ? '••••••••••••••••' : ''));
    setErrorMsg('');
  }, [initialMaskedKey, provider]);

  const handleSave = useCallback(async () => {
    const cleanKey = val.trim();
    if (!cleanKey || cleanKey.startsWith('••••') || cleanKey === '****' || loading) return;
    setLoading(true);
    setErrorMsg('');
    try {
      setSaveStep('Encrypting & Verifying Key...');
      await ProviderKeyManager.verifyKey(provider, cleanKey);
      setSaveStep('Fetching Providers...');
      let updatedProvider: Provider | undefined;
      try {
        const data = await apiRequest('/providers');
        useChatStore.getState().setProviders(data);
        updatedProvider = data.find((p: Provider) => p.id === provider);
      } catch {
        useChatStore.getState().updateProvider(provider, {
          status: 'VERIFIED',
          saved: true,
          verified: true,
          enabled: true,
        });
      }
      setIsEditing(false);
      setVal('••••••••••••••••');
      if (updatedProvider) {
        onSaveSuccess(updatedProvider);
      }
    } catch (err: unknown) {
      setSaveStep('');
      setErrorMsg((err as Error).message || 'Verification failed. Check that your key is valid.');
    } finally {
      setLoading(false);
      setSaveStep('');
    }
  }, [val, loading, provider, onSaveSuccess]);

  const handleDelete = useCallback(async () => {
    if (loading) return;
    setLoading(true);
    setErrorMsg('');
    setSaveStep('Removing key...');
    try {
      try {
        await apiRequest(`/api-keys/${provider}`, { method: 'DELETE' });
      } catch (err) {
        console.warn(`[ApiKeyField] Server delete notice for ${provider}:`, err);
      }
      ProviderKeyManager.removeKey(provider);
      try {
        const data = await apiRequest('/providers');
        useChatStore.getState().setProviders(data);
      } catch {
        useChatStore.getState().updateProvider(provider, {
          status: 'UNCONFIGURED',
          saved: false,
          verified: false,
          enabled: false,
        });
      }
      setVal('');
      setIsEditing(false);
      onDeleteSuccess();
    } catch (err: any) {
      console.error('Delete failed:', err);
      setErrorMsg(err.message || 'Failed to remove API key.');
    } finally {
      setLoading(false);
      setSaveStep('');
    }
  }, [loading, provider, onDeleteSuccess]);

  const isVerified = status === 'VERIFIED';
  const hasSavedKey = Boolean(initialMaskedKey || ProviderKeyManager.hasKey(provider));
  const isInputReadOnly = (isVerified && !isEditing) || loading;
  const meta = PROVIDER_METADATA[provider] || { label: provider, placeholder: 'Enter key...' };

  return (
    <div className="space-y-2 mt-3 bg-surface-2 p-3.5 rounded-xl border border-border animate-fade-in">
      <div className="flex items-center justify-between">
        <label className="text-[11px] font-semibold text-foreground-2 flex items-center gap-1.5">
          <Key className="w-3.5 h-3.5 text-foreground-3" />
          {meta.label}
        </label>
        <div className="flex items-center gap-1.5">
          {loading && saveStep && (
            <span className="text-[10px] text-blue-400 font-medium flex items-center gap-1">
              <Loader2 className="w-2.5 h-2.5 animate-spin" /> {saveStep}
            </span>
          )}
          {!loading && isEditing && (
            <span className="text-[10px] text-amber-400 font-semibold flex items-center gap-1">
              Editing Key
            </span>
          )}
          {!loading && !isEditing && isVerified && (
            <span className="text-[10px] text-emerald-400 font-semibold flex items-center gap-1">
              <Check className="w-2.5 h-2.5" /> Verified
            </span>
          )}
          {!loading && !isEditing && status === 'INVALID' && (
            <span className="text-[10px] text-rose-400 font-medium flex items-center gap-1">
              <AlertCircle className="w-2.5 h-2.5" /> Invalid Key
            </span>
          )}
          {!loading && !isEditing && status === 'ERROR' && (
            <span className="text-[10px] text-rose-400 font-medium flex items-center gap-1">
              <AlertCircle className="w-2.5 h-2.5" /> Provider Error
            </span>
          )}
        </div>
      </div>

      <div className="flex gap-2">
        <div className="relative flex-1">
          <input
            id={`key-input-${provider}`}
            type={show ? 'text' : 'password'}
            value={val}
            readOnly={isInputReadOnly}
            onChange={(e) => handleInputChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !isInputReadOnly && val.trim() && !loading) {
                e.preventDefault();
                handleSave();
              }
            }}
            placeholder={isEditing ? `Enter new ${meta.label}...` : initialMaskedKey ? '••••••••••••••••' : `Enter ${meta.label}...`}
            className={`w-full bg-background border rounded-lg px-3 py-2 pr-9 text-xs font-mono text-foreground
              placeholder:text-foreground-3 focus:outline-none transition-all duration-150 shadow-inner
              ${isInputReadOnly
                ? 'border-emerald-900/40 text-foreground-3 cursor-default select-none'
                : 'border-border focus:border-blue-500 focus:ring-1 focus:ring-blue-500/50'}`}
          />
          {!isInputReadOnly && !loading && (
            <button
              type="button"
              onClick={() => setShow((v) => !v)}
              className="absolute right-2 top-1/2 -translate-y-1/2 text-foreground-3 hover:text-foreground-2 transition-colors duration-150 cursor-pointer"
              aria-label={show ? 'Hide key' : 'Show key'}
            >
              {show ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
            </button>
          )}
        </div>

        {/* Primary Action Button(s) */}
        {isVerified && !isEditing ? (
          <>
            <button
              type="button"
              onClick={handleStartChange}
              disabled={loading}
              className="px-3.5 py-2 rounded-lg text-xs font-semibold border shadow-sm bg-surface-3 border-border text-foreground hover:bg-surface hover:text-foreground active:scale-[0.98] flex items-center gap-1.5 flex-shrink-0 transition-all duration-150 cursor-pointer"
            >
              Change
            </button>
            <button
              type="button"
              onClick={handleDelete}
              disabled={loading}
              className="px-2.5 rounded-lg border border-border bg-background hover:bg-surface text-foreground-3 hover:text-rose-400 flex items-center justify-center flex-shrink-0 transition-all duration-150 shadow-sm cursor-pointer"
              aria-label="Remove key"
              title="Delete API key"
            >
              {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}
            </button>
          </>
        ) : isEditing ? (
          <>
            <button
              type="button"
              onClick={handleSave}
              disabled={loading || !val.trim() || val.startsWith('••••')}
              className={`px-3.5 py-2 rounded-lg text-xs font-semibold transition-all duration-150 flex items-center gap-1.5 flex-shrink-0 border shadow-sm cursor-pointer
                ${loading || !val.trim() || val.startsWith('••••')
                  ? 'bg-surface-3 border-border text-foreground-3 cursor-not-allowed'
                  : 'bg-blue-600 border-blue-700 text-white hover:bg-blue-500 active:scale-[0.98]'}`}
            >
              {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
              {loading ? 'Verifying...' : 'Verify & Save'}
            </button>
            <button
              type="button"
              onClick={handleCancelEdit}
              disabled={loading}
              className="px-3 py-2 rounded-lg text-xs font-semibold border shadow-sm bg-surface-3 border-border text-foreground-2 hover:bg-surface hover:text-foreground active:scale-[0.98] flex items-center gap-1.5 flex-shrink-0 transition-all duration-150 cursor-pointer"
            >
              Cancel
            </button>
            {hasSavedKey && (
              <button
                type="button"
                onClick={handleDelete}
                disabled={loading}
                className="px-2.5 rounded-lg border border-border bg-background hover:bg-surface text-foreground-3 hover:text-rose-400 flex items-center justify-center flex-shrink-0 transition-all duration-150 shadow-sm cursor-pointer"
                aria-label="Remove key"
                title="Delete API key"
              >
                <Trash2 className="w-3.5 h-3.5" />
              </button>
            )}
          </>
        ) : (
          <>
            <button
              type="button"
              onClick={handleSave}
              disabled={loading || !val.trim() || val.startsWith('••••')}
              className={`px-3.5 py-2 rounded-lg text-xs font-semibold transition-all duration-150 flex items-center gap-1.5 flex-shrink-0 border shadow-sm cursor-pointer
                ${loading || !val.trim() || val.startsWith('••••')
                  ? 'bg-surface-3 border-border text-foreground-3 cursor-not-allowed'
                  : 'bg-blue-600 border-blue-700 text-white hover:bg-blue-500 active:scale-[0.98]'}`}
            >
              {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
              {loading ? 'Verifying...' : 'Verify & Save'}
            </button>
            {hasSavedKey && (
              <button
                type="button"
                onClick={handleDelete}
                disabled={loading}
                className="px-2.5 rounded-lg border border-border bg-background hover:bg-surface text-foreground-3 hover:text-rose-400 flex items-center justify-center flex-shrink-0 transition-all duration-150 shadow-sm cursor-pointer"
                aria-label="Remove key"
                title="Delete API key"
              >
                <Trash2 className="w-3.5 h-3.5" />
              </button>
            )}
          </>
        )}
      </div>

      {errorMsg && (
        <p className="text-[10px] text-rose-400 leading-normal mt-1.5 bg-rose-950/20 border border-rose-900/30 p-2.5 rounded-lg">
          {errorMsg}
        </p>
      )}
    </div>
  );
});

// -- Custom Select Options -------------------------------------
const THEME_OPTIONS: SelectOption[] = [
  { value: 'system', label: 'System', icon: Monitor, description: 'Sync with OS settings' },
  { value: 'dark', label: 'Dark', icon: Moon, description: 'Sleek pitch dark theme' },
  { value: 'light', label: 'Light', icon: Sun, description: 'Clean light mode' },
];

const CONTRAST_OPTIONS: SelectOption[] = [
  { value: 'system', label: 'System', icon: Monitor, description: 'Match system contrast' },
  { value: 'default', label: 'Default', icon: Eye, description: 'Standard UI contrast' },
  { value: 'high', label: 'High contrast', icon: Zap, description: 'Max contrast & borders' },
];

const ACCENT_OPTIONS: SelectOption[] = [
  { value: 'default', label: 'Default (Blue)', color: '#3b82f6', description: 'Electric Blue' },
  { value: 'emerald', label: 'Emerald', color: '#10b981', description: 'Vibrant Green' },
  { value: 'indigo', label: 'Indigo', color: '#6366f1', description: 'Deep Indigo' },
  { value: 'amber', label: 'Amber', color: '#f59e0b', description: 'Warm Amber' },
  { value: 'rose', label: 'Rose', color: '#f43f5e', description: 'Vivid Rose' },
  { value: 'violet', label: 'Violet', color: '#8b5cf6', description: 'Royal Violet' },
];

const LANGUAGE_OPTIONS: SelectOption[] = [
  { value: 'Auto-detect', label: 'Auto-detect', icon: Globe, description: 'Automatic detection' },
  { value: 'English', label: 'English', description: 'English (US)' },
  { value: 'Hindi', label: 'Hindi', description: 'à¤¹à¤¿à¤¨à¥à¤¦à¥€' },
  { value: 'Spanish', label: 'Spanish', description: 'EspaÃ±ol' },
  { value: 'French', label: 'French', description: 'FranÃ§ais' },
  { value: 'German', label: 'German', description: 'Deutsch' },
  { value: 'Japanese', label: 'Japanese', description: 'æ—¥æœ¬èªž' },
  { value: 'Chinese', label: 'Chinese', description: 'ä¸­æ–‡' },
];

const FONT_SIZE_OPTIONS: SelectOption[] = [
  { value: 'sm', label: 'Small', icon: Type, description: '13px compact scaling' },
  { value: 'base', label: 'Default', icon: Type, description: '15px standard size' },
  { value: 'lg', label: 'Large', icon: Type, description: '17px enhanced scale' },
];

const MEMORY_CATEGORY_OPTIONS: SelectOption[] = [
  { value: 'fact', label: 'Fact', description: 'Core user fact' },
  { value: 'preference', label: 'Preference', description: 'User preference' },
  { value: 'goal', label: 'Goal', description: 'User objective' },
  { value: 'topic', label: 'Topic', description: 'Subject area' },
];

// -----------------------------------------------------------------
// ── PersonalizationTab ────────────────────────────────────────────
// -----------------------------------------------------------------
function PersonalizationTab({ addToast }: { addToast: (m: string, t?: ToastType) => void }) {
  const [instructions, setInstructions] = useState(() => localStorage.getItem('custom_instructions') || '');
  const [style, setStyle] = useState(() => localStorage.getItem('response_style') || 'balanced');
  const [lang, setLang] = useState(() => localStorage.getItem('preferred_language') || 'python');
  const [saved, setSaved] = useState(false);

  const handleSave = () => {
    localStorage.setItem('custom_instructions', instructions);
    localStorage.setItem('response_style', style);
    localStorage.setItem('preferred_language', lang);
    setSaved(true);
    addToast('Personalization preferences saved.', 'success');
    setTimeout(() => setSaved(false), 2500);
  };

  return (
    <>
      <SectionCard title="Custom Instructions">
        <div className="py-3 space-y-3">
          <p className="text-xs text-foreground-2 leading-relaxed">
            Tell the AI how you'd like it to respond. These instructions are prepended to every conversation.
          </p>
          <textarea
            value={instructions}
            onChange={(e) => setInstructions(e.target.value)}
            rows={5}
            placeholder="e.g. Always respond concisely. Prefer code examples. Use metric units."
            className="w-full bg-surface-2 border border-border rounded-xl px-4 py-3 text-xs text-foreground placeholder:text-foreground-3 focus:outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500/30 resize-none custom-scrollbar"
          />
          <p className="text-[10px] text-foreground-3">{instructions.length} / 1500 characters</p>
        </div>
      </SectionCard>
      <SectionCard title="Response Preferences">
        <SettingRow label="Response Style" desc="How detailed or concise AI responses should be.">
          <select
            value={style}
            onChange={(e) => setStyle(e.target.value)}
            className="bg-surface-2 border border-border rounded-lg px-3 py-1.5 text-xs text-foreground focus:outline-none focus:border-blue-500"
          >
            <option value="concise">Concise — Short, direct answers</option>
            <option value="balanced">Balanced — Standard depth</option>
            <option value="detailed">Detailed — Thorough explanations</option>
          </select>
        </SettingRow>
        <SettingRow label="Preferred Coding Language" desc="Suggested language for code examples.">
          <select
            value={lang}
            onChange={(e) => setLang(e.target.value)}
            className="bg-surface-2 border border-border rounded-lg px-3 py-1.5 text-xs text-foreground focus:outline-none focus:border-blue-500"
          >
            {['python','javascript','typescript','go','rust','java','cpp','bash'].map(l => (
              <option key={l} value={l}>{l.charAt(0).toUpperCase() + l.slice(1)}</option>
            ))}
          </select>
        </SettingRow>
      </SectionCard>
      <div className="flex justify-end">
        <button
          onClick={handleSave}
          className={`flex items-center gap-1.5 px-5 py-2.5 rounded-xl text-xs font-bold transition-all shadow-sm active:scale-[0.98]
            ${saved ? 'bg-emerald-600 border-emerald-700 text-white' : 'bg-blue-600 hover:bg-blue-500 border-blue-700 text-white'} border`}
        >
          {saved ? <><Check className="w-3.5 h-3.5" /> Saved!</> : <><Save className="w-3.5 h-3.5" /> Save Preferences</>}
        </button>
      </div>
    </>
  );
}

// -----------------------------------------------------------------
// ── NotificationsTab ──────────────────────────────────────────────
// -----------------------------------------------------------------
function NotificationsTab({ addToast }: { addToast: (m: string, t?: ToastType) => void }) {
  const [inApp, setInApp] = useState(() => localStorage.getItem('notifications_inapp') !== 'false');
  const [tasks, setTasks] = useState(() => localStorage.getItem('notifications_tasks') !== 'false');
  const [browserPerm, setBrowserPerm] = useState<NotificationPermission>('default');

  useEffect(() => {
    if ('Notification' in window) setBrowserPerm(Notification.permission);
  }, []);

  const requestBrowserPerm = async () => {
    if (!('Notification' in window)) {
      addToast('Browser notifications are not supported in this browser.', 'error');
      return;
    }
    const result = await Notification.requestPermission();
    setBrowserPerm(result);
    if (result === 'granted') addToast('Browser notifications enabled!', 'success');
    else if (result === 'denied') addToast('Permission denied. Enable notifications in browser settings.', 'error');
  };

  const permColor = { granted: 'text-emerald-400', denied: 'text-rose-400', default: 'text-amber-400' }[browserPerm];
  const permLabel = { granted: '✓ Allowed', denied: '✗ Blocked', default: '? Not set' }[browserPerm];

  return (
    <>
      <SectionCard title="In-App Notifications">
        <SettingRow label="In-App Alerts" desc="Show toast notifications inside the workspace.">
          <Toggle checked={inApp} onChange={(v) => { setInApp(v); localStorage.setItem('notifications_inapp', String(v)); }} label="In-app alerts" />
        </SettingRow>
        <SettingRow label="Task Completion Alerts" desc="Notify when Mission Mode tasks complete.">
          <Toggle checked={tasks} onChange={(v) => { setTasks(v); localStorage.setItem('notifications_tasks', String(v)); }} label="Task alerts" />
        </SettingRow>
      </SectionCard>
      <SectionCard title="Browser Notifications">
        <SettingRow label="Permission Status" desc="Current browser notification permission.">
          <span className={`text-xs font-bold ${permColor}`}>{permLabel}</span>
        </SettingRow>
        <SettingRow label="Request Permission" desc="Enable browser push notifications for background tasks.">
          <button
            onClick={requestBrowserPerm}
            disabled={browserPerm === 'denied'}
            className="flex items-center gap-1.5 px-3 py-2 rounded-xl border border-border bg-background hover:bg-surface-2 text-foreground text-xs font-bold transition-all shadow-sm active:scale-[0.98] disabled:opacity-40 disabled:cursor-not-allowed"
          >
            <Bell className="w-3.5 h-3.5" />
            {browserPerm === 'granted' ? 'Already Allowed' : browserPerm === 'denied' ? 'Blocked by Browser' : 'Enable Notifications'}
          </button>
        </SettingRow>
      </SectionCard>
    </>
  );
}

// -----------------------------------------------------------------
// ── VoiceTab ──────────────────────────────────────────────────────
// -----------------------------------------------------------------
function VoiceTab({ enableDictation, setEnableDictation, addToast }: {
  enableDictation: boolean;
  setEnableDictation: (v: boolean) => void;
  addToast: (m: string, t?: ToastType) => void;
}) {
  const [listening, setListening] = useState(false);
  const [transcript, setTranscript] = useState('');
  const recognitionRef = useRef<any>(null);

  const SpeechRecognition = typeof window !== 'undefined'
    ? ((window as any).SpeechRecognition || (window as any).webkitSpeechRecognition)
    : null;
  const ttsAvailable = typeof window !== 'undefined' && 'speechSynthesis' in window;
  const srAvailable = !!SpeechRecognition;

  const toggleListening = () => {
    if (!SpeechRecognition) { addToast('Speech Recognition not available in this browser.', 'error'); return; }
    if (listening) {
      recognitionRef.current?.stop();
      setListening(false);
    } else {
      const rec = new SpeechRecognition();
      rec.continuous = false;
      rec.interimResults = true;
      rec.onresult = (e: any) => {
        const t = Array.from(e.results).map((r: any) => r[0].transcript).join('');
        setTranscript(t);
      };
      rec.onend = () => setListening(false);
      rec.onerror = () => { setListening(false); addToast('Microphone error. Check permissions.', 'error'); };
      rec.start();
      recognitionRef.current = rec;
      setListening(true);
      setTranscript('');
    }
  };

  return (
    <>
      <SectionCard title="Speech Recognition">
        <SettingRow label="Status" desc="Browser speech-to-text API availability.">
          <span className={`text-xs font-bold px-2.5 py-1 rounded-full ${srAvailable ? 'bg-emerald-500/10 text-emerald-400 border border-emerald-500/20' : 'bg-surface-3 text-foreground-3 border border-border'}`}>
            {srAvailable ? '✓ Available' : '✗ Not supported'}
          </span>
        </SettingRow>
        <SettingRow label="Enable Dictation" desc="Use voice input in the message composer.">
          <Toggle checked={enableDictation} onChange={setEnableDictation} label="Enable dictation" />
        </SettingRow>
        {srAvailable && (
          <div className="py-3 space-y-3">
            <button
              onClick={toggleListening}
              className={`flex items-center gap-2 px-4 py-2.5 rounded-xl border text-xs font-bold transition-all shadow-sm active:scale-[0.98]
                ${listening ? 'bg-rose-600 border-rose-700 text-white animate-pulse' : 'bg-surface-2 border-border text-foreground hover:bg-surface-3'}`}
            >
              {listening ? <MicOff className="w-4 h-4" /> : <Mic className="w-4 h-4" />}
              {listening ? 'Stop Listening' : 'Test Microphone'}
            </button>
            {transcript && (
              <div className="p-3 bg-surface-2 border border-border rounded-xl">
                <p className="text-[10px] text-foreground-3 mb-1">Transcript:</p>
                <p className="text-xs text-foreground">{transcript}</p>
              </div>
            )}
          </div>
        )}
      </SectionCard>
      <SectionCard title="Text-to-Speech">
        <SettingRow label="TTS Status" desc="Browser speech synthesis API availability.">
          <span className={`text-xs font-bold px-2.5 py-1 rounded-full ${ttsAvailable ? 'bg-emerald-500/10 text-emerald-400 border border-emerald-500/20' : 'bg-surface-3 text-foreground-3 border border-border'}`}>
            {ttsAvailable ? '✓ Available' : '✗ Not supported'}
          </span>
        </SettingRow>
        {ttsAvailable && (
          <SettingRow label="Test TTS" desc="Preview text-to-speech with a sample phrase.">
            <button
              onClick={() => { const u = new SpeechSynthesisUtterance('Hello, I am your AI workspace assistant.'); window.speechSynthesis.speak(u); }}
              className="flex items-center gap-1.5 px-3 py-2 rounded-xl border border-border bg-background hover:bg-surface-2 text-foreground text-xs font-bold transition-all shadow-sm active:scale-[0.98]"
            >
              <Volume2 className="w-3.5 h-3.5" /> Speak Sample
            </button>
          </SettingRow>
        )}
      </SectionCard>
    </>
  );
}

// -----------------------------------------------------------------
// ── UsageTab ──────────────────────────────────────────────────────
// -----------------------------------------------------------------
function UsageTab() {
  const [stats, setStats] = useState<{total_messages?: number; total_conversations?: number; total_documents?: number} | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    apiRequest('/metrics/usage')
      .then((m) => {
        if (m && !m.error) {
          setStats(m);
        } else {
          return apiRequest('/analytics/overview').then((ov) => {
            const plat = ov?.platform;
            setStats(plat ? {
              total_conversations: plat.total_chats ?? 0,
              total_messages: plat.total_messages ?? 0,
              total_documents: plat.total_documents ?? 0,
            } : (m || { total_messages: 0, total_conversations: 0, total_documents: 0 }));
          });
        }
      })
      .catch(() => setStats(null))
      .finally(() => setLoading(false));
  }, []);

  return (
    <>
      <SectionCard title="Workspace Usage">
        {loading ? (
          <div className="py-8 flex items-center justify-center">
            <Loader2 className="w-5 h-5 animate-spin text-foreground-3" />
          </div>
        ) : stats ? (
          <div className="py-3 grid grid-cols-3 gap-4">
            {[
              { label: 'Conversations', value: stats.total_conversations ?? '—', icon: '💬' },
              { label: 'Messages', value: stats.total_messages ?? '—', icon: '📝' },
              { label: 'Documents', value: stats.total_documents ?? '—', icon: '📄' },
            ].map(({ label, value, icon }) => (
              <div key={label} className="bg-surface-2 border border-border rounded-xl p-4 text-center">
                <p className="text-2xl mb-1">{icon}</p>
                <p className="text-lg font-bold text-foreground">{String(value)}</p>
                <p className="text-[10px] text-foreground-3 mt-0.5">{label}</p>
              </div>
            ))}
          </div>
        ) : (
          <p className="py-4 text-xs text-foreground-3 text-center">Could not load usage statistics.</p>
        )}
      </SectionCard>
      <SectionCard title="Free Tier & Quota Guidelines">
        <div className="py-4 space-y-3 text-xs text-foreground-2 leading-relaxed">
          <p className="flex items-start gap-2"><span className="text-emerald-400 font-bold mt-0.5">✓</span> <strong>100% Free & Open:</strong> All usage is tracked locally on your device. There are zero subscriptions, credit card requirements, or billing charges for this workspace.</p>
          <p className="flex items-start gap-2"><span className="text-blue-400 font-bold mt-0.5">ℹ</span> <strong>Provider Free Tiers:</strong> Configured external AI providers (Groq, Google Gemini, Ollama, OpenRouter) operate on generous free-tier quotas. Configure your free API keys in the <span className="text-blue-400 font-semibold">AI Models</span> tab.</p>
          <p className="flex items-start gap-2"><span className="text-amber-400 font-bold mt-0.5">⚡</span> <strong>Zero-Cost Recommendations:</strong> Groq offers high-speed free inference for Llama 3 and DeepSeek models without a credit card. Local Ollama runs completely offline at zero cost.</p>
        </div>
      </SectionCard>
    </>
  );
}

// -----------------------------------------------------------------
// ── StorageTab ────────────────────────────────────────────────────
// -----------------------------------------------------------------
function StorageTab({ addToast }: { addToast: (m: string, t?: ToastType) => void }) {
  const [health, setHealth] = useState<any>(null);
  const [clearing, setClearing] = useState(false);

  useEffect(() => {
    apiRequest('/health/readiness').then(setHealth).catch(() => setHealth(null));
  }, []);

  const clearMemories = async () => {
    if (!window.confirm('Delete all semantic memories? This cannot be undone.')) return;
    setClearing(true);
    try {
      await apiRequest('/memories', { method: 'DELETE' });
      addToast('All semantic memories cleared.', 'success');
    } catch (e: any) {
      addToast(e.message || 'Failed to clear memories.', 'error');
    } finally {
      setClearing(false);
    }
  };

  return (
    <>
      <SectionCard title="Storage Status">
        <div className="py-3 space-y-2.5">
          {[
            { label: 'Conversations', desc: 'Chat history stored in configured database', status: health?.dependencies?.database === 'ready' ? 'ready' : 'checking' },
            { label: 'Documents (RAG)', desc: 'Embeddings stored in ChromaDB vector database', status: 'local' },
            { label: 'Semantic Memories', desc: 'User memories stored in configured database', status: health?.dependencies?.database === 'ready' ? 'ready' : 'checking' },
            { label: 'Cache', desc: 'Redis (if running) or in-memory fallback', status: health?.dependencies?.redis === 'ready' ? 'ready' : 'optional' },
          ].map(({ label, desc, status }) => (
            <div key={label} className="flex items-center justify-between p-3 rounded-xl bg-surface-2 border border-border">
              <div>
                <p className="text-xs font-semibold text-foreground">{label}</p>
                <p className="text-[10px] text-foreground-3 mt-0.5">{desc}</p>
              </div>
              <span className={`text-[10px] font-bold px-2 py-0.5 rounded-full border ${
                status === 'ready' ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20' :
                status === 'local' ? 'bg-blue-500/10 text-blue-400 border-blue-500/20' :
                status === 'optional' ? 'bg-amber-500/10 text-amber-400 border-amber-500/20' :
                'bg-surface-3 text-foreground-3 border-border'
              }`}>
                {status === 'ready' ? '✓ Ready' : status === 'local' ? '📁 Local' : status === 'optional' ? '○ Optional' : '… Checking'}
              </span>
            </div>
          ))}
        </div>
      </SectionCard>
      <SectionCard title="Data Cleanup">
        <SettingRow label="Clear Semantic Memory" desc="Delete all stored semantic memories. AI will lose persistent context about you.">
          <button
            onClick={clearMemories}
            disabled={clearing}
            className="flex items-center gap-1.5 px-3 py-2 rounded-xl border border-rose-900/30 bg-rose-950/10 hover:bg-rose-950/25 text-rose-400 text-xs font-bold transition-all shadow-sm active:scale-[0.98] disabled:opacity-40"
          >
            {clearing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}
            {clearing ? 'Clearing...' : 'Clear Memories'}
          </button>
        </SettingRow>
      </SectionCard>
    </>
  );
}

// -----------------------------------------------------------------
// ── GitTab ────────────────────────────────────────────────────────
// -----------------------------------------------------------------
function GitTab({ addToast }: { addToast: (m: string, t?: ToastType) => void }) {
  const [gitStatus, setGitStatus] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [suggestion, setSuggestion] = useState<string>('');
  const [suggesting, setSuggesting] = useState(false);
  const [copied, setCopied] = useState(false);
  const [autoCommit, setAutoCommit] = useState(() => localStorage.getItem('git_auto_commit') === 'true');
  const [prReview, setPrReview] = useState(() => localStorage.getItem('git_pr_review') === 'true');

  useEffect(() => {
    apiRequest('/git/status')
      .then((data) => setGitStatus(data))
      .catch((err) => console.warn('Could not load git status:', err))
      .finally(() => setLoading(false));
  }, []);

  const handleGenerateCommit = async () => {
    setSuggesting(true);
    try {
      const res = await apiRequest('/git/commit-suggestion', { method: 'POST' });
      if (res?.suggested_message) {
        setSuggestion(res.suggested_message);
        addToast('Commit message suggested from workspace changes!', 'success');
      }
    } catch (err: any) {
      addToast(err?.message || 'Failed to generate commit suggestion.', 'error');
    } finally {
      setSuggesting(false);
    }
  };

  const handleCopySuggestion = () => {
    if (!suggestion) return;
    navigator.clipboard.writeText(suggestion).then(() => {
      setCopied(true);
      addToast('Copied commit message to clipboard!', 'success');
      setTimeout(() => setCopied(false), 2000);
    });
  };

  return (
    <>
      <SectionCard title="Repository Status">
        {loading ? (
          <div className="py-8 flex items-center justify-center">
            <Loader2 className="w-5 h-5 animate-spin text-foreground-3" />
          </div>
        ) : gitStatus?.is_repo ? (
          <div className="py-3 space-y-3">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <div className="bg-surface-2 border border-border rounded-xl p-3">
                <span className="text-[10px] text-foreground-3 block">Branch</span>
                <span className="text-xs font-mono font-bold text-foreground flex items-center gap-1 mt-0.5">
                  <GitBranch className="w-3.5 h-3.5 text-blue-400" />
                  {gitStatus.branch}
                </span>
              </div>
              <div className="bg-surface-2 border border-border rounded-xl p-3">
                <span className="text-[10px] text-foreground-3 block">Latest Commit</span>
                <span className="text-xs font-mono text-foreground-2 mt-0.5 truncate block" title={gitStatus.latest_commit}>
                  {gitStatus.latest_commit?.split(' ')[0] || '—'}
                </span>
              </div>
              <div className="bg-surface-2 border border-border rounded-xl p-3">
                <span className="text-[10px] text-foreground-3 block">Modified Files</span>
                <span className="text-xs font-bold text-foreground mt-0.5 block">
                  {gitStatus.modified_files} files
                </span>
              </div>
              <div className="bg-surface-2 border border-border rounded-xl p-3">
                <span className="text-[10px] text-foreground-3 block">Working Tree</span>
                <span className={`text-[11px] font-bold mt-0.5 block ${gitStatus.is_clean ? 'text-emerald-400' : 'text-amber-400'}`}>
                  {gitStatus.is_clean ? '✓ Clean' : '● Changes Pending'}
                </span>
              </div>
            </div>

            {gitStatus.remote_url && (
              <div className="p-3 bg-surface-2 border border-border rounded-xl flex items-center justify-between">
                <div>
                  <span className="text-[10px] text-foreground-3 block">Remote Origin</span>
                  <span className="text-xs font-mono text-foreground-2 mt-0.5 truncate block max-w-md">
                    {gitStatus.remote_url}
                  </span>
                </div>
                <span className="text-[10px] text-emerald-400 bg-emerald-500/10 border border-emerald-500/20 px-2 py-0.5 rounded-full font-bold">
                  Connected
                </span>
              </div>
            )}
          </div>
        ) : (
          <div className="py-4 text-center">
            <p className="text-xs text-foreground-3">
              {gitStatus?.git_installed ? 'Current directory is not a Git repository.' : 'Git is not installed or not in PATH.'}
            </p>
          </div>
        )}
      </SectionCard>

      <SectionCard title="Commit Assistant">
        <div className="py-3 space-y-3">
          <p className="text-xs text-foreground-2 leading-relaxed">
            Generate conventional commit messages automatically based on your current staged changes and workspace modifications.
          </p>
          <div className="flex gap-2">
            <button
              onClick={handleGenerateCommit}
              disabled={suggesting}
              className="flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-bold bg-blue-600 hover:bg-blue-500 text-white transition-all shadow-sm active:scale-[0.98] disabled:opacity-50"
            >
              {suggesting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
              <span>{suggesting ? 'Analyzing Diffs...' : 'Suggest Commit Message'}</span>
            </button>
          </div>

          {suggestion && (
            <div className="p-3.5 bg-surface-2 border border-border rounded-xl flex items-center justify-between gap-3 animate-fade-in">
              <span className="text-xs font-mono text-foreground font-semibold flex-1">
                {suggestion}
              </span>
              <button
                onClick={handleCopySuggestion}
                className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-border bg-surface-3 hover:bg-surface text-foreground text-xs font-semibold transition-all active:scale-95"
              >
                {copied ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5 text-foreground-3" />}
                <span>{copied ? 'Copied' : 'Copy'}</span>
              </button>
            </div>
          )}
        </div>

        <SettingRow label="Auto-suggest Commit Messages" desc="AI automatically suggests commit messages when committing via workspace terminal.">
          <Toggle checked={autoCommit} onChange={(v) => { setAutoCommit(v); localStorage.setItem('git_auto_commit', String(v)); }} label="Auto commit suggestion" />
        </SettingRow>
        <SettingRow label="PR Code Review Assistant" desc="Summarize pull request changes and generate review notes before pushing.">
          <Toggle checked={prReview} onChange={(v) => { setPrReview(v); localStorage.setItem('git_pr_review', String(v)); }} label="PR review assistant" />
        </SettingRow>
      </SectionCard>
    </>
  );
}

// -----------------------------------------------------------------
// ── Main Settings Page ────────────────────────────────────────────
// -----------------------------------------------------------------

export default function SettingsPage() {
  // -- Routing -----------------------------------------------
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = (searchParams.get('tab') as SettingsTab) || 'general';

  const contentRef = useRef<HTMLDivElement>(null);

  const setTab = useCallback((newTab: SettingsTab) => {
    setSearchParams({ tab: newTab }, { replace: true });
  }, [setSearchParams]);

  // Scroll to top of content panel whenever tab changes
  useEffect(() => {
    contentRef.current?.scrollTo({ top: 0, behavior: 'instant' });
  }, [tab]);

  // ——— Global Stores ——————————————————————————————————————————————
  const {
    theme, setTheme,
    contrastMode, setContrastMode,
    accentColor, setAccentColor,
    fontSize, setFontSize,
    language, setLanguage,
    higherIntelligence, setHigherIntelligence,
    enableDictation, setEnableDictation,
    developerMode, toggleDeveloperMode,
    compactMode, setCompactMode,
  } = useUIStore();
  const { user } = useAuthStore();
  const {
    activeModel, setActiveModel,
    setChats, setActiveChatId, setMessages, chats,
    providers, setProviders,
    keysLoading, setKeysLoading,
  } = useChatStore();

  // ——— Generation settings (persist in localStorage) ———————————————
  const [temperature, setTemperatureState] = useState<number>(
    () => parseFloat(localStorage.getItem('llm_temperature') || '0.7'),
  );
  const [maxTokens, setMaxTokensState]     = useState<number>(
    () => parseInt(localStorage.getItem('llm_max_tokens') || '2048', 10),
  );
  const [streaming, setStreamingState]     = useState<boolean>(
    () => localStorage.getItem('llm_streaming') !== 'false',
  );

  // ——— Feature flags (persist immediately on change) ———————————————
  const [memoryEnabled, setMemoryState] = useState<boolean>(
    () => localStorage.getItem('feature_memory') !== 'false',
  );
  const [ragEnabled, setRagState]       = useState<boolean>(
    () => localStorage.getItem('feature_rag') !== 'false',
  );
  const [toolsEnabled, setToolsState]   = useState<boolean>(
    () => localStorage.getItem('feature_tools') !== 'false',
  );
  const [webEnabled, setWebState]       = useState<boolean>(
    () => localStorage.getItem('feature_web') !== 'false',
  );

  // Persist feature flags immediately
  const setMemoryEnabled = useCallback((v: boolean) => {
    localStorage.setItem('feature_memory', String(v));
    setMemoryState(v);
  }, []);
  const setRagEnabled = useCallback((v: boolean) => {
    localStorage.setItem('feature_rag', String(v));
    setRagState(v);
  }, []);
  const setToolsEnabled = useCallback((v: boolean) => {
    localStorage.setItem('feature_tools', String(v));
    setToolsState(v);
  }, []);
  const setWebEnabled = useCallback((v: boolean) => {
    localStorage.setItem('feature_web', String(v));
    setWebState(v);
  }, []);



  // ── UI state ──────────────────────────────────────────────
  const [saved, setSaved]               = useState(false);
  const [deleteConfirm, setDeleteConfirm] = useState(false);
  const { toasts, removeToast, addToast } = useToast();
  const [editModes, setEditModes]       = useState<Record<string, boolean>>({});
  const [refreshing, setRefreshing]     = useState(false);
  const providerCardRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const deleteConfirmTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // ── Data Controls state ───────────────────────────────────────
  const [improveModel, setImproveModel] = useState<boolean>(
    () => localStorage.getItem('omni_improve_model') !== 'false',
  );
  const [locationEnabled, setLocationEnabled] = useState<boolean>(
    () => localStorage.getItem('omni_location_enabled') !== 'false',
  );
  const [userLocation, setUserLocation] = useState<string | null>(
    () => localStorage.getItem('omni_user_location')
  );
  const [locationLoading, setLocationLoading] = useState<boolean>(false);
  const [showSharedLinksModal, setShowSharedLinksModal] = useState(false);
  const [showArchivedChatsModal, setShowArchivedChatsModal] = useState(false);
  const [archiveRefresh, setArchiveRefresh] = useState(0); // forces re-read of localStorage
  const [sharedLinksRefresh, setSharedLinksRefresh] = useState(0);

  const toggleImproveModel = useCallback((v: boolean) => {
    localStorage.setItem('omni_improve_model', String(v));
    setImproveModel(v);
    addToast(
      v
        ? 'Model telemetry enabled. Anonymous logs optimize response quality.'
        : 'Model telemetry disabled.',
      'info'
    );
  }, [addToast]);

  const toggleLocationEnabled = useCallback(async (active: boolean) => {
    localStorage.setItem('omni_location_enabled', String(active));
    setLocationEnabled(active);

    if (active) {
      setLocationLoading(true);
      try {
        const loc = await detectUserLocation();
        localStorage.setItem('omni_user_location', loc);
        setUserLocation(loc);
        addToast(`Location context active: ${loc}`, 'success');
      } catch {
        const fallback = 'Mithapur, Bihar, India';
        localStorage.setItem('omni_user_location', fallback);
        setUserLocation(fallback);
        addToast(`Location set to: ${fallback}`, 'info');
      } finally {
        setLocationLoading(false);
      }
    } else {
      localStorage.removeItem('omni_user_location');
      setUserLocation(null);
      addToast('Location context disabled.', 'info');
    }
  }, [addToast]);

  useEffect(() => {
    if (locationEnabled && !userLocation && !locationLoading) {
      setLocationLoading(true);
      detectUserLocation().then((loc) => {
        localStorage.setItem('omni_user_location', loc);
        setUserLocation(loc);
        setLocationLoading(false);
      });
    }
  }, [locationEnabled, userLocation, locationLoading]);

  const archivedChatIds: string[] = useMemo(() => {
    try {
      return JSON.parse(localStorage.getItem('omni_archived_chats') || '[]');
    } catch {
      return [];
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chats, archiveRefresh]);

  const archivedChatsList = useMemo(() => {
    return chats.filter((c) => archivedChatIds.includes(c.id));
  }, [chats, archivedChatIds]);

  const sharedChatsList = useMemo(() => {
    return chats.filter(c => c.title?.includes('[Shared]') || localStorage.getItem(`shared_link_${c.id}`));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chats, sharedLinksRefresh]);

  const handleUnarchiveChat = useCallback((chatId: string) => {
    const updated = archivedChatIds.filter((id) => id !== chatId);
    localStorage.setItem('omni_archived_chats', JSON.stringify(updated));
    setArchiveRefresh((n) => n + 1);
    addToast('Chat unarchived.', 'success');
  }, [archivedChatIds, addToast]);

  const handleDeleteArchivedChat = useCallback((chatId: string) => {
    useChatStore.getState().removeChat(chatId);
    const updated = archivedChatIds.filter((id) => id !== chatId);
    localStorage.setItem('omni_archived_chats', JSON.stringify(updated));
    setArchiveRefresh((n) => n + 1);
    addToast('Chat deleted.', 'success');
    apiRequest(`/chats/${chatId}`, { method: 'DELETE' }).catch((err) => {
      console.warn('Failed to delete archived chat from backend:', err);
    });
  }, [archivedChatIds, addToast]);

  const handleArchiveAllChats = useCallback(() => {
    const allIds = chats.map((c) => c.id);
    localStorage.setItem('omni_archived_chats', JSON.stringify(allIds));
    setArchiveRefresh((n) => n + 1);
    addToast('All active chats have been archived.', 'success');
  }, [chats, addToast]);


  // -- Documents state ---------------------------------------
  const [documents, setDocuments]         = useState<DocumentFile[]>([]);
  const [uploading, setUploading]         = useState(false);
  const [uploadError, setUploadError]     = useState<string | null>(null);
  const [ingestFilename, setIngestFilename] = useState<string>('');
  const [ingestStep, setIngestStep]       = useState<number>(-1);
  const [ingestDone, setIngestDone]       = useState(false);
  const [ingestProgress, setIngestProgress] = useState(0);
  // Tracks active polling intervals per document ID to prevent duplicates
  const pollIntervalsRef = useRef<Map<string, ReturnType<typeof setInterval>>>(new Map());

  // -- Memories state ----------------------------------------
  const [memories, setMemories]           = useState<SemanticMemory[]>([]);
  const [memContent, setMemContent]       = useState('');
  const [memCategory, setMemCategory]     = useState<'fact' | 'preference' | 'goal' | 'topic'>('fact');
  const [memImportance, setMemImportance] = useState(5);
  const [memError, setMemError]           = useState<string | null>(null);

  // Remote MCP Servers state
  const [mcpServers, setMcpServers]               = useState<RemoteMcpServerItem[]>([]);
  const [isLoadingMcp, setIsLoadingMcp]           = useState(false);
  const [mcpError, setMcpError]                   = useState<string | null>(null);
  const [mcpName, setMcpName]                     = useState('');
  const [mcpUrl, setMcpUrl]                       = useState('');
  const [mcpAuth, setMcpAuth]                     = useState('');
  const [mcpTransport, setMcpTransport]           = useState('http_jsonrpc');
  const [mcpTestResult, setMcpTestResult]         = useState<any | null>(null);
  const [isTestingMcp, setIsTestingMcp]           = useState(false);
  const [isSavingMcp, setIsSavingMcp]             = useState(false);
  const [copiedServerId, setCopiedServerId]       = useState<string | null>(null);
  const isMountedRef = useRef(true);
  useEffect(() => {
    isMountedRef.current = true;
    return () => { isMountedRef.current = false; };
  }, []);

  // Data fetching
  const fetchDocuments = useCallback(async (): Promise<DocumentFile[]> => {
    try {
      const data: DocumentFile[] = await apiRequest('/documents');
      setDocuments(data);
      return data;
    } catch (err) {
      console.error('Failed to load documents:', err);
      return [];
    }
  }, []);

  const fetchMemories = useCallback(async () => {
    try {
      const data = await apiRequest('/memories');
      setMemories(data);
    } catch (err) {
      console.error('Failed to load memories:', err);
    }
  }, []);

  const fetchMcpServers = useCallback(async () => {
    setIsLoadingMcp(true);
    setMcpError(null);
    try {
      const data = await apiRequestWithWakeup<RemoteMcpServerItem[]>('/mcp/servers', { timeoutMs: 20_000 });
      if (isMountedRef.current) {
        setMcpServers(Array.isArray(data) ? data : []);
      }
    } catch (err: any) {
      console.error('Failed to load MCP servers:', err);
      if (isMountedRef.current) {
        setMcpError(err?.message || 'Unable to load remote MCP servers.');
      }
    } finally {
      if (isMountedRef.current) {
        setIsLoadingMcp(false);
      }
    }
  }, []);

  // Stable ref so effects defined before pollUntilReady can call it without TS forward-ref errors
  const pollUntilReadyRef = useRef<(docId: string) => Promise<void>>(async () => {});

  useEffect(() => {
    if (tab === 'documents') {
      fetchDocuments().then((docs: DocumentFile[] | void) => {
        // Resume server-backed progress for unfinished documents whenever the
        // documents tab is reopened. The backend decides when a job is stale.
        const processList = (list: DocumentFile[]) => {
          list.forEach((d) => {
            if (d.status === 'processing') pollUntilReadyRef.current(d.id);
          });
        };

        if (Array.isArray(docs)) {
          processList(docs);
        } else {
          setDocuments((current) => {
            processList(current);
            return current;
          });
        }
      });
    }
    else if (tab === 'memories') fetchMemories();
    else if (tab === 'mcpservers') fetchMcpServers();
  }, [tab, fetchDocuments, fetchMemories, fetchMcpServers]);

  // Cleanup active document progress poll intervals when the component unmounts
  useEffect(() => {
    const pollIntervals = pollIntervalsRef.current;
    return () => {
      pollIntervals.forEach((id) => clearInterval(id));
      pollIntervals.clear();
    };
  }, []);

  const handleCopyMcpUrl = useCallback((id: string, url: string) => {
    navigator.clipboard.writeText(url).then(() => {
      setCopiedServerId(id);
      addToast('Server URL copied to clipboard!', 'success');
      setTimeout(() => setCopiedServerId(null), 2000);
    }).catch(() => {
      addToast('Failed to copy URL. Please copy it manually.', 'error');
    });
  }, [addToast]);

  const handleTestMcpConnection = async () => {
    if (!mcpUrl.trim()) {
      addToast('Please enter a remote MCP Server Endpoint URL to test.', 'error');
      document.getElementById('mcp-url-input')?.focus();
      return;
    }
    setIsTestingMcp(true);
    setMcpTestResult(null);
    try {
      const result = await apiRequest('/mcp/servers/test', {
        method: 'POST',
        json: {
          url: mcpUrl.trim(),
          auth_header: mcpAuth.trim() || undefined,
          transport_type: mcpTransport,
        }
      });
      setMcpTestResult(result);
      if (result.status === 'success') {
        addToast(`Connected successfully! Discovered ${result.tool_count} tools (${result.latency_ms}ms)`, 'success');
      } else {
        addToast(`Connection test failed: ${result.message}`, 'error');
      }
    } catch (err: any) {
      addToast(err.message || 'Failed to test remote MCP server.', 'error');
    } finally {
      setIsTestingMcp(false);
    }
  };

  const handleAddMcpServer = async () => {
    if (!mcpName.trim()) {
      addToast('Please enter a Server Name.', 'error');
      document.getElementById('mcp-name-input')?.focus();
      return;
    }
    if (!mcpUrl.trim()) {
      addToast('Please enter a Server Endpoint URL.', 'error');
      document.getElementById('mcp-url-input')?.focus();
      return;
    }
    setIsSavingMcp(true);
    try {
      const res = await apiRequest('/mcp/servers', {
        method: 'POST',
        json: {
          name: mcpName.trim(),
          url: mcpUrl.trim(),
          auth_header: mcpAuth.trim() || undefined,
          transport_type: mcpTransport,
        }
      });
      if (res?.warning) {
        addToast(res.warning, 'info');
      } else {
        const count = res?.discovered_tools_count ?? 0;
        addToast(
          count > 0
            ? `Remote MCP Server saved & registered! (${count} tools discovered & active)`
            : 'Remote MCP Server registered and saved to database & cache.',
          'success'
        );
      }
      setMcpName('');
      setMcpUrl('');
      setMcpAuth('');
      setMcpTestResult(null);
      fetchMcpServers();
    } catch (err: any) {
      addToast(err.message || 'Failed to register remote MCP server.', 'error');
    } finally {
      setIsSavingMcp(false);
    }
  };

  const handleToggleMcpServer = async (id: string, currentEnabled: boolean) => {
    try {
      await apiRequest(`/mcp/servers/${id}`, {
        method: 'PATCH',
        json: { is_enabled: !currentEnabled }
      });
      addToast(`Server ${!currentEnabled ? 'enabled' : 'disabled'} successfully.`, 'success');
      fetchMcpServers();
    } catch (err: any) {
      addToast(err.message || 'Failed to update MCP server status.', 'error');
    }
  };

  const handleDeleteMcpServer = async (id: string) => {
    try {
      await apiRequest(`/mcp/servers/${id}`, { method: 'DELETE' });
      addToast('Remote MCP Server deleted.', 'success');
      fetchMcpServers();
    } catch (err: any) {
      addToast(err.message || 'Failed to delete MCP server.', 'error');
    }
  };



  // Apply font size on mount
  useEffect(() => {
    const root = document.documentElement;
    root.classList.remove('font-sm', 'font-lg');
    if (fontSize === 'sm') root.classList.add('font-sm');
    if (fontSize === 'lg') root.classList.add('font-lg');
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Hydrate user preferences from backend & Redis on mount
  useEffect(() => {
    apiRequest('/preferences')
      .then((prefs) => {
        if (prefs) {
          if (typeof prefs.temperature === 'number') {
            setTemperatureState(prefs.temperature);
            localStorage.setItem('llm_temperature', String(prefs.temperature));
          }
          if (typeof prefs.max_tokens === 'number') {
            setMaxTokensState(prefs.max_tokens);
            localStorage.setItem('llm_max_tokens', String(prefs.max_tokens));
          }
          if (typeof prefs.streaming === 'boolean') {
            setStreamingState(prefs.streaming);
            localStorage.setItem('llm_streaming', String(prefs.streaming));
          }
        }
      })
      .catch((err) => {
        console.warn('Could not hydrate preferences from backend:', err);
      });
  }, []);

  // ── Providers / Models ──────────────────────────────────────────────
  const fetchProviders = useCallback(async () => {
    setKeysLoading(true);
    try {
      const data = await ProviderKeyManager.sync();
      setProviders(data);
      const initialEditModes: Record<string, boolean> = {};
      data.forEach((p: Provider) => {
        if (p.saved) initialEditModes[p.id] = true;
      });
      setEditModes((prev) => ({ ...prev, ...initialEditModes }));
    } catch (err) {
      console.error('Failed to fetch providers:', err);
    } finally {
      setKeysLoading(false);
    }
  }, [setKeysLoading, setProviders]);

  useEffect(() => {
    fetchProviders();
  }, [fetchProviders]);

  const verifiedProviderIds = new Set(
    providers.filter((p) => p.status === 'VERIFIED' || p.serverConfigured).map((p) => p.id),
  );

  const availableModelsList = useMemo(() => {
    const knownIds = new Set(ALL_MODELS.map((m) => m.id));
    const providerLabels: Record<string, string> = {
      google: 'Google Gemini', openai: 'OpenAI', groq: 'Groq', openrouter: 'OpenRouter',
    };
    const serverSpecific = providers.flatMap((p) => {
      if (!p.serverConfigured) return [];
      return (p.serverModels || [])
        .filter((modelId) => modelId && !knownIds.has(modelId))
        .map((modelId) => ({
          id: modelId,
          label: modelId,
          provider: providerLabels[p.id] || p.id,
          apiProvider: p.id,
          badge: 'Workspace',
        }));
    });
    return [...ALL_MODELS, ...serverSpecific];
  }, [providers]);

  const readyModels = availableModelsList.filter((m) => verifiedProviderIds.has(m.apiProvider));


  useEffect(() => {
    if (!keysLoading && readyModels.length > 0) {
      if (!readyModels.some((m) => m.id === activeModel)) {
        setActiveModel(readyModels[0].id);
      }
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keysLoading, readyModels.length]);

  // ── Handlers ────────────────────────────────────────────────────────
  const handleSaveGeneration = useCallback(async () => {
    localStorage.setItem('llm_temperature', String(temperature));
    localStorage.setItem('llm_max_tokens', String(maxTokens));
    localStorage.setItem('llm_streaming', String(streaming));
    setSaved(true);
    try {
      await apiRequest('/preferences', {
        method: 'PUT',
        json: {
          temperature,
          max_tokens: maxTokens,
          streaming,
        },
      });
      addToast('Generation parameters saved to database & cache.', 'success');
    } catch (err: any) {
      console.warn('Could not sync preferences to backend:', err);
      addToast('Preferences saved locally (offline mode).', 'info');
    } finally {
      setTimeout(() => setSaved(false), 2500);
    }
  }, [temperature, maxTokens, streaming, addToast]);

  const handleDeleteConversations = useCallback(() => {
    if (!deleteConfirm) {
      setDeleteConfirm(true);
      if (deleteConfirmTimerRef.current) clearTimeout(deleteConfirmTimerRef.current);
      deleteConfirmTimerRef.current = setTimeout(() => {
        setDeleteConfirm(false);
      }, 4000);
      return;
    }
    if (deleteConfirmTimerRef.current) clearTimeout(deleteConfirmTimerRef.current);
    // Immediate 0ms optimistic update
    setChats([]);
    setActiveChatId(null);
    setMessages([]);
    setDeleteConfirm(false);
    addToast('All conversations deleted.', 'success');
    // Background network request
    apiRequest('/chats/all', { method: 'DELETE' }).catch((err) => {
      console.error('Failed to delete all conversations:', err);
      addToast('Failed to delete conversations from server.', 'error');
    });
  }, [deleteConfirm, setChats, setActiveChatId, setMessages, addToast]);

  const handleExportData = useCallback(() => {
    const dataStr = 'data:text/json;charset=utf-8,' + encodeURIComponent(JSON.stringify(chats, null, 2));
    const a = document.createElement('a');
    a.setAttribute('href', dataStr);
    a.setAttribute('download', `omni-export-${Date.now()}.json`);
    document.body.appendChild(a);
    a.click();
    a.remove();
  }, [chats]);

  const handleLogout = useCallback(() => {
    void performLogout(navigate);
  }, [navigate]);

  const handleManualRefresh = useCallback(async () => {
    setRefreshing(true);
    try {
      const refreshed = await apiRequest('/providers/refresh', { method: 'POST' });
      setProviders(refreshed);
      addToast('Provider statuses refreshed successfully.', 'success');
    } catch (err: any) {
      console.error('Manual refresh failed:', err);
      addToast(err.message || 'Failed to refresh provider statuses.', 'error');
    } finally {
      setRefreshing(false);
    }
  }, [setProviders, addToast]);

  const handleToggleProvider = useCallback(async (provId: string, active: boolean) => {
    if (active) {
      setEditModes((prev) => ({ ...prev, [provId]: true }));
      setTimeout(() => {
        document.getElementById(`key-input-${provId}`)?.focus();
      }, 50);
    } else {
      setEditModes((prev) => ({ ...prev, [provId]: false }));
      try {
        try {
          await apiRequest(`/api-keys/${provId}`, { method: 'DELETE' });
        } catch (backendErr) {
          console.warn(`[Toggle] Server key delete notice for ${provId}:`, backendErr);
        }
        ProviderKeyManager.removeKey(provId);
        const data = await apiRequest('/providers');
        useChatStore.getState().setProviders(data);
      } catch (err) {
        console.error('Failed to update provider on toggle off:', err);
      }
    }
  }, []);

  const handleFocusProviderKey = useCallback((apiProvider: string) => {
    if (apiProvider === 'none') return;
    setEditModes((prev) => ({ ...prev, [apiProvider]: true }));
    setTimeout(() => {
      providerCardRefs.current[apiProvider]?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      document.getElementById(`key-input-${apiProvider}`)?.focus();
    }, 100);
  }, []);

  // -- Ingestion progress ------------------------------------
  const startIngestionProgress = useCallback((filename: string, startStep = 0) => {
    setIngestFilename(filename);
    setIngestStep(startStep);
    setIngestDone(false);
    setIngestProgress(0);
    setUploadError(null);
  }, []);

  const pollUntilReady = useCallback(async (docId: string) => {
    // Guard: if we're already polling this document, don't create a duplicate interval
    if (pollIntervalsRef.current.has(docId)) return;

    const MAX_POLLS = 660; // 11 minutes; the server marks abandoned work failed at 10 minutes
    let polls = 0;
    let requestInFlight = false;

    const stopPoll = (intervalId: ReturnType<typeof setInterval>) => {
      clearInterval(intervalId);
      pollIntervalsRef.current.delete(docId);
    };

    const interval = setInterval(async () => {
      if (requestInFlight) return;
      requestInFlight = true;
      polls++;
      try {
        const doc: DocumentFile = await apiRequestWithWakeup(`/documents/${encodeURIComponent(docId)}/status`);
        setDocuments((prev) => prev.map((item) => item.id === docId ? { ...item, ...doc } : item));
        setIngestProgress(doc.progress || 0);
        const stepIndex = INGESTION_STEPS.findIndex((step) => step.id === doc.stage);
        if (stepIndex >= 0 && doc.status === 'processing') setIngestStep(stepIndex);
        if (doc && doc.status === 'ready') {
          stopPoll(interval);
          setIngestStep(INGESTION_STEPS.length - 1);
          setIngestDone(true);
          setUploading(false);
          setUploadError(null);
          return;
        } else if (doc && doc.status === 'failed') {
          stopPoll(interval);
          setUploadError(doc.error_message ? `Indexing failed: ${doc.error_message}` : 'Indexing failed on the server. Please try again.');
          setIngestStep(-1);
          setUploading(false);
          return;
        }
      } catch { /* Retry transient status read errors; do not fake a failed job. */ }
      finally { requestInFlight = false; }

      if (polls >= MAX_POLLS) {
        stopPoll(interval);
        setUploadError('Indexing is taking longer than expected. The document remains in its server status; reopen this tab to resume progress.');
        setIngestStep(-1);
        setUploading(false);
      }
    }, 1000);

    // Register the interval so duplicates are blocked and cleanup is possible
    pollIntervalsRef.current.set(docId, interval);
  }, []);
  // Keep the stable ref in sync so the early tab-switch useEffect can invoke this safely
  pollUntilReadyRef.current = pollUntilReady;

  const handleFileUpload = useCallback(async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (!files || files.length === 0) return;
    const file = files[0];
    e.target.value = '';

    // ── Client-side extension guard ───────────────────────────────────────────
    // Catch unsupported files (e.g. .url, .exe) before they hit the backend,
    // so the user sees a clear message instead of a cryptic "Indexing failed".
    const ALLOWED_EXTS = new Set([
      'pdf','docx','doc','xlsx','xls','pptx','ppt',
      'txt','md','csv','json','py','js','ts','html','css',
      'png','jpg','jpeg','webp','bmp','gif','tiff',
    ]);
    const fileExt = file.name.split('.').pop()?.toLowerCase() ?? '';
    if (!ALLOWED_EXTS.has(fileExt)) {
      setUploadError(
        `File type ".${fileExt}" is not supported. Please upload a PDF, Word, Excel, PowerPoint, ` +
        `text, code, or image file.`
      );
      return;
    }

    setUploading(true);
    setUploadError(null);
    setIngestDone(false);
    setIngestStep(-1);

    const formData = new FormData();
    formData.append('file', file);
    try {
      // Show the 'waking up' step (index 0) immediately so users know what's happening.
      // onWaking is called only when a cold-start network failure is detected.
      setIngestFilename(file.name);
      setIngestStep(0);          // step 0 = "Waking up server"
      setIngestDone(false);
      setUploadError(null);

      const doc: DocumentFile = await apiRequestWithWakeup(
        '/documents/upload',
        { method: 'POST', body: formData, timeoutMs: 180_000 },  // 3 min — covers parse+embed on cold Render
        () => {
          // Keep the waking step active during each retry tick — UI already shows it.
          setIngestStep(0);
        },
      );

      // The upload response confirms the file is stored. From this point on,
      // progress reflects the server's persisted ingestion stage.
      const initialStageIndex = INGESTION_STEPS.findIndex((step) => step.id === doc.stage);
      startIngestionProgress(file.name, initialStageIndex >= 0 ? initialStageIndex : 1);
      setIngestProgress(doc.progress || 0);
      setDocuments((prev) => [doc, ...prev.filter((d) => d.id !== doc.id)]);
      pollUntilReady(doc.id);
    } catch (err: unknown) {
      setUploadError((err as Error).message || 'Failed to upload document');
      setIngestStep(-1);
      setUploading(false);
    }
  }, [startIngestionProgress, pollUntilReady]);

  const handleRetryDoc = useCallback(async (id: string) => {
    try {
      addToast('Retrying document indexing in background...', 'info');
      await apiRequest(`/documents/${id}/retry`, { method: 'POST' });
      addToast('Re-indexing scheduled on server.', 'success');
      fetchDocuments();
      pollUntilReady(id);
    } catch (err: any) {
      addToast(err.message || 'Failed to retry indexing.', 'error');
    }
  }, [fetchDocuments, pollUntilReady, addToast]);

  const handleDeleteDoc = useCallback(async (id: string) => {
    try {
      await apiRequest(`/documents/${id}`, { method: 'DELETE' });
      setDocuments((prev) => prev.filter((doc) => doc.id !== id));
      addToast('Document removed from vector store.', 'success');
    } catch (err: any) {
      console.error('Failed to delete document:', err);
      addToast(err?.message || 'Failed to delete document.', 'error');
    }
  }, [addToast]);

  const handleAddMemory = useCallback(async (e: React.FormEvent) => {
    e.preventDefault();
    if (!memContent.trim()) return;
    setMemError(null);
    try {
      const newMemory = await apiRequest('/memories', {
        method: 'POST',
        json: { category: memCategory, content: memContent.trim(), importance_score: memImportance },
      });
      setMemories((prev) => [newMemory, ...prev]);
      setMemContent('');
      setMemImportance(5);
      addToast('Semantic memory recorded successfully!', 'success');
    } catch (err: unknown) {
      const msg = (err as Error).message || 'Failed to record memory';
      setMemError(msg);
      addToast(msg, 'error');
    }
  }, [memContent, memCategory, memImportance, addToast]);

  const handleDeleteMemory = useCallback(async (id: string) => {
    try {
      await apiRequest(`/memories/${id}`, { method: 'DELETE' });
      setMemories((prev) => prev.filter((m) => m.id !== id));
      addToast('Memory removed from registry.', 'success');
    } catch (err) {
      console.error('Failed to delete memory:', err);
      addToast('Failed to delete memory.', 'error');
    }
  }, [addToast]);

  // ---------------------------------------------------------
  // Render
  // ---------------------------------------------------------
  return (
    <div className="h-full w-full flex flex-col overflow-hidden bg-background text-foreground transition-colors duration-250">
      <ToastContainer toasts={toasts} onRemove={removeToast} />
      <div className="w-full max-w-[1400px] mx-auto px-4 md:px-8 py-6 flex-1 flex flex-col min-h-0 space-y-5 animate-fade-in-up">

        {/* Header */}
        <div className="flex justify-between items-center flex-shrink-0">
          <div>
            <h1 className="text-xl font-semibold text-foreground tracking-tight">Settings</h1>
            <p className="text-foreground-2 text-xs mt-1">Configure your workspace and AI preferences</p>
          </div>
          {tab === 'models' && (
            <button
              onClick={handleManualRefresh}
              disabled={refreshing}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-border bg-surface hover:bg-surface-2 text-foreground-2 text-xs font-bold transition-all duration-150 shadow-sm active:scale-[0.98] disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${refreshing ? 'animate-spin text-blue-500' : ''}`} />
              <span>{refreshing ? 'Refreshing...' : 'Refresh Status'}</span>
            </button>
          )}
        </div>

        <div className="flex-1 min-h-0 flex flex-col lg:flex-row gap-0 rounded-2xl border border-border overflow-hidden shadow-2xl bg-surface transition-colors duration-250">

          {/* Sidebar */}
          <aside className="settings-sidebar w-full lg:w-64 flex-shrink-0 flex lg:flex-col gap-0.5 bg-background p-3 border-b lg:border-b-0 lg:border-r border-border overflow-x-auto lg:overflow-x-hidden overflow-y-auto custom-scrollbar transition-colors duration-250">
            {(() => {
              let lastGroup: string | undefined = undefined;
              return TABS.map(({ id, label, icon: Icon, group }) => {
                const isChat   = id === 'chat';
                const isActive = !isChat && tab === id;
                const showGroupHeader = !isChat && group && group !== lastGroup;
                if (showGroupHeader) lastGroup = group;
                return (
                  <div key={id} className="flex-shrink-0 lg:w-full">
                    {showGroupHeader && (
                      <p className="px-3 pt-4 pb-1.5 text-[9px] font-bold uppercase tracking-widest text-foreground-3/60 hidden lg:block select-none">
                        {group}
                      </p>
                    )}
                    <button
                      type="button"
                      onClick={() => isChat ? navigate('/') : setTab(id as SettingsTab)}
                      aria-label={label}
                      title={label}
                      className={`group w-full flex items-center justify-center lg:justify-start gap-2.5 px-3 py-2.5 rounded-lg
                        text-xs font-medium whitespace-nowrap relative overflow-hidden transition-all duration-[180ms]
                        ${isActive
                          ? 'bg-surface-2 text-foreground shadow-sm'
                          : 'text-foreground-2 hover:text-foreground hover:bg-surface-3/50'
                        }`}
                    >
                      {/* Blue left indicator for active tab */}
                      <span
                        className={`absolute left-0 top-1/2 -translate-y-1/2 w-0.5 rounded-r-full bg-blue-500
                          transition-all duration-[180ms] ease-out
                          ${isActive ? 'h-5 opacity-100' : 'h-0 opacity-0'}`}
                      />
                      <Icon className={`w-3.5 h-3.5 flex-shrink-0 transition-colors duration-150
                        ${isActive ? 'text-blue-400' : isChat ? 'text-blue-400' : 'text-foreground-3 group-hover:text-foreground-2'}`}
                      />
                      <span className="hidden lg:block">{label}</span>
                    </button>
                    {isChat && <div className="hidden lg:block my-2 border-t border-border" />}
                  </div>
                );
              });
            })()}
          </aside>


          {/* Content Panel */}
          <div
            ref={contentRef}
            key={tab}
            className="flex-1 bg-surface text-foreground p-6 lg:p-8 space-y-6 overflow-y-auto custom-scrollbar min-w-0 animate-settings-panel-in transition-colors duration-250"
          >

            {/* -- General tab (Matching ChatGPT Settings layout) -- */}
            {tab === 'general' && (
              <>

                <SectionCard title="General Preferences">
                  <SettingRow label="Appearance" desc="Choose how the interface looks. Changes apply instantly across the workspace.">
                    <CustomSelect
                      options={THEME_OPTIONS}
                      value={theme}
                      onChange={(val) => setTheme(val as any)}
                    />
                  </SettingRow>

                  <SettingRow label="Contrast" desc="Adjust contrast levels for optimal readability across screens.">
                    <CustomSelect
                      options={CONTRAST_OPTIONS}
                      value={contrastMode}
                      onChange={(val) => setContrastMode(val as any)}
                    />
                  </SettingRow>

                  <SettingRow label="Accent color" desc="Select your preferred UI accent highlight shade.">
                    <CustomSelect
                      options={ACCENT_OPTIONS}
                      value={accentColor}
                      onChange={(val) => setAccentColor(val as any)}
                    />
                  </SettingRow>

                  <SettingRow label="Font size" desc="Adjust font scale across all text elements in the application.">
                    <CustomSelect
                      options={FONT_SIZE_OPTIONS}
                      value={fontSize}
                      onChange={(val) => setFontSize(val as any)}
                    />
                  </SettingRow>

                  <SettingRow label="Language" desc="Select preferred language for chat responses and UI labels.">
                    <CustomSelect
                      options={LANGUAGE_OPTIONS}
                      value={language}
                      onChange={(val) => setLanguage(val)}
                    />
                  </SettingRow>

                  <SettingRow label="Higher intelligence" desc="openChat can automatically use a higher intelligence setting when you ask a complex question.">
                    <Toggle label="Higher intelligence" checked={higherIntelligence} onChange={setHigherIntelligence} />
                  </SettingRow>

                  <SettingRow label="Enable Dictation" desc="Use speech-to-text dictation in the chat composer.">
                    <Toggle label="Enable Dictation" checked={enableDictation} onChange={setEnableDictation} />
                  </SettingRow>

                  <SettingRow label="Compact layout" desc="Use dense spacing and reduced padding for maximum screen real-estate.">
                    <Toggle label="Compact layout" checked={compactMode} onChange={setCompactMode} />
                  </SettingRow>
                </SectionCard>
              </>
            )}

            {/* ── Data controls tab ── */}
            {tab === 'datacontrols' && (
              <div className="space-y-4">
                <SectionCard title="Privacy">
                  <SettingRow
                    label="Improve the model for everyone"
                    desc={
                      improveModel
                        ? 'Active: Anonymous chat telemetry enabled to optimize model quality & accuracy.'
                        : 'Disabled: No chat telemetry or conversation data will be shared.'
                    }
                  >
                    <Toggle
                      label="Improve the model"
                      checked={improveModel}
                      onChange={toggleImproveModel}
                    />
                  </SettingRow>

                  <SettingRow
                    label="Location"
                    desc={
                      locationLoading
                        ? 'Detecting your device location...'
                        : locationEnabled && userLocation
                        ? `Active context: ${userLocation}`
                        : 'Allow openChat to use your device\'s location context when providing local responses.'
                    }
                  >
                    <div className="flex items-center gap-2.5">
                      {locationLoading && (
                        <div className="flex items-center gap-1 text-[11px] text-blue-400 font-medium">
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          <span>Locating...</span>
                        </div>
                      )}
                      <Toggle
                        label="Location context"
                        checked={locationEnabled}
                        onChange={toggleLocationEnabled}
                      />
                    </div>
                  </SettingRow>
                </SectionCard>

                <SectionCard title="Conversations">
                  <SettingRow
                    label="Shared links"
                    desc="Manage public snapshots and shared links created for your conversations."
                  >
                    <button
                      type="button"
                      onClick={() => setShowSharedLinksModal(true)}
                      className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-full
                        bg-surface-2 hover:bg-surface-3 border border-border
                        text-xs font-semibold text-foreground
                        transition-all duration-150 active:scale-[0.97] shadow-sm"
                    >
                      <Link2 className="w-3 h-3" />
                      Manage
                    </button>
                  </SettingRow>

                  <SettingRow
                    label="Archived chats"
                    desc="View, restore, or delete conversations you have previously archived."
                  >
                    <button
                      type="button"
                      onClick={() => setShowArchivedChatsModal(true)}
                      className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-full
                        bg-surface-2 hover:bg-surface-3 border border-border
                        text-xs font-semibold text-foreground
                        transition-all duration-150 active:scale-[0.97] shadow-sm"
                    >
                      <FolderClosed className="w-3 h-3" />
                      Manage
                    </button>
                  </SettingRow>

                  <SettingRow
                    label="Archive all chats"
                    desc="Move all current active conversations into archived chats."
                  >
                    <button
                      type="button"
                      onClick={handleArchiveAllChats}
                      className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-full
                        bg-surface-2 hover:bg-surface-3 border border-border
                        text-xs font-semibold text-foreground
                        transition-all duration-150 active:scale-[0.97] shadow-sm"
                    >
                      <Archive className="w-3 h-3" />
                      Archive all
                    </button>
                  </SettingRow>
                </SectionCard>
              </div>
            )}

            {/* ── AI Models tab ── */}
            {tab === 'models' && (
              <div className="flex flex-col xl:flex-row gap-6 h-full items-stretch">

                {/* Models selector */}
                <div className="w-full xl:w-[320px] bg-background rounded-2xl border border-border p-4 flex flex-col flex-shrink-0">
                  <h3 className="text-xs font-bold uppercase tracking-wider text-foreground-3 mb-3 flex items-center gap-1.5">
                    <Cpu className="w-3.5 h-3.5 text-foreground-3" />
                    Available Models
                  </h3>
                  <div className="space-y-2">
                    {availableModelsList.length === 0 ? (
                      <div className="text-center py-8 px-4 text-foreground-3 text-xs leading-relaxed border border-dashed border-border rounded-xl bg-background">
                        No models configured. Enter an API key on the right and click "Verify &amp; Save" to retrieve models.
                      </div>
                    ) : (
                      availableModelsList.map((m) => {
                        const isVerified = verifiedProviderIds.has(m.apiProvider);
                        const isActive   = activeModel === m.id && isVerified;
                        return (
                          <button
                            key={m.id}
                            onClick={() => isVerified ? setActiveModel(m.id) : handleFocusProviderKey(m.apiProvider)}
                            className={`w-full flex items-center justify-between p-2.5 rounded-lg text-left transition-all duration-150
                              ${isActive
                                ? 'bg-surface-2 text-foreground shadow ring-1 ring-blue-500/40'
                                : isVerified
                                ? 'text-foreground-2 hover:bg-surface-3/50 hover:text-foreground cursor-pointer'
                                : 'text-foreground-3 hover:bg-surface-3/30 opacity-75 cursor-pointer'
                              }`}
                          >
                            <div className="flex items-center gap-2.5 min-w-0">
                              {isActive
                                ? <Check className="w-3.5 h-3.5 flex-shrink-0 text-blue-400" />
                                : <div className="w-3.5 h-3.5 flex-shrink-0" />
                              }
                              <div className="truncate">
                                <p className="text-xs font-semibold truncate leading-tight">{m.label}</p>
                                <p className="text-[9px] text-foreground-3 truncate">{m.provider}</p>
                              </div>
                            </div>
                            {isActive ? (
                              <span className="bg-blue-950/40 border border-blue-700/50 text-blue-300 px-1.5 py-0.5 rounded text-[8px] font-bold flex items-center gap-0.5 flex-shrink-0">
                                <span className="w-1 h-1 rounded-full bg-blue-400" />Active
                              </span>
                            ) : isVerified ? (
                              <span className="bg-emerald-500/10 border border-emerald-900/60 text-emerald-400 px-1.5 py-0.5 rounded text-[8px] font-bold flex items-center gap-0.5 flex-shrink-0">
                                <span className="w-1 h-1 rounded-full bg-emerald-400" />Ready
                              </span>
                            ) : (
                              <span className="bg-surface-3 border border-border text-foreground-3 px-1.5 py-0.5 rounded text-[8px] font-bold flex items-center gap-0.5 flex-shrink-0">
                                <span className="w-1 h-1 rounded-full bg-foreground-3" />Unavailable
                              </span>
                            )}
                          </button>
                        );
                      })
                    )}
                  </div>
                </div>

                {/* Provider key config */}
                <div className="flex-1 flex flex-col min-w-0">
                  <div className="pr-1">
                    <div className="space-y-6">
                      <div>
                        <h2 className="text-base font-bold text-foreground flex items-center gap-2">
                          <Key className="w-4 h-4 text-blue-400" />
                          User Keys
                        </h2>
                        <p className="text-xs text-foreground-2 mt-1 leading-relaxed">
                          Use your own LLM tokens by connecting 3rd-party API keys on openChat.
                        </p>
                      </div>

                      <div className="h-px bg-border" />

                      {keysLoading && providers.length === 0 ? (
                        <div className="text-xs text-foreground-3 py-6 text-center flex items-center justify-center gap-2">
                          <Loader2 className="w-4 h-4 animate-spin text-blue-500" />
                          Loading API keys configuration...
                        </div>
                      ) : (
                        <div className="space-y-4">
                          {providers.filter((p) => !SEARCH_PROVIDER_IDS.includes(p.id)).map((prov) => {
                            const meta       = PROVIDER_METADATA[prov.id] || { name: prov.id, desc: 'API Provider' };
                            const isVerified = prov.status === 'VERIFIED';
                            const isToggled  = editModes[prov.id] !== undefined ? editModes[prov.id] : (isVerified || prov.saved);
                            return (
                              <div
                                key={prov.id}
                                ref={(el) => { providerCardRefs.current[prov.id] = el; }}
                                className={`p-4 rounded-2xl border transition-all duration-200 bg-background
                                  ${isToggled ? 'border-border shadow-lg shadow-black/10' : 'border-border/60 hover:border-border'}`}
                              >
                                <div className="flex items-center justify-between">
                                  <div className="flex items-center gap-2.5 min-w-0">
                                    <p className="text-sm font-semibold text-foreground">{meta.name}</p>
                                    {prov.serverConfigured && (
                                      <span
                                        title={`Deployment model: ${(prov.serverModels || []).join(', ') || 'configured'}`}
                                        className="bg-violet-500/10 text-violet-300 border border-violet-500/20 px-2 py-0.5 rounded-full text-[10px] font-bold"
                                      >
                                        Server configured
                                      </span>
                                    )}
                                    {isVerified && (
                                      <span className="bg-emerald-500/10 text-emerald-400 border border-emerald-500/20 px-2 py-0.5 rounded-full text-[10px] font-bold">
                                        Verified
                                      </span>
                                    )}
                                    {prov.saved && isVerified && (
                                      <span className="bg-blue-500/10 text-blue-400 border border-blue-500/20 px-2 py-0.5 rounded-full text-[10px] font-bold">
                                        Saved
                                      </span>
                                    )}
                                  </div>
                                  <Toggle
                                    label={`Toggle ${meta.name} API key`}
                                    checked={isToggled}
                                    onChange={(active) => handleToggleProvider(prov.id, active)}
                                  />
                                </div>
                                {isToggled && (
                                  <ApiKeyField
                                    provider={prov.id}
                                    status={prov.status}
                                    lastError={prov.lastError || null}
                                    initialMaskedKey={(prov.saved || ProviderKeyManager.hasKey(prov.id)) ? '••••••••••••••••' : ''}
                                    onSaveSuccess={(updated) => {
                                      const current = useChatStore.getState().providers;
                                      setProviders(current.map((p) => p.id === prov.id ? updated : p));
                                      addToast(`${meta.name} API key verified & saved!`, 'success');
                                    }}
                                    onDeleteSuccess={async () => {
                                      try {
                                        const refreshed = await apiRequest('/providers');
                                        setProviders(refreshed);
                                      } catch {
                                        useChatStore.getState().updateProvider(prov.id, {
                                          status: 'UNCONFIGURED',
                                          saved: false,
                                          verified: false,
                                          enabled: false,
                                        });
                                      }
                                      addToast(`${meta.name} API key removed.`, 'success');
                                    }}
                                  />
                                )}
                              </div>
                            );
                          })}
                        </div>
                      )}

                      {/* ── Web Search Providers ───────────────────────────── */}
                      <div className="pt-2">
                        <div className="flex items-center justify-between mb-1">
                          <h2 className="text-base font-bold text-foreground flex items-center gap-2">
                            <Globe className="w-4 h-4 text-violet-400" />
                            Web Search Providers
                          </h2>
                          <span className="text-[9px] font-semibold text-foreground-3 bg-surface-3 border border-border px-2 py-0.5 rounded-full tracking-wide uppercase">
                            Waterfall: Tavily → SerpAPI → Exa → DDG
                          </span>
                        </div>
                        <p className="text-xs text-foreground-2 mb-3 leading-relaxed">
                          Keys are tried in priority order — first available provider is used. DuckDuckGo is always the free fallback (no key needed).
                        </p>

                        <div className="space-y-3">
                          {providers
                            .filter((p) => SEARCH_PROVIDER_IDS.includes(p.id))
                            .map((prov) => {
                              const sMeta = SEARCH_PROVIDER_METADATA[prov.id];
                              if (!sMeta) return null;
                              const isVerified = prov.status === 'VERIFIED';
                              const isToggled  = editModes[prov.id] !== undefined ? editModes[prov.id] : (isVerified || prov.saved);
                              const priority   = SEARCH_PROVIDER_IDS.indexOf(prov.id) + 1;
                              return (
                                <div
                                  key={prov.id}
                                  ref={(el) => { providerCardRefs.current[prov.id] = el; }}
                                  className={`p-4 rounded-2xl border transition-all duration-200 bg-background
                                    ${isToggled ? 'border-violet-900/40 shadow-lg shadow-black/10' : 'border-border/60 hover:border-border'}`}
                                >
                                  <div className="flex items-center justify-between">
                                    <div className="flex items-center gap-2.5 min-w-0">
                                      <span className="w-5 h-5 rounded-full bg-violet-500/10 border border-violet-500/20 text-violet-400 text-[9px] font-bold flex items-center justify-center flex-shrink-0">
                                        {priority}
                                      </span>
                                      <p className="text-sm font-semibold text-foreground">{sMeta.name}</p>
                                      {isVerified && (
                                        <span className="bg-emerald-500/10 text-emerald-400 border border-emerald-500/20 px-2 py-0.5 rounded-full text-[10px] font-bold">
                                          Active
                                        </span>
                                      )}
                                      {!isVerified && (
                                        <span className="bg-surface-3 text-foreground-3 border border-border px-2 py-0.5 rounded-full text-[10px] font-semibold">
                                          {prov.status === 'INVALID' ? 'Invalid Key' : 'Not Configured'}
                                        </span>
                                      )}
                                    </div>
                                    <div className="flex items-center gap-2">
                                      <a
                                        href={sMeta.docsUrl}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        className="text-[10px] text-violet-400 hover:text-violet-300 transition-colors flex items-center gap-0.5"
                                        title={`Get ${sMeta.name} API key`}
                                      >
                                        <Link2 className="w-3 h-3" />
                                        Get key
                                      </a>
                                      <Toggle
                                        label={`Toggle ${sMeta.name} API key`}
                                        checked={isToggled}
                                        onChange={(active) => handleToggleProvider(prov.id, active)}
                                      />
                                    </div>
                                  </div>
                                  <p className="text-[11px] text-foreground-3 mt-1 mb-0 leading-snug">{sMeta.desc}</p>
                                  {isToggled && (
                                    <ApiKeyField
                                      provider={prov.id}
                                      status={prov.status}
                                      lastError={prov.lastError || null}
                                      initialMaskedKey={(prov.saved || ProviderKeyManager.hasKey(prov.id)) ? '••••••••••••••••' : ''}
                                      onSaveSuccess={(updated) => {
                                        const current = useChatStore.getState().providers;
                                        setProviders(current.map((p) => p.id === prov.id ? updated : p));
                                        addToast(`${sMeta.name} API key verified & saved!`, 'success');
                                      }}
                                      onDeleteSuccess={async () => {
                                        try {
                                          const refreshed = await apiRequest('/providers');
                                          setProviders(refreshed);
                                        } catch {
                                          useChatStore.getState().updateProvider(prov.id, {
                                            status: 'UNCONFIGURED',
                                            saved: false,
                                            verified: false,
                                            enabled: false,
                                          });
                                        }
                                        addToast(`${sMeta.name} API key removed.`, 'success');
                                      }}
                                    />
                                  )}
                                </div>
                              );
                            })}
                        </div>
                      </div>

                      <div className="flex items-start gap-3 p-3.5 rounded-2xl border border-border bg-background text-[11px] text-foreground-2">
                        <Shield className="w-4 h-4 text-blue-500 mt-0.5 flex-shrink-0" />
                        <span>Keys are verified against the provider API before storage. They are <strong>AES-encrypted</strong> at rest in the database and never exposed in logs or API responses.</span>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* -- Generation tab -- */}
            {tab === 'generation' && (
              <SectionCard title="Generation Parameters">
                <SettingRow
                  label="Temperature"
                  desc={`Controls randomness. Lower = more focused, higher = more creative. Current: ${temperature}`}
                >
                  <div className="flex items-center gap-2 text-foreground">
                    <span className="text-xs text-foreground-3 w-5 text-right">0</span>
                    <input
                      type="range" min="0" max="1" step="0.05"
                      value={temperature}
                      onChange={(e) => setTemperatureState(parseFloat(e.target.value))}
                      className="w-28 h-1.5 bg-surface-3 rounded-lg appearance-none cursor-pointer accent-blue-600"
                    />
                    <span className="text-xs text-foreground-3 w-5">1</span>
                    <span className="text-xs font-mono font-bold text-foreground w-8 text-right">{temperature}</span>
                  </div>
                </SettingRow>

                <SettingRow label="Max Output Tokens" desc="Maximum number of tokens in the response.">
                  <input
                    type="number"
                    value={maxTokens}
                    onChange={(e) => setMaxTokensState(Math.max(256, Math.min(8192, parseInt(e.target.value) || 2048)))}
                    min={256} max={8192} step={256}
                    className="w-24 bg-background border border-border rounded-lg px-2 py-1.5 text-xs text-foreground text-right focus:outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500/30 shadow-inner font-semibold"
                  />
                </SettingRow>

                <SettingRow label="Streaming Responses" desc="Show responses as they are generated token by token.">
                  <Toggle label="Streaming responses" checked={streaming} onChange={setStreamingState} />
                </SettingRow>

                <div className="pt-4 pb-2 flex justify-end border-t border-border/40">
                  <button
                    type="button"
                    onClick={handleSaveGeneration}
                    className={`flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs font-bold transition-all duration-200 cursor-pointer active:scale-95 shadow-sm
                      ${saved
                        ? 'bg-emerald-500/15 border border-emerald-500/30 text-emerald-400'
                        : 'bg-primary text-primary-foreground hover:brightness-110 border border-primary/20'}`}
                  >
                    {saved ? <Check className="w-4 h-4 text-emerald-400" /> : <Save className="w-4 h-4" />}
                    <span>{saved ? 'Changes Saved to DB & Cache!' : 'Save Changes'}</span>
                  </button>
                </div>
              </SectionCard>
            )}

            {/* -- Features tab -- */}
            {tab === 'features' && (
              <SectionCard title="AI Feature Flags">
                <SettingRow label="Semantic Memory" desc="Automatically extract and recall long-term facts about you.">
                  <Toggle label="Semantic Memory" checked={memoryEnabled} onChange={setMemoryEnabled} />
                </SettingRow>
                <SettingRow label="RAG (Document Q&A)" desc="Use uploaded documents as context for responses.">
                  <Toggle label="RAG Document Q&A" checked={ragEnabled} onChange={setRagEnabled} />
                </SettingRow>
                <SettingRow label="Tool Calling" desc="Allow the AI to execute functions and external tools.">
                  <Toggle label="Tool Calling" checked={toolsEnabled} onChange={setToolsEnabled} />
                </SettingRow>
                <SettingRow label="Web Search" desc="Enable real-time web search via Tavily.">
                  <Toggle label="Web Search" checked={webEnabled} onChange={setWebEnabled} />
                </SettingRow>
                <SettingRow label="Developer HUD" desc="Show execution telemetry alongside chat messages.">
                  <Toggle
                    label="Developer HUD"
                    checked={developerMode}
                    onChange={(v) => { if (v !== developerMode) toggleDeveloperMode(); }}
                  />
                </SettingRow>
              </SectionCard>
            )}

            {/* -- Documents tab -- */}
            {tab === 'documents' && (
              <div className="settings-section space-y-6 animate-fade-in">
                <div>
                  <h2 className="text-base font-bold text-foreground flex items-center gap-2">
                    <FolderClosed className="w-4 h-4 text-blue-400" />
                    Agent Documents Ingestion
                  </h2>
                  <p className="text-xs text-foreground-2 mt-1 leading-relaxed">
                    Upload documents to populate the vector store. The agent retrieves knowledge from these files for context-aware Q&amp;A.
                  </p>
                </div>

                <div className="h-px bg-border" />

                <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
                  {/* Upload column */}
                  <div className="space-y-4">
                    <div className="p-5 rounded-2xl border border-border bg-background space-y-4">
                      <h3 className="text-xs font-bold uppercase tracking-wider text-foreground-3 flex items-center gap-2">
                        <UploadCloud className="w-4 h-4 text-blue-500" />
                        <span>Ingest Document</span>
                      </h3>
                      <p className="text-foreground-2 text-[10px] leading-relaxed">
                        Upload PDF, TXT, DOCX, or Excel sheets. openChat parses, chunks, embeds, and indexes the content into the vector store automatically.
                      </p>

                      <label className={`w-full flex flex-col items-center justify-center border-2 border-dashed rounded-xl p-6 cursor-pointer transition-all duration-150
                        ${uploading
                          ? 'border-blue-500/40 bg-blue-500/5 cursor-not-allowed'
                          : 'border-border hover:border-blue-500/40 hover:bg-blue-500/5'}`}>
                        <UploadCloud className={`w-7 h-7 mb-2 ${uploading ? 'text-blue-400 animate-pulse' : 'text-foreground-3'}`} />
                        <span className="text-[10px] font-semibold text-foreground">
                          {uploading ? 'Processing...' : 'Click to select a file'}
                        </span>
                        <span className="text-[9px] text-foreground-3 mt-1">PDF, DOCX, TXT, XLSX, Code files &bull; up to 20 MB</span>
                        <input
                          type="file"
                          className="hidden"
                          onChange={handleFileUpload}
                          disabled={uploading}
                          accept=".pdf,.docx,.doc,.xlsx,.xls,.pptx,.ppt,.txt,.md,.csv,.json,.py,.js,.ts,.html,.css"
                        />
                      </label>

                      {(ingestStep >= 0 || uploadError) && (
                        <IngestionProgress
                          filename={ingestFilename}
                          currentStep={ingestStep}
                          done={ingestDone}
                          error={uploadError}
                          progress={ingestProgress}
                        />
                      )}
                    </div>
                    <PipelineExplainer />
                  </div>

                  {/* Document list column */}
                  <div className="xl:col-span-2 space-y-4">
                    <div className="flex items-center justify-between">
                      <h3 className="text-xs font-bold uppercase tracking-wider text-foreground-3">Active Vector Store Files</h3>
                      <span className="text-[10px] text-foreground-3 font-medium">{documents.length} document{documents.length !== 1 ? 's' : ''}</span>
                    </div>

                    <div className="space-y-2.5">
                      {documents.map((doc) => (
                        <div
                          key={doc.id}
                          className="p-4 rounded-xl border border-border bg-surface flex items-center justify-between shadow-sm shadow-black/10 hover:border-blue-500/30 transition-all duration-150"
                        >
                          <div className="flex items-center gap-3.5 min-w-0">
                            <div className="p-2.5 rounded-xl bg-blue-500/10 border border-blue-500/20 text-blue-400 flex-shrink-0">
                              {doc.file_type.includes('code') ? <FileCode className="w-4 h-4" /> : <FileText className="w-4 h-4" />}
                            </div>
                            <div className="min-w-0">
                              <p className="text-xs font-semibold truncate text-foreground">{doc.filename}</p>
                              <p className="text-[10px] text-foreground-3 mt-0.5">
                                {(doc.size_bytes / 1024).toFixed(1)} KB &bull; Ingested {new Date(doc.uploaded_at).toLocaleDateString()}
                              </p>
                            </div>
                          </div>

                          <div className="flex items-center gap-2.5 flex-shrink-0">
                            {doc.status === 'ready' && (
                              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[10px] font-semibold bg-emerald-500/10 text-emerald-400 border border-emerald-500/25 shadow-xs">
                                <CheckCircle2 className="w-3 h-3" />Vectorized
                              </span>
                            )}
                            {doc.status === 'processing' && (
                              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[10px] font-semibold bg-blue-500/10 text-blue-400 border border-blue-500/25 shadow-xs">
                                <Loader2 className="w-3 h-3 animate-spin" />Indexing
                              </span>
                            )}
                            {doc.status === 'failed' && (
                              <div className="flex items-center gap-2">
                                <Tooltip content={doc.error_message ? cleanErrorMessage(doc.error_message) : 'Document indexing failed. Click Retry to re-index.'} side="top">
                                  <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[10px] font-semibold bg-rose-500/10 text-rose-400 border border-rose-500/25 cursor-help shadow-xs">
                                    <XCircle className="w-3 h-3" />Failed
                                  </span>
                                </Tooltip>
                                <button
                                  type="button"
                                  onClick={() => handleRetryDoc(doc.id)}
                                  className="flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-surface-2 hover:bg-surface-3 text-foreground text-xs font-semibold border border-border/80 hover:border-primary/40 transition-all cursor-pointer active:scale-95 shadow-xs"
                                  title="Retry document indexing"
                                >
                                  <RotateCcw className="w-3 h-3 text-primary" />
                                  <span>Retry</span>
                                </button>
                              </div>
                            )}
                            <Tooltip content="Delete document" side="top">
                              <button
                                onClick={() => handleDeleteDoc(doc.id)}
                                className="p-1.5 rounded-lg border border-border bg-surface-2 text-foreground-3 hover:text-rose-400 hover:bg-rose-500/10 hover:border-rose-500/20 transition-all duration-150 cursor-pointer active:scale-95"
                                aria-label="Delete document"
                              >
                                <Trash2 className="w-3.5 h-3.5" />
                              </button>
                            </Tooltip>
                          </div>
                        </div>
                      ))}

                      {documents.length === 0 && (
                        <div className="text-center py-16 border border-dashed border-border rounded-2xl bg-background text-foreground-3">
                          <FolderClosed className="w-8 h-8 mx-auto mb-3 text-foreground-3 opacity-40" />
                          <p className="text-xs font-medium">No documents uploaded yet</p>
                          <p className="text-[10px] mt-1 text-foreground-3 font-medium">RAG will not activate until at least one document is indexed.</p>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* -- Memories tab -- */}
            {tab === 'memories' && (
              <div className="settings-section space-y-6 animate-fade-in">
                <div>
                  <h2 className="text-base font-bold text-foreground flex items-center gap-2">
                    <Brain className="w-4 h-4 text-blue-400" />
                    Agent Episodic Fact Memory
                  </h2>
                  <p className="text-xs text-foreground-2 mt-1 leading-relaxed">
                    View and manage long-term facts the AI has extracted about you, or manually record core facts and preferences.
                  </p>
                </div>

                <div className="h-px bg-border" />

                <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
                  {/* Record form */}
                  <form onSubmit={handleAddMemory} className="p-5 rounded-2xl border border-border bg-background space-y-4 h-fit">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-foreground-3 flex items-center gap-2">
                      <Brain className="w-4 h-4 text-blue-500" />
                      <span>Record Fact</span>
                    </h3>

                    <div className="space-y-1.5">
                      <label className="text-[10px] font-semibold text-foreground-2 block">Category</label>
                      <CustomSelect
                        options={MEMORY_CATEGORY_OPTIONS}
                        value={memCategory}
                        onChange={(val) => setMemCategory(val as any)}
                        align="left"
                        className="w-full"
                        buttonClassName="w-full justify-between"
                      />
                    </div>

                    <div className="space-y-1.5">
                      <label className="text-[10px] font-semibold text-foreground-2 block">Fact Content</label>
                      <textarea
                        value={memContent}
                        onChange={(e) => setMemContent(e.target.value)}
                        placeholder="User prefers Python over JS for scripting..."
                        rows={3}
                        required
                        className="w-full rounded-xl py-2 px-3 text-xs bg-surface border border-border text-foreground focus:outline-none focus:ring-1 focus:ring-blue-500 transition-all duration-150 resize-none"
                      />
                    </div>

                    <div className="space-y-2">
                      <div className="flex justify-between text-[10px] font-semibold text-foreground-2">
                        <span>Importance Score</span>
                        <span className="text-blue-400 font-bold">{memImportance}/10</span>
                      </div>
                      <input
                        type="range"
                        min="1" max="10"
                        value={memImportance}
                        onChange={(e) => setMemImportance(Number(e.target.value))}
                        className="w-full h-1.5 rounded-lg appearance-none cursor-pointer accent-blue-600 bg-surface-3"
                      />
                    </div>

                    <button
                      type="submit"
                      className="w-full flex items-center justify-center gap-2 py-2.5 rounded-xl bg-primary hover:brightness-110 text-primary-foreground font-bold text-xs transition-all shadow-sm cursor-pointer active:scale-95"
                    >
                      <Plus className="w-3.5 h-3.5" />
                      <span>Save Fact to Memory</span>
                    </button>

                    {memError && (
                      <div className="flex items-center gap-1.5 p-3 rounded-xl border border-rose-500/20 bg-rose-500/5 text-rose-400 text-[10px]">
                        <AlertCircle className="w-3.5 h-3.5 flex-shrink-0" />
                        <span>{memError}</span>
                      </div>
                    )}
                  </form>

                  {/* Memory list */}
                  <div className="xl:col-span-2 space-y-4">
                    <div className="flex items-center justify-between">
                      <h3 className="text-xs font-bold uppercase tracking-wider text-foreground-3">Long-Term Memory Registry</h3>
                      <span className="text-[10px] text-foreground-3 font-medium">{memories.length} entr{memories.length !== 1 ? 'ies' : 'y'}</span>
                    </div>

                    <div className="space-y-2.5">
                      {memories.map((m) => (
                        <div
                          key={m.id}
                          className="p-4 rounded-2xl border border-border bg-background flex items-start justify-between shadow-sm hover:border-border/80 transition-all duration-150"
                        >
                          <div className="space-y-1.5 min-w-0 pr-4">
                            <div className="flex items-center gap-2.5">
                              <span className={`inline-block px-2 py-0.5 rounded-full text-[9px] font-semibold capitalize ${
                                m.category === 'preference' ? 'bg-violet-500/10 text-violet-400 border border-violet-500/20' :
                                m.category === 'goal'       ? 'bg-amber-500/10 text-amber-400 border border-amber-500/20' :
                                m.category === 'topic'      ? 'bg-pink-500/10 text-pink-400 border border-pink-500/20' :
                                'bg-blue-500/10 text-blue-400 border border-blue-500/20'
                              }`}>
                                {m.category}
                              </span>
                              <span className="flex items-center gap-1 text-[9px] text-foreground-3 font-medium">
                                <Sparkles className="w-3.5 h-3.5 text-amber-400" />
                                <span>Importance: {m.importance_score}/10</span>
                              </span>
                            </div>
                            <p className="text-xs leading-relaxed text-foreground-2">{m.content}</p>
                            <p className="text-[9px] text-foreground-3 flex items-center gap-1">
                              <Calendar className="w-3.5 h-3.5" />
                              <span>Synthesized {new Date(m.created_at).toLocaleDateString()}</span>
                            </p>
                          </div>
                          <Tooltip content="Delete memory" side="top">
                            <button
                              onClick={() => handleDeleteMemory(m.id)}
                              className="p-1.5 rounded-lg border border-border bg-surface-2 text-foreground-3 hover:text-rose-400 hover:bg-rose-500/10 hover:border-rose-500/20 transition-all duration-150 flex-shrink-0"
                              aria-label="Delete memory"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                            </button>
                          </Tooltip>
                        </div>
                      ))}

                      {memories.length === 0 && (
                        <div className="text-center py-16 border border-dashed border-border rounded-2xl bg-background text-foreground-3">
                          <Brain className="w-8 h-8 mx-auto mb-3 text-foreground-3 opacity-40" />
                          <p className="text-xs font-medium">No long-term memories yet</p>
                          <p className="text-[10px] mt-1 text-foreground-3 font-medium">Let the agent parse user context to auto-extract facts.</p>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            )}



            {/* ── Remote MCP Servers tab ── */}
            {tab === 'mcpservers' && (
              <div className="space-y-8">
                {/* Hero Banner */}
                <div className="p-6 rounded-2xl bg-gradient-to-br from-primary/10 via-surface-2 to-surface border border-primary/20 space-y-3 shadow-sm">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-3 text-foreground font-semibold text-sm">
                      <div className="w-9 h-9 rounded-xl bg-primary/20 border border-primary/30 flex items-center justify-center text-primary shadow-xs flex-shrink-0">
                        <Radio className="w-4 h-4" />
                      </div>
                      <div>
                        <h3 className="text-sm font-bold text-foreground">Remote MCP Server Integration</h3>
                        <p className="text-[11px] text-foreground-3">Connect external tools and agent workflows via Model Context Protocol</p>
                      </div>
                    </div>
                    <span className="hidden sm:inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-[10px] font-semibold bg-primary/15 text-primary border border-primary/30">
                      <span className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse" />
                      MCP 2024-11-05 Spec
                    </span>
                  </div>
                  <p className="text-xs text-foreground-2 leading-relaxed">
                    Connect your deployed Model Context Protocol (MCP) servers by providing their HTTP or SSE endpoint URL.
                    The agent automatically performs tool discovery, validates JSON schemas, and registers capabilities with database &amp; Redis persistence.
                  </p>
                </div>

                {/* Add Remote MCP Server Form - elevated z-20 so dropdown floats above next card */}
                <SectionCard title="Add Remote MCP Server" className="relative z-20">
                  <div className="space-y-6">
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
                      <div className="space-y-1.5">
                        <label className="block text-xs font-semibold text-foreground-2">
                          Server Name <span className="text-rose-400">*</span>
                        </label>
                        <input
                          id="mcp-name-input"
                          type="text"
                          value={mcpName}
                          onChange={(e) => setMcpName(e.target.value)}
                          placeholder="e.g. Weather & Geocoding Tool"
                          className="w-full h-11 px-4 rounded-xl border border-border bg-background text-foreground text-xs focus:ring-2 focus:ring-primary/40 focus:border-primary outline-none transition-all shadow-inner"
                        />
                      </div>
                      <div className="space-y-1.5">
                        <label className="block text-xs font-semibold text-foreground-2">
                          Server Endpoint URL <span className="text-rose-400">*</span>
                        </label>
                        <input
                          id="mcp-url-input"
                          type="url"
                          value={mcpUrl}
                          onChange={(e) => setMcpUrl(e.target.value)}
                          placeholder="https://my-mcp-server.onrender.com/mcp"
                          className="w-full h-11 px-4 rounded-xl border border-border bg-background text-foreground text-xs font-mono focus:ring-2 focus:ring-primary/40 focus:border-primary outline-none transition-all shadow-inner"
                        />
                      </div>
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-2 gap-5 items-start">
                      <div className="space-y-1.5">
                        <label className="block text-xs font-semibold text-foreground-2">
                          Authorization Header / Token <span className="text-foreground-3 text-[10px] font-normal">(Optional)</span>
                        </label>
                        <input
                          type="password"
                          value={mcpAuth}
                          onChange={(e) => setMcpAuth(e.target.value)}
                          placeholder="Bearer secret-token or API key"
                          className="w-full h-11 px-4 rounded-xl border border-border bg-background text-foreground text-xs font-mono focus:ring-2 focus:ring-primary/40 focus:border-primary outline-none transition-all shadow-inner"
                        />
                      </div>
                      <div className="space-y-1.5">
                        <label className="block text-xs font-semibold text-foreground-2">
                          Transport Protocol
                        </label>
                        <CustomSelect
                          options={MCP_TRANSPORT_OPTIONS}
                          value={mcpTransport}
                          onChange={(val) => setMcpTransport(val)}
                          align="left"
                          className="w-full"
                          buttonClassName="w-full h-11 px-4 rounded-xl bg-background border border-border text-foreground hover:bg-surface-2/60 transition-all shadow-inner justify-between"
                          menuClassName="w-full min-w-[280px]"
                        />
                      </div>
                    </div>

                    {/* Action buttons with clean separation */}
                    <div className="pt-5 border-t border-border/50 flex flex-wrap items-center gap-3.5">
                      <button
                        type="button"
                        onClick={handleTestMcpConnection}
                        disabled={isTestingMcp}
                        className="flex items-center gap-2 px-4 py-2.5 rounded-xl border border-border bg-surface-2 hover:bg-surface-3 text-foreground text-xs font-semibold disabled:opacity-60 disabled:cursor-not-allowed transition-all cursor-pointer active:scale-95 shadow-xs"
                      >
                        {isTestingMcp ? <Loader2 className="w-3.5 h-3.5 animate-spin text-primary" /> : <RefreshCw className="w-3.5 h-3.5 text-primary" />}
                        <span>{isTestingMcp ? 'Testing Connection...' : 'Test Connection'}</span>
                      </button>

                      <button
                        type="button"
                        onClick={handleAddMcpServer}
                        disabled={isSavingMcp}
                        className="flex items-center gap-2 px-5 py-2.5 rounded-xl bg-primary text-primary-foreground text-xs font-bold hover:brightness-110 disabled:opacity-60 disabled:cursor-not-allowed transition-all shadow-sm cursor-pointer active:scale-95"
                      >
                        {isSavingMcp ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PlusCircle className="w-3.5 h-3.5" />}
                        <span>{isSavingMcp ? 'Registering Server...' : 'Save & Register Server'}</span>
                      </button>
                    </div>

                    {/* Test result card */}
                    {mcpTestResult && (
                      <div className={`p-4 rounded-xl border text-xs space-y-2.5 animate-fade-in ${
                        mcpTestResult.status === 'success'
                          ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-400'
                          : 'bg-rose-500/10 border-rose-500/30 text-rose-400'
                      }`}>
                        <div className="flex items-center justify-between font-bold">
                          <div className="flex items-center gap-2">
                            {mcpTestResult.status === 'success' ? <CheckCircle2 className="w-4 h-4 text-emerald-400" /> : <XCircle className="w-4 h-4 text-rose-400" />}
                            <span className="text-xs">{mcpTestResult.status === 'success' ? 'Connection Successful' : 'Connection Failed'}</span>
                          </div>
                          {mcpTestResult.latency_ms !== undefined && (
                            <span className="text-[11px] font-mono opacity-80">{mcpTestResult.latency_ms}ms latency</span>
                          )}
                        </div>
                        <p className="text-[11px] leading-relaxed opacity-90">{mcpTestResult.message}</p>
                        
                        {mcpTestResult.tools && mcpTestResult.tools.length > 0 && (
                          <div className="pt-3 border-t border-emerald-500/20 space-y-2">
                            <span className="font-semibold text-[11px] block">Discovered Tools ({mcpTestResult.tools.length}):</span>
                            <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-2.5">
                              {mcpTestResult.tools.map((t: any) => (
                                <div key={t.name} className="p-2.5 rounded-xl bg-emerald-500/15 border border-emerald-500/30 text-emerald-300">
                                  <div className="font-mono text-[11px] font-bold truncate">⚡ {t.name}</div>
                                  {t.description && (
                                    <div className="text-[10px] opacity-80 truncate mt-0.5" title={t.description}>{t.description}</div>
                                  )}
                                </div>
                              ))}
                            </div>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                </SectionCard>

                {/* Configured Remote MCP Servers */}
                <SectionCard title="Configured Remote MCP Servers">
                  {isLoadingMcp ? (
                    <div className="flex items-center justify-center py-12 text-foreground-3 text-xs gap-2">
                      <Loader2 className="w-4 h-4 animate-spin text-primary" />
                      <span>Loading MCP servers...</span>
                    </div>
                  ) : mcpError ? (
                    <div className="text-center py-12 px-4 border border-rose-500/30 rounded-2xl bg-rose-500/5 space-y-3">
                      <AlertCircle className="w-7 h-7 mx-auto text-rose-400" />
                      <p className="text-xs font-semibold text-foreground">Failed to load Remote MCP Servers</p>
                      <p className="text-[11px] text-rose-300 max-w-sm mx-auto">{mcpError}</p>
                      <button
                        type="button"
                        onClick={fetchMcpServers}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-surface-2 hover:bg-surface-3 border border-border text-xs font-medium text-foreground transition-colors"
                      >
                        <RefreshCw className="w-3.5 h-3.5" />
                        <span>Retry</span>
                      </button>
                    </div>
                  ) : mcpServers.length === 0 ? (
                    <div className="text-center py-14 border border-dashed border-border rounded-2xl bg-background text-foreground-3 space-y-2.5">
                      <Link2 className="w-9 h-9 mx-auto text-foreground-3 opacity-40" />
                      <p className="text-xs font-semibold text-foreground">No Remote MCP Servers Connected</p>
                      <p className="text-[11px] text-foreground-3 max-w-sm mx-auto leading-relaxed">
                        Enter your server URL above and click "Save &amp; Register Server" to connect custom tool endpoints.
                      </p>
                    </div>
                  ) : (
                    <div className="space-y-5">
                      {mcpServers.map((srv) => (
                        <div
                          key={srv.id}
                          className="p-5 sm:p-6 rounded-2xl border border-border bg-background hover:border-border/80 transition-all space-y-4 shadow-sm"
                        >
                          {/* Top row: Name, status badge, protocol, toggle, and delete */}
                          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                            <div className="flex flex-wrap items-center gap-2.5">
                              <h4 className="text-xs font-bold text-foreground tracking-tight">{srv.name}</h4>
                              <span className={`px-2.5 py-0.5 rounded-full text-[10px] font-bold ${
                                srv.is_enabled
                                  ? 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/30'
                                  : 'bg-zinc-500/15 text-zinc-400 border border-zinc-500/30'
                              }`}>
                                {srv.is_enabled ? 'Active' : 'Disabled'}
                              </span>
                              <span className="px-2.5 py-0.5 rounded-full text-[10px] font-mono text-foreground-3 bg-surface-2 border border-border">
                                {srv.transport_type === 'http_sse' ? 'SSE Stream' : 'HTTP JSON-RPC'}
                              </span>
                            </div>

                            <div className="flex items-center gap-4">
                              {/* Animated Toggle Switch */}
                              <div className="flex items-center gap-2.5">
                                <span className="text-[11px] font-medium text-foreground-3">
                                  {srv.is_enabled ? 'Enabled' : 'Disabled'}
                                </span>
                                <Toggle
                                  label={`Toggle ${srv.name}`}
                                  checked={srv.is_enabled}
                                  onChange={() => handleToggleMcpServer(srv.id, srv.is_enabled)}
                                />
                              </div>

                              {/* Delete button */}
                              <button
                                type="button"
                                onClick={() => handleDeleteMcpServer(srv.id)}
                                className="p-2 rounded-xl border border-border bg-surface-2 text-foreground-3 hover:text-rose-400 hover:bg-rose-500/10 hover:border-rose-500/20 transition-all cursor-pointer"
                                title="Delete MCP Server"
                              >
                                <Trash2 className="w-3.5 h-3.5" />
                              </button>
                            </div>
                          </div>

                          {/* URL row with copy button */}
                          <div className="flex items-center gap-3 p-3 rounded-xl bg-surface-2/70 border border-border/80">
                            <span className="text-[11px] font-mono text-foreground-2 truncate flex-1 select-all">
                              {srv.url}
                            </span>
                            <button
                              type="button"
                              onClick={() => handleCopyMcpUrl(srv.id, srv.url)}
                              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-surface-3 hover:bg-surface-1 border border-border text-[11px] font-medium text-foreground transition-all cursor-pointer flex-shrink-0 active:scale-95"
                              title="Copy URL"
                            >
                              {copiedServerId === srv.id ? (
                                <>
                                  <CheckCheck className="w-3.5 h-3.5 text-emerald-400" />
                                  <span className="text-emerald-400 font-semibold">Copied</span>
                                </>
                              ) : (
                                <>
                                  <Copy className="w-3.5 h-3.5 text-foreground-3" />
                                  <span>Copy</span>
                                </>
                              )}
                            </button>
                          </div>

                          {/* Discovered Tools Grid */}
                          {srv.discovered_tools && srv.discovered_tools.length > 0 && (
                            <div className="pt-3 border-t border-border/60 space-y-2">
                              <div className="flex items-center justify-between">
                                <span className="text-[11px] font-bold text-foreground-2 flex items-center gap-1.5">
                                  <Zap className="w-3.5 h-3.5 text-primary" />
                                  Discovered Tools ({srv.discovered_tools.length})
                                </span>
                                <span className="text-[10px] text-foreground-3">
                                  Ready for AI function calling
                                </span>
                              </div>
                              
                              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                                {srv.discovered_tools.map((t) => (
                                  <div
                                    key={t.name}
                                    className="p-3 rounded-xl bg-surface-2 border border-border/70 flex flex-col justify-between gap-1.5 hover:border-primary/40 transition-colors"
                                  >
                                    <div className="flex items-center justify-between gap-2">
                                      <span className="font-mono text-xs font-bold text-primary truncate flex items-center gap-1.5">
                                        <span>⚡</span>
                                        <span>{t.name}</span>
                                      </span>
                                      <span className="text-[9px] font-semibold text-foreground-3 px-1.5 py-0.5 rounded bg-surface-3 border border-border/50 uppercase tracking-wider">
                                        Tool
                                      </span>
                                    </div>
                                    {t.description ? (
                                      <p className="text-[11px] text-foreground-3 line-clamp-2 leading-relaxed" title={t.description}>
                                        {t.description}
                                      </p>
                                    ) : (
                                      <p className="text-[10px] text-foreground-3 italic">No description provided</p>
                                    )}
                                  </div>
                                ))}
                              </div>
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </SectionCard>
              </div>
            )}



            {/* ── Account tab ── */}
            {tab === 'account' && (

              <>
                <SectionCard title="Profile">
                  <SettingRow label="Name" desc={user?.full_name || 'Not set'}>
                    <span className="text-xs text-foreground-2 font-semibold">{user?.email}</span>
                  </SettingRow>
                </SectionCard>

                <SsoAccountSection addToast={addToast} />

                <SectionCard title="Data Management">
                  <SettingRow label="Export Workspace Data" desc="Download all your chat history as a JSON file.">
                    <button
                      onClick={handleExportData}
                      className="flex items-center gap-1.5 px-3 py-2 rounded-xl border border-border bg-background hover:bg-surface-2 text-foreground text-xs font-bold transition-all duration-150 shadow-sm active:scale-[0.98]"
                    >
                      <Download className="w-3.5 h-3.5 text-foreground-3" />
                      <span>Export Data</span>
                    </button>
                  </SettingRow>

                  <SettingRow label="Delete All Conversations" desc="Permanently remove all chat history. This action is irreversible." danger>
                    <button
                      onClick={handleDeleteConversations}
                      className={`flex items-center gap-1.5 px-3 py-2 rounded-xl border text-xs font-bold transition-all duration-150 shadow-sm active:scale-[0.98]
                        ${deleteConfirm
                          ? 'bg-rose-955/20 border-rose-800/40 text-rose-400 hover:bg-rose-955/30'
                          : 'bg-background border-border text-rose-400 hover:bg-surface-2'}`}
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                      <span>{deleteConfirm ? 'Confirm Delete' : 'Delete All'}</span>
                    </button>
                  </SettingRow>
                </SectionCard>

                <SectionCard title="Session">
                  <SettingRow label="Sign Out" desc="Log out of your current workspace session." danger>
                    <button
                      onClick={handleLogout}
                      className="flex items-center gap-1.5 px-3 py-2 rounded-xl border border-rose-900/30 bg-rose-955/10 hover:bg-rose-955/25 text-rose-400 text-xs font-bold transition-all duration-150 shadow-sm active:scale-[0.98]"
                    >
                      <LogOut className="w-3.5 h-3.5" />
                      <span>Logout</span>
                    </button>
                  </SettingRow>
                </SectionCard>
              </>
            )}

            {/* ── Appearance tab ── */}
            {tab === 'appearance' && (
              <>
                <SectionCard title="Theme">
                  <SettingRow label="Color Theme" desc="Choose interface color scheme. Updates instantly.">
                    <CustomSelect options={THEME_OPTIONS} value={theme} onChange={(v) => setTheme(v as any)} />
                  </SettingRow>
                  <SettingRow label="Contrast Mode" desc="Increase contrast for better readability.">
                    <CustomSelect options={CONTRAST_OPTIONS} value={contrastMode} onChange={(v) => setContrastMode(v as any)} />
                  </SettingRow>
                  <SettingRow label="Accent Color" desc="Highlight color used across the UI.">
                    <CustomSelect options={ACCENT_OPTIONS} value={accentColor} onChange={(v) => setAccentColor(v as any)} />
                  </SettingRow>
                </SectionCard>
                <SectionCard title="Layout & Typography">
                  <SettingRow label="Font Size" desc="Adjust the base font size across the workspace.">
                    <CustomSelect options={FONT_SIZE_OPTIONS} value={fontSize} onChange={(v) => setFontSize(v as any)} />
                  </SettingRow>
                  <SettingRow label="Compact Mode" desc="Reduce padding and spacing for a denser layout.">
                    <Toggle checked={compactMode} onChange={setCompactMode} label="Compact mode" />
                  </SettingRow>
                </SectionCard>
                <SectionCard title="Display Language">
                  <SettingRow label="Interface Language" desc="Language used for labels and UI text (AI responses use the model's language).">
                    <CustomSelect options={LANGUAGE_OPTIONS} value={language} onChange={setLanguage} />
                  </SettingRow>
                </SectionCard>
              </>
            )}

            {/* ── Profile tab ── */}
            {tab === 'profile' && (
              <>
                <SectionCard title="Account Information">
                  <SettingRow label="Display Name" desc={user?.full_name || 'Not set'}>
                    <span className="text-xs text-foreground-2 font-mono bg-surface-2 px-3 py-1.5 rounded-lg border border-border">{user?.full_name || '—'}</span>
                  </SettingRow>
                  <SettingRow label="Email Address" desc="Your verified login email.">
                    <span className="text-xs text-foreground-2 font-mono bg-surface-2 px-3 py-1.5 rounded-lg border border-border">{user?.email || '—'}</span>
                  </SettingRow>
                  <SettingRow label="Account Created" desc="When your account was registered.">
                    <span className="text-xs text-foreground-3">{user?.created_at ? new Date(user.created_at).toLocaleDateString('en-US', { year: 'numeric', month: 'long', day: 'numeric' }) : '—'}</span>
                  </SettingRow>
                  <SettingRow label="Account Status" desc="Your account's current verification status.">
                    <span className={`text-xs font-bold px-2.5 py-1 rounded-full ${user?.is_active ? 'bg-emerald-500/10 text-emerald-400 border border-emerald-500/20' : 'bg-amber-500/10 text-amber-400 border border-amber-500/20'}`}>
                      {user?.is_active ? '✓ Active' : 'Inactive'}
                    </span>
                  </SettingRow>
                </SectionCard>
                <SectionCard title="Actions">
                  <SettingRow label="Export Your Data" desc="Download all conversations as JSON.">
                    <button onClick={handleExportData} className="flex items-center gap-1.5 px-3 py-2 rounded-xl border border-border bg-background hover:bg-surface-2 text-foreground text-xs font-bold transition-all shadow-sm active:scale-[0.98]">
                      <Download className="w-3.5 h-3.5 text-foreground-3" /><span>Export JSON</span>
                    </button>
                  </SettingRow>
                  <SettingRow label="Sign Out" desc="End your current workspace session." danger>
                    <button onClick={handleLogout} className="flex items-center gap-1.5 px-3 py-2 rounded-xl border border-rose-900/30 bg-rose-950/10 hover:bg-rose-950/25 text-rose-400 text-xs font-bold transition-all shadow-sm active:scale-[0.98]">
                      <LogOut className="w-3.5 h-3.5" /><span>Sign Out</span>
                    </button>
                  </SettingRow>
                </SectionCard>
              </>
            )}

            {/* ── Personalization tab ── */}
            {tab === 'personalization' && (
              <PersonalizationTab addToast={addToast} />
            )}

            {/* ── Notifications tab ── */}
            {tab === 'notifications' && (
              <NotificationsTab addToast={addToast} />
            )}

            {/* ── Voice tab ── */}
            {tab === 'voice' && (
              <VoiceTab enableDictation={enableDictation} setEnableDictation={setEnableDictation} addToast={addToast} />
            )}

            {/* ── Keyboard Shortcuts tab ── */}
            {tab === 'shortcuts' && (
              <>
                <SectionCard title="Global Shortcuts">
                  {[
                    { keys: ['Ctrl', 'K'],          label: 'New Chat',               desc: 'Start a fresh conversation' },
                    { keys: ['Ctrl', 'F'],          label: 'Search Conversations',   desc: 'Open global conversation search' },
                    { keys: ['Ctrl', '/'],          label: 'Focus Composer',         desc: 'Jump to the message input box' },
                    { keys: ['Shift', 'Enter'],     label: 'New Line',               desc: 'Insert a line break in the composer' },
                    { keys: ['Enter'],              label: 'Send Message',           desc: 'Submit your message to the AI' },
                    { keys: ['Ctrl', 'Shift', 'D'], label: 'Developer Mode',         desc: 'Toggle the developer panel' },
                    { keys: ['Ctrl', 'Shift', 'S'], label: 'Stop Generation',        desc: 'Abort the current AI response' },
                    { keys: ['Esc'],                label: 'Close Modal / Clear',    desc: 'Dismiss overlays, dialogs and menus' },
                  ].map(({ keys, label, desc }) => (
                    <SettingRow key={label} label={label} desc={desc}>
                      <div className="flex items-center gap-1">
                        {keys.map((k, i) => (
                          <span key={i} className="inline-flex">
                            {i > 0 && <span className="text-foreground-3 text-xs mx-0.5">+</span>}
                            <kbd className="px-2 py-0.5 text-[10px] font-mono font-bold bg-surface-3 border border-border rounded-md text-foreground shadow-sm">{k}</kbd>
                          </span>
                        ))}
                      </div>
                    </SettingRow>
                  ))}
                </SectionCard>
                <SectionCard title="Message Actions">
                  {[
                    { keys: ['Click', 'Copy icon'],  label: 'Copy Message',    desc: 'Copy assistant response to clipboard' },
                    { keys: ['Click', 'Edit icon'],  label: 'Edit Message',    desc: 'Edit your previous message and resubmit' },
                    { keys: ['Click', 'Retry icon'], label: 'Retry',           desc: 'Regenerate the last AI response' },
                  ].map(({ keys, label, desc }) => (
                    <SettingRow key={label} label={label} desc={desc}>
                      <div className="flex items-center gap-1">
                        {keys.map((k, i) => (
                          <span key={i} className="inline-flex">
                            {i > 0 && <span className="text-foreground-3 text-xs mx-0.5">→</span>}
                            <kbd className="px-2 py-0.5 text-[10px] font-mono font-bold bg-surface-3 border border-border rounded-md text-foreground shadow-sm">{k}</kbd>
                          </span>
                        ))}
                      </div>
                    </SettingRow>
                  ))}
                </SectionCard>
              </>
            )}

            {/* ── Usage & Free Limits tab ── */}
            {tab === 'usage' && (
              <UsageTab />
            )}

            {/* ── Storage tab ── */}
            {tab === 'storage' && (
              <StorageTab addToast={addToast} />
            )}

            {/* ── Connections tab ── */}
            {tab === 'connections' && (
              <>
                <SectionCard title="OAuth Providers">
                  {[
                    { name: 'Google', icon: '🔵', desc: 'Sign in with your Google account', docsUrl: 'https://console.cloud.google.com', configured: !!(typeof window !== 'undefined') },
                    { name: 'GitHub', icon: '⚫', desc: 'Sign in with your GitHub account', docsUrl: 'https://github.com/settings/developers', configured: !!(typeof window !== 'undefined') },
                  ].map(({ name, icon, desc, docsUrl }) => (
                    <SettingRow key={name} label={`${icon} ${name}`} desc={desc}>
                      <a href={docsUrl} target="_blank" rel="noopener noreferrer"
                        className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-border bg-background hover:bg-surface-2 text-foreground-2 text-xs font-semibold transition-all">
                        <ExternalLink className="w-3 h-3" /><span>Configure</span>
                      </a>
                    </SettingRow>
                  ))}
                </SectionCard>
                <SectionCard title="Search Providers">
                  {SEARCH_PROVIDER_IDS.map((id) => {
                    const meta = SEARCH_PROVIDER_METADATA[id];
                    return (
                      <SettingRow key={id} label={meta.name} desc={meta.desc}>
                        <a href={meta.docsUrl} target="_blank" rel="noopener noreferrer"
                          className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-border bg-background hover:bg-surface-2 text-foreground-2 text-xs font-semibold transition-all">
                          <ExternalLink className="w-3 h-3" /><span>Get API Key</span>
                        </a>
                      </SettingRow>
                    );
                  })}
                </SectionCard>
                <SectionCard title="Note">
                  <div className="py-3 px-1 text-xs text-foreground-2 leading-relaxed space-y-2">
                    <p>Configure AI provider keys in the <button onClick={() => setTab('models')} className="text-blue-400 underline font-semibold">AI Models</button> tab.</p>
                    <p>Configure MCP servers in the <button onClick={() => setTab('mcpservers')} className="text-blue-400 underline font-semibold">MCP Servers</button> tab.</p>
                    <p className="text-foreground-3">OAuth configuration requires updates to your <code className="bg-surface-3 px-1 rounded text-[10px]">.env</code> file on the server.</p>
                  </div>
                </SectionCard>
              </>
            )}

            {/* ── Git tab ── */}
            {tab === 'git' && (
              <GitTab addToast={addToast} />
            )}

            {/* ── Environments tab ── */}
            {tab === 'environments' && (
              <>
                <SectionCard title="Runtime Environment">
                  <div className="py-4 space-y-3">
                    {[
                      { key: 'Node.js', value: 'Vite 5 (Browser)', icon: '🟢' },
                      { key: 'Python', value: 'FastAPI + Uvicorn (Backend)', icon: '🐍' },
                      { key: 'Database', value: 'SQLite (local) / PostgreSQL (prod)', icon: '🗄️' },
                      { key: 'Vector DB', value: 'ChromaDB (local)', icon: '🔵' },
                      { key: 'Cache', value: 'Redis (optional) / SQLite fallback', icon: '⚡' },
                    ].map(({ key, value, icon }) => (
                      <div key={key} className="flex items-center justify-between py-2 border-b border-border/50 last:border-0">
                        <span className="text-xs font-semibold text-foreground">{icon} {key}</span>
                        <span className="text-xs text-foreground-3 font-mono">{value}</span>
                      </div>
                    ))}
                  </div>
                </SectionCard>
                <SectionCard title="Environment Variables">
                  <div className="py-3 px-1 space-y-2">
                    <p className="text-xs text-foreground-2 leading-relaxed">
                      Configure environment variables in your <code className="bg-surface-3 px-1.5 py-0.5 rounded text-[10px] font-mono">.env</code> file at the project root.
                      Never commit secrets to version control.
                    </p>
                    <div className="bg-surface-2 border border-border rounded-xl p-4 font-mono text-[10px] text-foreground-2 space-y-1">
                      {[
                        '# AI Providers',
                        'GROQ_API_KEY=gsk_...',
                        'GEMINI_API_KEY=AIza...',
                        'OPENAI_API_KEY=sk-...',
                        '',
                        '# Search',
                        'TAVILY_API_KEY=tvly-...',
                        '',
                        '# Database',
                        'DATABASE_URL=sqlite:///./sql_app.db',
                      ].map((line, i) => (
                        <p key={i} className={line.startsWith('#') ? 'text-foreground-3' : line === '' ? 'h-2' : 'text-emerald-400/80'}>{line || '\u00a0'}</p>
                      ))}
                    </div>
                    <p className="text-[10px] text-foreground-3">Restart the backend after changing environment variables.</p>
                  </div>
                </SectionCard>
              </>
            )}

          </div>
        </div>
      </div>

      {/* Shared Links Modal */}
      {showSharedLinksModal && (
        <div
          className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4 animate-fade-in"
          onClick={(e) => { if (e.target === e.currentTarget) setShowSharedLinksModal(false); }}
        >
          <div className="bg-surface border border-border rounded-2xl max-w-md w-full shadow-2xl overflow-hidden">
            {/* Header */}
            <div className="flex items-center justify-between px-5 py-4 border-b border-border bg-surface-2/40">
              <div className="flex items-center gap-2">
                <div className="w-7 h-7 rounded-lg bg-blue-500/10 border border-blue-500/20 flex items-center justify-center">
                  <Link2 className="w-3.5 h-3.5 text-blue-400" />
                </div>
                <h3 className="font-bold text-sm text-foreground">Shared Links</h3>
              </div>
              <button
                onClick={() => setShowSharedLinksModal(false)}
                className="p-1.5 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-3 transition-colors"
              >
                <XCircle className="w-4 h-4" />
              </button>
            </div>
            {/* Body */}
            <div className="p-5 space-y-2 max-h-72 overflow-y-auto">
              {sharedChatsList.length === 0 ? (
                <div className="flex flex-col items-center gap-2 py-8">
                  <Globe className="w-8 h-8 text-foreground-3/40" />
                  <p className="text-xs text-foreground-3 italic">No active shared public links found.</p>
                </div>
              ) : (
                sharedChatsList.map((c) => (
                    <div key={c.id} className="flex items-center justify-between p-3 rounded-xl bg-surface-2 border border-border hover:border-border-2 transition-colors">
                      <div className="flex items-center gap-2 min-w-0 flex-1 pr-2">
                        <Link2 className="w-3 h-3 text-foreground-3 flex-shrink-0" />
                        <span className="text-xs text-foreground font-medium truncate">{c.title || 'Untitled Snapshot'}</span>
                      </div>
                      <button
                        onClick={() => {
                          localStorage.removeItem(`shared_link_${c.id}`);
                          if (c.title?.includes('[Shared]')) {
                            useChatStore.getState().updateChat({
                              ...c,
                              title: c.title.replace(/\s*\[Shared\]/g, '').trim() || 'Conversation',
                            });
                          }
                          setSharedLinksRefresh((n) => n + 1);
                          addToast('Shared link revoked.', 'success');
                        }}
                        className="inline-flex items-center gap-1 text-[11px] text-rose-400 hover:text-rose-300
                          font-semibold px-2.5 py-1 rounded-lg hover:bg-rose-950/20
                          border border-transparent hover:border-rose-900/30 transition-all flex-shrink-0 cursor-pointer"
                      >
                        <XCircle className="w-3 h-3" /> Revoke
                      </button>
                    </div>
                  ))
              )}
            </div>
            {/* Footer */}
            <div className="flex justify-end px-5 py-3 border-t border-border bg-surface-2/20">
              <button
                onClick={() => setShowSharedLinksModal(false)}
                className="px-4 py-1.5 rounded-lg bg-surface-2 hover:bg-surface-3 border border-border
                  text-foreground text-xs font-semibold transition-all active:scale-[0.97]"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Archived Chats Modal */}
      {showArchivedChatsModal && (
        <div
          className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4 animate-fade-in"
          onClick={(e) => { if (e.target === e.currentTarget) setShowArchivedChatsModal(false); }}
        >
          <div className="bg-surface border border-border rounded-2xl max-w-md w-full shadow-2xl overflow-hidden">
            {/* Header */}
            <div className="flex items-center justify-between px-5 py-4 border-b border-border bg-surface-2/40">
              <div className="flex items-center gap-2">
                <div className="w-7 h-7 rounded-lg bg-amber-500/10 border border-amber-500/20 flex items-center justify-center">
                  <Archive className="w-3.5 h-3.5 text-amber-400" />
                </div>
                <h3 className="font-bold text-sm text-foreground">
                  Archived Chats
                  {archivedChatsList.length > 0 && (
                    <span className="ml-2 bg-surface-3 text-foreground-2 text-[10px] font-bold px-1.5 py-0.5 rounded-full">
                      {archivedChatsList.length}
                    </span>
                  )}
                </h3>
              </div>
              <button
                onClick={() => setShowArchivedChatsModal(false)}
                className="p-1.5 rounded-lg text-foreground-3 hover:text-foreground hover:bg-surface-3 transition-colors"
              >
                <XCircle className="w-4 h-4" />
              </button>
            </div>
            {/* Body */}
            <div className="p-5 space-y-2 max-h-72 overflow-y-auto">
              {archivedChatsList.length === 0 ? (
                <div className="flex flex-col items-center gap-2 py-8">
                  <Archive className="w-8 h-8 text-foreground-3/40" />
                  <p className="text-xs text-foreground-3 italic">No archived conversations.</p>
                </div>
              ) : (
                archivedChatsList.map((c: any) => (
                  <div key={c.id} className="flex items-center justify-between p-3 rounded-xl bg-surface-2 border border-border hover:border-border-2 transition-colors">
                    <div className="flex items-center gap-2 min-w-0 flex-1 pr-2">
                      <FolderClosed className="w-3 h-3 text-foreground-3 flex-shrink-0" />
                      <span className="text-xs text-foreground font-medium truncate">{c.title || 'Untitled Chat'}</span>
                    </div>
                    <div className="flex items-center gap-1.5 flex-shrink-0">
                      <button
                        onClick={() => handleUnarchiveChat(c.id)}
                        className="inline-flex items-center gap-1 text-[11px] text-blue-400 hover:text-blue-300
                          font-semibold px-2.5 py-1 rounded-lg hover:bg-blue-950/20
                          border border-transparent hover:border-blue-900/30 transition-all"
                      >
                        <RotateCcw className="w-3 h-3" /> Unarchive
                      </button>
                      <button
                        onClick={() => handleDeleteArchivedChat(c.id)}
                        className="inline-flex items-center gap-1 text-[11px] text-rose-400 hover:text-rose-300
                          font-semibold px-2.5 py-1 rounded-lg hover:bg-rose-950/20
                          border border-transparent hover:border-rose-900/30 transition-all"
                      >
                        <Trash2 className="w-3 h-3" /> Delete
                      </button>
                    </div>
                  </div>
                ))
              )}
            </div>
            {/* Footer */}
            <div className="flex justify-end px-5 py-3 border-t border-border bg-surface-2/20">
              <button
                onClick={() => setShowArchivedChatsModal(false)}
                className="px-4 py-1.5 rounded-lg bg-surface-2 hover:bg-surface-3 border border-border
                  text-foreground text-xs font-semibold transition-all active:scale-[0.97]"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Delete All Chats Confirmation Modal — kept for internal use */}
    </div>
  );
}
