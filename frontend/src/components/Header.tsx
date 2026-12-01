import type {
  BrandProfile,
  EnvironmentSummary,
  Locale,
  ThemeMode,
  UserProfile,
} from "../types";
import { t } from "../i18n";

interface HeaderProps {
  locale: Locale;
  onLocaleChange: (next: Locale) => void;
  themeMode: ThemeMode;
  onThemeChange: (next: ThemeMode) => void;
  brand: BrandProfile | null;
  user: UserProfile | null;
  environments: EnvironmentSummary[];
  selectedEnv: string;
  onEnvChange: (next: string) => void;
  onSignOut: () => void;
}

export function Header({
  locale,
  onLocaleChange,
  themeMode,
  onThemeChange,
  brand,
  user,
  environments,
  selectedEnv,
  onEnvChange,
  onSignOut,
}: HeaderProps) {
  const logoSrc = brand?.logo_url || "/logo-mark.svg";
  const logoAlt =
    locale === "fr"
      ? brand?.logo_alt_fr || t(locale, "app.title")
      : brand?.logo_alt_en || t(locale, "app.title");

  return (
    <>
      <header className="console-header">
        <div className="console-header-inner">
          <div className="brand-lockup">
            <img
              src={logoSrc}
              alt={logoAlt}
              className="brand-logo"
              onError={(e) => {
                (e.currentTarget as HTMLImageElement).src = "/logo-mark.svg";
              }}
            />
            <div>
              <p className="eyebrow">{brand?.company_name || t(locale, "app.eyebrow")}</p>
              <h1 className="console-title">{t(locale, "app.title")}</h1>
            </div>
          </div>

          <div className="header-controls">
            {user && (
              <div className="control-group">
                <label htmlFor="env-select" className="control-label">
                  {t(locale, "app.environment_label")}
                </label>
                <select
                  id="env-select"
                  className="select-input"
                  value={selectedEnv}
                  onChange={(e) => onEnvChange(e.target.value)}
                >
                  {environments.length > 0 ? (
                    environments.map((env) => (
                      <option key={env.name} value={env.name}>
                        {locale === "fr" ? env.label_fr : env.label_en} ({env.name})
                      </option>
                    ))
                  ) : (
                    <option value={selectedEnv}>{selectedEnv}</option>
                  )}
                </select>
              </div>
            )}

            {user && (
              <span className="badge badge-info" data-testid="role-badge">
                {t(locale, "app.role_badge_prefix")}: {t(locale, `roles.${user.primary_role}`)}
              </span>
            )}

            <div className="control-group">
              <label htmlFor="theme-select" className="control-label">
                {t(locale, "app.theme_label")}
              </label>
              <select
                id="theme-select"
                className="select-input"
                value={themeMode}
                onChange={(e) => onThemeChange(e.target.value as ThemeMode)}
              >
                <option value="system">{t(locale, "app.theme_system")}</option>
                <option value="light">{t(locale, "app.theme_light")}</option>
                <option value="dark">{t(locale, "app.theme_dark")}</option>
              </select>
            </div>

            <div className="control-group" role="group" aria-label={t(locale, "app.language_label")}>
              <button
                type="button"
                className={`btn ${locale === "en" ? "btn-primary" : ""}`}
                aria-pressed={locale === "en"}
                onClick={() => onLocaleChange("en")}
              >
                EN
              </button>
              <button
                type="button"
                className={`btn ${locale === "fr" ? "btn-primary" : ""}`}
                aria-pressed={locale === "fr"}
                onClick={() => onLocaleChange("fr")}
              >
                FR
              </button>
            </div>

            {user && (
              <button
                type="button"
                className="btn"
                data-testid="sign-out-btn"
                onClick={onSignOut}
              >
                {t(locale, "app.sign_out")}
              </button>
            )}
          </div>
        </div>
      </header>
      {user && selectedEnv === "production" && (
        <div className="prod-banner" role="alert">
          {t(locale, "app.production_warning")}
        </div>
      )}
    </>
  );
}
