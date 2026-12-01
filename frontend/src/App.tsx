import { useCallback, useEffect, useState } from "react";
import type {
  BrandProfile,
  ConsoleTab,
  EnvironmentSummary,
  Locale,
  MockPersona,
  OverviewResponse,
  ThemeMode,
  UserProfile,
} from "./types";
import { api } from "./api";
import { t } from "./i18n";
import { applyBrandAndTheme } from "./theme";
import { Header } from "./components/Header";
import { SignInView } from "./components/SignInView";
import { OverviewPanel } from "./components/OverviewPanel";
import { OperationsPanel } from "./components/OperationsPanel";
import { BrandingStudio } from "./components/BrandingStudio";
import { GovernancePanel } from "./components/GovernancePanel";
import { AuditPanel } from "./components/AuditPanel";

function readStoredLocale(): Locale {
  try {
    const saved = localStorage.getItem("ac_locale");
    if (saved === "en" || saved === "fr") return saved;
  } catch {
    // ignore
  }
  return "en";
}

function readStoredTheme(): ThemeMode {
  try {
    const saved = localStorage.getItem("ac_theme_mode");
    if (saved === "system" || saved === "light" || saved === "dark") return saved;
  } catch {
    // ignore
  }
  return "system";
}

export function App() {
  const [locale, setLocale] = useState<Locale>(readStoredLocale);
  const [themeMode, setThemeMode] = useState<ThemeMode>(readStoredTheme);
  const [loading, setLoading] = useState(true);
  const [user, setUser] = useState<UserProfile | null>(null);
  const [mockAuthEnabled, setMockAuthEnabled] = useState(false);
  const [entraConfigured, setEntraConfigured] = useState(false);
  const [personas, setPersonas] = useState<MockPersona[]>([]);
  const [authError, setAuthError] = useState<string | null>(null);

  const [environments, setEnvironments] = useState<EnvironmentSummary[]>([]);
  const [selectedEnv, setSelectedEnv] = useState("development");
  const [activeTab, setActiveTab] = useState<ConsoleTab>("overview");
  const [brand, setBrand] = useState<BrandProfile | null>(null);

  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(false);
  const [overviewError, setOverviewError] = useState<string | null>(null);

  const handleLocaleChange = (next: Locale) => {
    setLocale(next);
    document.documentElement.lang = next;
    try {
      localStorage.setItem("ac_locale", next);
    } catch {
      // ignore
    }
  };

  const handleThemeChange = (next: ThemeMode) => {
    setThemeMode(next);
    try {
      localStorage.setItem("ac_theme_mode", next);
    } catch {
      // ignore
    }
    applyBrandAndTheme(brand, next);
  };

  const loadBrand = useCallback(
    async (envName: string) => {
      try {
        const active = await api.getActiveBrand(envName);
        setBrand(active);
        applyBrandAndTheme(active, themeMode);
      } catch {
        applyBrandAndTheme(null, themeMode);
      }
    },
    [themeMode]
  );

  const loadOverview = useCallback(async (envName: string) => {
    setOverviewLoading(true);
    setOverviewError(null);
    try {
      const data = await api.getOverview(envName);
      setOverview(data);
    } catch (err) {
      setOverviewError(
        err instanceof Error ? err.message : t(locale, "overview.load_error")
      );
    } finally {
      setOverviewLoading(false);
    }
  }, [locale]);

  const bootstrapSession = useCallback(async () => {
    setLoading(true);
    try {
      const status = await api.getSessionStatus();
      setMockAuthEnabled(status.mock_auth_enabled);
      setEntraConfigured(status.entra_configured);
      setUser(status.user);
      if (status.mock_auth_enabled && !status.user) {
        const pList = await api.getMockPersonas();
        setPersonas(pList);
      }
      if (status.user) {
        const envs = await api.listEnvironments();
        setEnvironments(envs);
        const initialEnv = envs[0]?.name || "development";
        setSelectedEnv(initialEnv);
      }
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    document.documentElement.lang = locale;
    bootstrapSession();
  }, [bootstrapSession]);

  useEffect(() => {
    loadBrand(selectedEnv);
    if (user) {
      loadOverview(selectedEnv);
    }
  }, [selectedEnv, user, loadBrand, loadOverview]);

  useEffect(() => {
    applyBrandAndTheme(brand, themeMode);
  }, [brand, themeMode]);

  const handleMockLogin = async (personaId: string) => {
    setAuthError(null);
    try {
      const loggedUser = await api.mockLogin(personaId);
      setUser(loggedUser);
      const envs = await api.listEnvironments();
      setEnvironments(envs);
      const initialEnv = envs[0]?.name || "development";
      setSelectedEnv(initialEnv);
    } catch {
      setAuthError(t(locale, "auth.sign_in_error"));
    }
  };

  const handleSignOut = async () => {
    try {
      await api.logout();
    } catch {
      // clear client state regardless
    }
    setUser(null);
    setOverview(null);
    setActiveTab("overview");
    if (mockAuthEnabled) {
      try {
        setPersonas(await api.getMockPersonas());
      } catch {
        setPersonas([]);
      }
    }
  };

  const currentEnvSummary = environments.find((e) => e.name === selectedEnv);
  const canOperate = Boolean(currentEnvSummary?.can_operate);
  const canAdminBrand = Boolean(currentEnvSummary?.can_admin_brand);
  const canApproveAccess = Boolean(currentEnvSummary?.can_approve_access);

  const tabs: { id: ConsoleTab; labelKey: string }[] = [
    { id: "overview", labelKey: "nav.overview" },
    { id: "operations", labelKey: "nav.operations" },
    { id: "branding", labelKey: "nav.branding" },
    { id: "governance", labelKey: "nav.governance" },
    { id: "audit", labelKey: "nav.audit" },
  ];

  return (
    <div className="console-shell">
      <a href="#main-content" className="skip-link">
        {t(locale, "app.skip_to_main")}
      </a>

      <Header
        locale={locale}
        onLocaleChange={handleLocaleChange}
        themeMode={themeMode}
        onThemeChange={handleThemeChange}
        brand={brand}
        user={user}
        environments={environments}
        selectedEnv={selectedEnv}
        onEnvChange={setSelectedEnv}
        onSignOut={handleSignOut}
      />

      {user && (
        <nav className="console-nav" aria-label={t(locale, "nav.tablist_label")}>
          <div className="console-nav-inner" role="tablist">
            {tabs.map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                id={`tab-${tab.id}`}
                aria-selected={activeTab === tab.id}
                className="nav-tab"
                onClick={() => setActiveTab(tab.id)}
              >
                {t(locale, tab.labelKey)}
              </button>
            ))}
          </div>
        </nav>
      )}

      <main id="main-content" className="console-main" tabIndex={-1}>
        {loading ? (
          <p className="notice-box">{t(locale, "app.loading")}</p>
        ) : !user ? (
          <SignInView
            locale={locale}
            mockAuthEnabled={mockAuthEnabled}
            entraConfigured={entraConfigured}
            personas={personas}
            authError={authError}
            onMockLogin={handleMockLogin}
          />
        ) : (
          <>
            {activeTab === "overview" && (
              <OverviewPanel
                locale={locale}
                selectedEnv={selectedEnv}
                overview={overview}
                loading={overviewLoading}
                error={overviewError}
                onRefresh={() => loadOverview(selectedEnv)}
              />
            )}
            {activeTab === "operations" && (
              <OperationsPanel
                locale={locale}
                selectedEnv={selectedEnv}
                user={user}
                canOperate={canOperate}
              />
            )}
            {activeTab === "branding" && (
              <BrandingStudio
                locale={locale}
                selectedEnv={selectedEnv}
                user={user}
                canAdminBrand={canAdminBrand}
                activeBrand={brand}
                onBrandUpdated={() => loadBrand(selectedEnv)}
              />
            )}
            {activeTab === "governance" && (
              <GovernancePanel
                locale={locale}
                selectedEnv={selectedEnv}
                user={user}
                canApproveAccess={canApproveAccess}
              />
            )}
            {activeTab === "audit" && (
              <AuditPanel locale={locale} selectedEnv={selectedEnv} />
            )}
          </>
        )}
      </main>
    </div>
  );
}
