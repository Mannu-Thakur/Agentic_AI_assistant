import { apiRequest } from './api';
import { useAuthStore } from '../store/authStore';

export interface PublicSSOProvider {
  slug: string;
  display_name: string;
  email_domains: string[];
  source: 'database' | 'env';
}

export interface SSODiscoverResponse {
  found: boolean;
  provider?: PublicSSOProvider | null;
  login_hint?: string | null;
}

export interface AdminSSOProvider {
  id: string;
  slug: string;
  display_name: string;
  issuer_url: string;
  client_id: string;
  has_client_secret: boolean;
  scopes: string;
  email_domains: string[];
  role_claim: string;
  role_mapping: Record<string, string>;
  jit_provisioning: boolean;
  is_enabled: boolean;
  source: 'database' | 'env';
  created_at?: string | null;
  updated_at?: string | null;
}

export interface CreateSSOProviderPayload {
  slug: string;
  display_name: string;
  issuer_url: string;
  client_id: string;
  client_secret?: string;
  scopes?: string;
  email_domains?: string[];
  role_claim?: string;
  role_mapping?: Record<string, 'user' | 'moderator' | 'admin'>;
  jit_provisioning?: boolean;
  is_enabled?: boolean;
  validate_discovery?: boolean;
}

export interface SSOTestResult {
  ok: boolean;
  issuer: string;
  authorization_endpoint?: string | null;
  token_endpoint?: string | null;
  jwks_uri?: string | null;
  end_session_endpoint?: string | null;
  jwks_key_count: number;
  supported_algorithms: string[];
  error?: string | null;
}

export interface UserIdentityItem {
  id: string;
  provider_slug: string;
  issuer: string;
  subject: string;
  email_at_idp?: string | null;
  last_login_at?: string | null;
  created_at?: string | null;
}

export async function fetchPublicSSOProviders(): Promise<PublicSSOProvider[]> {
  return apiRequest<PublicSSOProvider[]>('/auth/sso/providers');
}

export async function discoverSSOByEmail(email: string): Promise<SSODiscoverResponse> {
  return apiRequest<SSODiscoverResponse>('/auth/sso/discover', {
    method: 'POST',
    json: { email },
  });
}

export async function startOIDCLogin(
  providerSlug: string,
  redirectUri: string,
  loginHint?: string
): Promise<{ url: string; provider: string; display_name: string }> {
  const params = new URLSearchParams({ redirect_uri: redirectUri });
  if (loginHint) {
    params.set('login_hint', loginHint);
  }
  return apiRequest(`/auth/oidc/${encodeURIComponent(providerSlug)}/login?${params.toString()}`);
}

export async function fetchMyIdentities(): Promise<UserIdentityItem[]> {
  return apiRequest<UserIdentityItem[]>('/auth/me/identities');
}

export async function adminListSSOProviders(): Promise<AdminSSOProvider[]> {
  return apiRequest<AdminSSOProvider[]>('/admin/sso/providers');
}

export async function adminCreateSSOProvider(
  payload: CreateSSOProviderPayload
): Promise<AdminSSOProvider> {
  return apiRequest<AdminSSOProvider>('/admin/sso/providers', {
    method: 'POST',
    json: payload,
  });
}

export async function adminUpdateSSOProvider(
  providerId: string,
  payload: Partial<CreateSSOProviderPayload> & { clear_client_secret?: boolean }
): Promise<AdminSSOProvider> {
  return apiRequest<AdminSSOProvider>(`/admin/sso/providers/${encodeURIComponent(providerId)}`, {
    method: 'PATCH',
    json: payload,
  });
}

export async function adminDeleteSSOProvider(providerId: string): Promise<void> {
  await apiRequest(`/admin/sso/providers/${encodeURIComponent(providerId)}`, {
    method: 'DELETE',
  });
}

export async function adminTestSSOProvider(providerId: string): Promise<SSOTestResult> {
  return apiRequest<SSOTestResult>(`/admin/sso/providers/${encodeURIComponent(providerId)}/test`, {
    method: 'POST',
  });
}

/**
 * Logs out cleanly: revokes backend tokens, clears local authStore, and
 * follows the OIDC RP-Initiated Single Logout URL if the session came from SSO.
 */
export async function performLogout(navigate: (to: string) => void): Promise<void> {
  let idpLogoutUrl: string | null = null;
  try {
    const postLogoutRedirect = `${window.location.origin}/login`;
    const res = await apiRequest<{ detail: string; idp_logout_url?: string | null }>(
      `/auth/logout?post_logout_redirect_uri=${encodeURIComponent(postLogoutRedirect)}`,
      { method: 'POST', _skipRefresh: true }
    );
    if (res?.idp_logout_url && /^https?:\/\//i.test(res.idp_logout_url)) {
      idpLogoutUrl = res.idp_logout_url;
    }
  } catch {
    // Best-effort backend revocation; always clear local session regardless.
  }

  useAuthStore.getState().logout();

  if (idpLogoutUrl) {
    window.location.href = idpLogoutUrl;
    return;
  }
  navigate('/login');
}
