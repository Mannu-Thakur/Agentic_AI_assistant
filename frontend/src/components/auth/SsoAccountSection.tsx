import { useEffect, useState, useCallback } from 'react';
import {
  Building2,
  CheckCircle2,
  KeyRound,
  Loader2,
  Plus,
  RefreshCw,
  Shield,
  Trash2,
  XCircle,
} from 'lucide-react';
import { apiRequest } from '../../services/api';
import { useAuthStore } from '../../store/authStore';
import {
  adminCreateSSOProvider,
  adminDeleteSSOProvider,
  adminListSSOProviders,
  AdminSSOProvider,
  adminTestSSOProvider,
  adminUpdateSSOProvider,
  fetchMyIdentities,
  fetchPublicSSOProviders,
  PublicSSOProvider,
  SSOTestResult,
  UserIdentityItem,
} from '../../services/ssoApi';
import type { ToastType } from '../../hooks/useToast';

interface SsoAccountSectionProps {
  addToast: (message: string, type?: ToastType) => void;
}

export function SsoAccountSection({ addToast }: SsoAccountSectionProps) {
  const user = useAuthStore((s) => s.user);
  const isAdmin = user?.role === 'admin';

  const [identities, setIdentities] = useState<UserIdentityItem[]>([]);
  const [publicProviders, setPublicProviders] = useState<PublicSSOProvider[]>([]);
  const [adminProviders, setAdminProviders] = useState<AdminSSOProvider[]>([]);
  const [loading, setLoading] = useState<boolean>(true);

  const [showForm, setShowForm] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, SSOTestResult>>({});

  // Create form state
  const [slug, setSlug] = useState('keycloak');
  const [displayName, setDisplayName] = useState('Enterprise SSO');
  const [issuerUrl, setIssuerUrl] = useState('');
  const [clientId, setClientId] = useState('');
  const [clientSecret, setClientSecret] = useState('');
  const [emailDomains, setEmailDomains] = useState('');
  const [roleClaim, setRoleClaim] = useState('groups');
  const [adminGroups, setAdminGroups] = useState('admin,admins');
  const [modGroups, setModGroups] = useState('moderator,moderators');
  const [jitProvisioning, setJitProvisioning] = useState(true);
  const [validateDiscovery, setValidateDiscovery] = useState(true);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [freshUser, idList, pubList] = await Promise.all([
        apiRequest<any>('/auth/me').catch(() => null),
        fetchMyIdentities().catch(() => []),
        fetchPublicSSOProviders().catch(() => []),
      ]);
      if (freshUser && freshUser.id) {
        useAuthStore.getState().updateUser(freshUser);
      }
      setIdentities(idList);
      setPublicProviders(pubList);
      const effectiveIsAdmin = (freshUser?.role || useAuthStore.getState().user?.role) === 'admin';
      if (effectiveIsAdmin) {
        const admList = await adminListSSOProviders().catch(() => []);
        setAdminProviders(admList);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    try {
      const roleMapping: Record<string, 'user' | 'moderator' | 'admin'> = {};
      adminGroups
        .split(',')
        .map((g) => g.trim())
        .filter(Boolean)
        .forEach((g) => {
          roleMapping[g] = 'admin';
        });
      modGroups
        .split(',')
        .map((g) => g.trim())
        .filter(Boolean)
        .forEach((g) => {
          if (!roleMapping[g]) roleMapping[g] = 'moderator';
        });

      await adminCreateSSOProvider({
        slug: slug.trim().toLowerCase(),
        display_name: displayName.trim(),
        issuer_url: issuerUrl.trim(),
        client_id: clientId.trim(),
        client_secret: clientSecret.trim() || undefined,
        email_domains: emailDomains
          .split(',')
          .map((d) => d.trim().toLowerCase())
          .filter(Boolean),
        role_claim: roleClaim.trim() || 'groups',
        role_mapping: roleMapping,
        jit_provisioning: jitProvisioning,
        is_enabled: true,
        validate_discovery: validateDiscovery,
      });

      addToast(`OIDC provider "${displayName.trim()}" added.`, 'success');
      setShowForm(false);
      setIssuerUrl('');
      setClientId('');
      setClientSecret('');
      setEmailDomains('');
      await loadData();
    } catch (err: any) {
      addToast(err.message || 'Failed to add OIDC provider.', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async (id: string) => {
    setTestingId(id);
    try {
      const res = await adminTestSSOProvider(id);
      setTestResults((prev) => ({ ...prev, [id]: res }));
      if (res.ok) {
        addToast(
          `Discovery OK (${res.jwks_key_count} JWKS key${res.jwks_key_count === 1 ? '' : 's'}).`,
          'success'
        );
      } else {
        addToast(res.error || 'Discovery test failed.', 'error');
      }
    } catch (err: any) {
      addToast(err.message || 'Failed to test OIDC provider.', 'error');
    } finally {
      setTestingId(null);
    }
  };

  const handleToggleEnabled = async (prov: AdminSSOProvider) => {
    if (prov.source === 'env') return;
    try {
      await adminUpdateSSOProvider(prov.id, { is_enabled: !prov.is_enabled });
      addToast(
        `${prov.display_name} ${!prov.is_enabled ? 'enabled' : 'disabled'}.`,
        'info'
      );
      await loadData();
    } catch (err: any) {
      addToast(err.message || 'Failed to update provider.', 'error');
    }
  };

  const handleDelete = async (prov: AdminSSOProvider) => {
    if (prov.source === 'env') return;
    try {
      await adminDeleteSSOProvider(prov.id);
      addToast(`Deleted SSO provider "${prov.display_name}".`, 'success');
      await loadData();
    } catch (err: any) {
      addToast(err.message || 'Failed to delete provider.', 'error');
    }
  };

  return (
    <div className="rounded-2xl border border-border/80 bg-surface/90 shadow-sm overflow-visible">
      <div className="settings-card-header px-6 py-4 bg-surface-2/40 border-b border-border/60 rounded-t-2xl flex items-center justify-between">
        <div className="flex items-center gap-2">
          <KeyRound className="w-3.5 h-3.5 text-blue-400" />
          <h3 className="text-[11px] font-bold uppercase tracking-wider text-foreground-3">
            OpenID Connect (OIDC) &amp; Enterprise SSO
          </h3>
        </div>
        <span className="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-surface-3 border border-border text-foreground-2 capitalize">
          Role: {user?.role || 'user'}
        </span>
      </div>

      <div className="px-6 py-4 space-y-5">
        {/* Linked Federated Identities */}
        <div>
          <div className="flex items-center justify-between mb-2">
            <div>
              <p className="text-sm font-semibold text-foreground">Linked SSO Identities</p>
              <p className="text-xs text-foreground-3">
                External OIDC subjects bound to your account via verified ID tokens.
              </p>
            </div>
          </div>

          {loading ? (
            <div className="flex items-center gap-2 text-xs text-foreground-3 py-2">
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
              <span>Loading linked identities...</span>
            </div>
          ) : identities.length === 0 ? (
            <div className="text-xs text-foreground-3 bg-surface-2/40 border border-border/50 rounded-xl px-3.5 py-2.5">
              No federated OIDC identities linked yet. Signing in via an Enterprise SSO provider
              automatically links your verified <code className="text-[11px]">(issuer, sub)</code> pair.
            </div>
          ) : (
            <div className="space-y-2">
              {identities.map((ident) => (
                <div
                  key={ident.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border/60 bg-surface-2/40 px-3.5 py-2.5 text-xs"
                >
                  <div className="space-y-0.5 min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-foreground capitalize">
                        {ident.provider_slug}
                      </span>
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
                        OIDC Verified
                      </span>
                    </div>
                    <p className="text-[11px] text-foreground-3 truncate">
                      Issuer: <span className="font-mono">{ident.issuer}</span> · Subject:{' '}
                      <span className="font-mono">{ident.subject}</span>
                    </p>
                  </div>
                  {ident.email_at_idp && (
                    <span className="text-[11px] text-foreground-2 font-mono">
                      {ident.email_at_idp}
                    </span>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Non-admin visibility of enabled SSO providers */}
        {!isAdmin && (
          <div className="border-t border-border/50 pt-4">
            <p className="text-sm font-semibold text-foreground mb-1">Organization SSO Providers</p>
            {publicProviders.length === 0 ? (
              <p className="text-xs text-foreground-3">
                No Enterprise OIDC providers configured. Administrators can configure OIDC providers
                here or via <code className="text-[11px]">OIDC_ISSUER_URL</code> in <code className="text-[11px]">.env</code>.
              </p>
            ) : (
              <div className="flex flex-wrap gap-2 mt-2">
                {publicProviders.map((p) => (
                  <div
                    key={p.slug}
                    className="inline-flex items-center gap-2 px-3 py-1.5 rounded-xl border border-border bg-surface-2/60 text-xs text-foreground-2"
                  >
                    <Building2 className="w-3.5 h-3.5 text-blue-400" />
                    <span className="font-semibold">{p.display_name}</span>
                    {p.email_domains.length > 0 && (
                      <span className="text-[11px] text-foreground-3">
                        ({p.email_domains.join(', ')})
                      </span>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Admin OIDC Provider Configuration */}
        {isAdmin && (
          <div className="border-t border-border/50 pt-4 space-y-3">
            <div className="flex items-center justify-between gap-4">
              <div>
                <p className="text-sm font-semibold text-foreground flex items-center gap-1.5">
                  <Shield className="w-3.5 h-3.5 text-emerald-400" />
                  <span>Configured OIDC Identity Providers</span>
                </p>
                <p className="text-xs text-foreground-3">
                  Supports Keycloak, Okta, Auth0, Microsoft Entra ID, and Google Workspace with PKCE (S256) &amp; JWKS verification.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setShowForm((v) => !v)}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold transition-colors flex-shrink-0"
              >
                <Plus className="w-3.5 h-3.5" />
                <span>{showForm ? 'Close' : 'Add OIDC Provider'}</span>
              </button>
            </div>

            {showForm && (
              <form
                onSubmit={handleCreate}
                className="rounded-xl border border-border bg-surface-2/50 p-4 space-y-3 text-xs"
              >
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block font-semibold text-foreground-2 mb-1">Provider Slug</label>
                    <input
                      type="text"
                      value={slug}
                      onChange={(e) => setSlug(e.target.value)}
                      placeholder="e.g. keycloak or acme-okta"
                      required
                      className="w-full px-3 py-2 rounded-lg bg-background border border-border text-foreground focus:outline-none focus:border-blue-500"
                    />
                  </div>
                  <div>
                    <label className="block font-semibold text-foreground-2 mb-1">Display Name</label>
                    <input
                      type="text"
                      value={displayName}
                      onChange={(e) => setDisplayName(e.target.value)}
                      placeholder="Acme Corp Okta"
                      required
                      className="w-full px-3 py-2 rounded-lg bg-background border border-border text-foreground focus:outline-none focus:border-blue-500"
                    />
                  </div>
                </div>

                <div>
                  <label className="block font-semibold text-foreground-2 mb-1">
                    OIDC Issuer URL (used for .well-known/openid-configuration)
                  </label>
                  <input
                    type="url"
                    value={issuerUrl}
                    onChange={(e) => setIssuerUrl(e.target.value)}
                    placeholder="http://localhost:8080/realms/openchat"
                    required
                    className="w-full px-3 py-2 rounded-lg bg-background border border-border text-foreground focus:outline-none focus:border-blue-500"
                  />
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block font-semibold text-foreground-2 mb-1">Client ID</label>
                    <input
                      type="text"
                      value={clientId}
                      onChange={(e) => setClientId(e.target.value)}
                      placeholder="openchat-web"
                      required
                      className="w-full px-3 py-2 rounded-lg bg-background border border-border text-foreground focus:outline-none focus:border-blue-500"
                    />
                  </div>
                  <div>
                    <label className="block font-semibold text-foreground-2 mb-1">
                      Client Secret (optional for public PKCE)
                    </label>
                    <input
                      type="password"
                      value={clientSecret}
                      onChange={(e) => setClientSecret(e.target.value)}
                      placeholder="Encrypted at rest via Fernet"
                      className="w-full px-3 py-2 rounded-lg bg-background border border-border text-foreground focus:outline-none focus:border-blue-500"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block font-semibold text-foreground-2 mb-1">
                      SSO Email Domains (comma-separated)
                    </label>
                    <input
                      type="text"
                      value={emailDomains}
                      onChange={(e) => setEmailDomains(e.target.value)}
                      placeholder="acme.com, acme.io"
                      className="w-full px-3 py-2 rounded-lg bg-background border border-border text-foreground focus:outline-none focus:border-blue-500"
                    />
                  </div>
                  <div>
                    <label className="block font-semibold text-foreground-2 mb-1">
                      Role / Groups Claim Path
                    </label>
                    <input
                      type="text"
                      value={roleClaim}
                      onChange={(e) => setRoleClaim(e.target.value)}
                      placeholder="groups or realm_access.roles"
                      className="w-full px-3 py-2 rounded-lg bg-background border border-border text-foreground focus:outline-none focus:border-blue-500"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block font-semibold text-foreground-2 mb-1">
                      Admin Groups (mapped to admin)
                    </label>
                    <input
                      type="text"
                      value={adminGroups}
                      onChange={(e) => setAdminGroups(e.target.value)}
                      className="w-full px-3 py-2 rounded-lg bg-background border border-border text-foreground focus:outline-none focus:border-blue-500"
                    />
                  </div>
                  <div>
                    <label className="block font-semibold text-foreground-2 mb-1">
                      Moderator Groups (mapped to moderator)
                    </label>
                    <input
                      type="text"
                      value={modGroups}
                      onChange={(e) => setModGroups(e.target.value)}
                      className="w-full px-3 py-2 rounded-lg bg-background border border-border text-foreground focus:outline-none focus:border-blue-500"
                    />
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-4 pt-1">
                  <label className="flex items-center gap-2 cursor-pointer text-foreground-2">
                    <input
                      type="checkbox"
                      checked={jitProvisioning}
                      onChange={(e) => setJitProvisioning(e.target.checked)}
                    />
                    <span>Auto-provision users (JIT)</span>
                  </label>
                  <label className="flex items-center gap-2 cursor-pointer text-foreground-2">
                    <input
                      type="checkbox"
                      checked={validateDiscovery}
                      onChange={(e) => setValidateDiscovery(e.target.checked)}
                    />
                    <span>Verify OIDC discovery on save</span>
                  </label>
                </div>

                <p className="text-[11px] text-foreground-3">
                  Callback URL to register in your IdP:{' '}
                  <code className="bg-background px-1.5 py-0.5 rounded border border-border">
                    {window.location.origin}/auth/oidc/{(slug || 'sso').trim().toLowerCase()}/callback
                  </code>
                </p>

                <div className="flex justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setShowForm(false)}
                    className="px-3 py-1.5 rounded-lg border border-border text-foreground-2 hover:bg-surface-3"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    disabled={saving}
                    className="flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold disabled:opacity-50"
                  >
                    {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                    <span>Save OIDC Provider</span>
                  </button>
                </div>
              </form>
            )}

            {adminProviders.length === 0 ? (
              <p className="text-xs text-foreground-3 py-1">
                No OIDC providers registered yet. Add one above or configure <code className="text-[11px]">OIDC_ISSUER_URL</code> in <code className="text-[11px]">.env</code>.
              </p>
            ) : (
              <div className="space-y-2.5">
                {adminProviders.map((prov) => {
                  const testRes = testResults[prov.id];
                  return (
                    <div
                      key={prov.id}
                      className="rounded-xl border border-border/70 bg-surface-2/40 p-3.5 text-xs space-y-2"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="space-y-0.5 min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="font-semibold text-foreground">{prov.display_name}</span>
                            <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-surface-3 text-foreground-2">
                              {prov.slug}
                            </span>
                            <span
                              className={`text-[10px] px-1.5 py-0.5 rounded border ${
                                prov.is_enabled
                                  ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20'
                                  : 'bg-amber-500/10 text-amber-400 border-amber-500/20'
                              }`}
                            >
                              {prov.is_enabled ? 'Enabled' : 'Disabled'}
                            </span>
                            {prov.source === 'env' && (
                              <span className="text-[10px] px-1.5 py-0.5 rounded bg-blue-500/10 text-blue-400 border border-blue-500/20">
                                .env
                              </span>
                            )}
                          </div>
                          <p className="text-[11px] text-foreground-3 truncate">
                            Issuer: <span className="font-mono">{prov.issuer_url}</span> · Client ID:{' '}
                            <span className="font-mono">{prov.client_id}</span>
                          </p>
                          {prov.email_domains.length > 0 && (
                            <p className="text-[11px] text-foreground-3">
                              Domains: {prov.email_domains.join(', ')}
                            </p>
                          )}
                        </div>

                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => handleTest(prov.id)}
                            disabled={testingId === prov.id}
                            className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-border bg-background hover:bg-surface-3 text-foreground-2 font-semibold"
                          >
                            {testingId === prov.id ? (
                              <Loader2 className="w-3 h-3 animate-spin" />
                            ) : (
                              <RefreshCw className="w-3 h-3" />
                            )}
                            <span>Test OIDC</span>
                          </button>

                          {prov.source === 'database' && (
                            <>
                              <button
                                type="button"
                                onClick={() => handleToggleEnabled(prov)}
                                className="px-2.5 py-1.5 rounded-lg border border-border bg-background hover:bg-surface-3 text-foreground-2 font-semibold"
                              >
                                {prov.is_enabled ? 'Disable' : 'Enable'}
                              </button>
                              <button
                                type="button"
                                onClick={() => handleDelete(prov)}
                                title="Delete provider"
                                className="p-1.5 rounded-lg border border-rose-900/30 bg-rose-950/10 hover:bg-rose-950/30 text-rose-400"
                              >
                                <Trash2 className="w-3.5 h-3.5" />
                              </button>
                            </>
                          )}
                        </div>
                      </div>

                      {testRes && (
                        <div
                          className={`rounded-lg px-3 py-2 text-[11px] flex items-start gap-2 ${
                            testRes.ok
                              ? 'bg-emerald-500/10 border border-emerald-500/20 text-emerald-300'
                              : 'bg-rose-500/10 border border-rose-500/20 text-rose-300'
                          }`}
                        >
                          {testRes.ok ? (
                            <CheckCircle2 className="w-3.5 h-3.5 mt-0.5 flex-shrink-0" />
                          ) : (
                            <XCircle className="w-3.5 h-3.5 mt-0.5 flex-shrink-0" />
                          )}
                          <div>
                            {testRes.ok ? (
                              <span>
                                Discovery verified · {testRes.jwks_key_count} JWKS keys · Algs:{' '}
                                {testRes.supported_algorithms.join(', ') || 'RS256'}
                                {testRes.end_session_endpoint ? ' · Single Logout supported' : ''}
                              </span>
                            ) : (
                              <span>{testRes.error}</span>
                            )}
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
