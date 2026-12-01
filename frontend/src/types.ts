export type Locale = "en" | "fr";
export type ThemeMode = "system" | "light" | "dark";
export type ConsoleTab = "overview" | "operations" | "branding" | "governance" | "audit";
export type ConsoleRole =
  | "operations_viewer"
  | "service_operator"
  | "brand_administrator"
  | "access_approver"
  | "admin";

export interface UserProfile {
  oid: string;
  email: string;
  name: string;
  roles: ConsoleRole[];
  primary_role: ConsoleRole;
  groups: string[];
  allowed_environments: string[];
  csrf_token?: string | null;
  auth_mode: string;
}

export interface MockPersona {
  id: string;
  token: string;
  label_en: string;
  label_fr: string;
  name: string;
  email: string;
  roles: ConsoleRole[];
  description_en: string;
  description_fr: string;
}

export interface SessionStatus {
  authenticated: boolean;
  mock_auth_enabled: boolean;
  environment: string;
  entra_configured: boolean;
  user: UserProfile | null;
}

export interface EnvironmentSummary {
  name: string;
  label_en: string;
  label_fr: string;
  allowed_roles: string[];
  caller_roles: string[];
  can_view: boolean;
  can_operate: boolean;
  can_admin_brand: boolean;
  can_approve_access: boolean;
  diagnostics_links: Record<string, string>;
}

export interface ServiceStatusPanel {
  service: string;
  environment: string;
  status: "healthy" | "degraded" | "unavailable";
  version: string;
  git_sha: string;
  checked_at: string;
  last_successful_at?: string | null;
  last_successful_sync_at?: string | null;
  last_failure?: string | null;
  stale: boolean;
  metrics: Record<string, unknown>;
  diagnostics_url?: string | null;
  http_status?: number | null;
}

export interface OverviewResponse {
  environment: string;
  overall_status: "healthy" | "degraded" | "unavailable";
  checked_at: string;
  correlation_id: string;
  services: ServiceStatusPanel[];
}

export interface AuditEvent {
  event_id: string;
  correlation_id: string;
  service: string;
  environment: string;
  actor_email: string;
  actor_role: string;
  action: string;
  resource: string;
  outcome: string;
  created_at: string;
  details: Record<string, unknown>;
}

export interface AuditQueryResponse {
  environment: string;
  correlation_id: string;
  total: number;
  events: AuditEvent[];
  unavailable_services: string[];
}

export interface ActionDispatchResult {
  correlation_id: string;
  environment: string;
  service: string;
  action: string;
  outcome: string;
  status_code: number;
  idempotent_replay: boolean;
  downstream_result: unknown;
}

export interface BrandProfile {
  version: number;
  company_name: string;
  logo_url: string;
  logo_alt_en: string;
  logo_alt_fr: string;
  default_theme_mode: ThemeMode;
  light_tokens: Record<string, string>;
  dark_tokens: Record<string, string>;
  published_by?: string;
  published_at?: string;
  source?: string;
}
