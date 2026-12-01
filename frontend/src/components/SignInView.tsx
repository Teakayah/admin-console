import type { Locale, MockPersona } from "../types";
import { t } from "../i18n";

interface SignInViewProps {
  locale: Locale;
  mockAuthEnabled: boolean;
  entraConfigured: boolean;
  personas: MockPersona[];
  authError: string | null;
  onMockLogin: (personaId: string) => void;
}

export function SignInView({
  locale,
  mockAuthEnabled,
  entraConfigured,
  personas,
  authError,
  onMockLogin,
}: SignInViewProps) {
  return (
    <section className="signin-wrap" aria-labelledby="signin-headline">
      <p className="eyebrow">{t(locale, "auth.eyebrow")}</p>
      <h2 id="signin-headline" className="section-title">
        {t(locale, "auth.headline")}
      </h2>
      <p className="section-subtitle">{t(locale, "auth.subcopy")}</p>

      {authError && (
        <div className="notice-box notice-error" role="alert" style={{ marginTop: 16 }}>
          {authError}
        </div>
      )}

      <div style={{ marginTop: 20 }}>
        {entraConfigured ? (
          <a href="/api/v1/auth/login" className="btn btn-primary">
            {t(locale, "auth.sign_in_entra")}
          </a>
        ) : (
          <p className="notice-box">{t(locale, "auth.entra_unconfigured")}</p>
        )}
      </div>

      {mockAuthEnabled && personas.length > 0 && (
        <div style={{ marginTop: 28 }}>
          <h3 className="panel-card-title">{t(locale, "auth.dev_personas_title")}</h3>
          <p className="section-subtitle">{t(locale, "auth.dev_personas_hint")}</p>
          <div className="persona-grid">
            {personas.map((p) => {
              const label = locale === "fr" ? p.label_fr : p.label_en;
              const desc = locale === "fr" ? p.description_fr : p.description_en;
              return (
                <div key={p.id} className="persona-card">
                  <div>
                    <div className="panel-card-header">
                      <strong>{label}</strong>
                      <span className="badge badge-info">{p.roles[0]}</span>
                    </div>
                    <p className="section-subtitle" style={{ marginTop: 6 }}>
                      {desc}
                    </p>
                  </div>
                  <button
                    type="button"
                    className="btn btn-primary"
                    data-testid={`mock-login-${p.id}`}
                    onClick={() => onMockLogin(p.id)}
                  >
                    {t(locale, "auth.sign_in_as", { label })}
                  </button>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}
