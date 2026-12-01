import { useEffect, useState } from "react";
import type { BrandProfile, Locale, ThemeMode, UserProfile } from "../types";
import { api } from "../api";
import { formatTimestamp, t } from "../i18n";
import { ConfirmModal } from "./ConfirmModal";

interface BrandingStudioProps {
  locale: Locale;
  selectedEnv: string;
  user: UserProfile;
  canAdminBrand: boolean;
  activeBrand: BrandProfile | null;
  onBrandUpdated: () => void;
}

export function BrandingStudio({
  locale,
  selectedEnv,
  user,
  canAdminBrand,
  activeBrand,
  onBrandUpdated,
}: BrandingStudioProps) {
  const [companyName, setCompanyName] = useState(activeBrand?.company_name || "Data Platform");
  const [logoUrl, setLogoUrl] = useState(activeBrand?.logo_url || "/logo-mark.svg");
  const [logoAltEn, setLogoAltEn] = useState(activeBrand?.logo_alt_en || "Company logo");
  const [logoAltFr, setLogoAltFr] = useState(activeBrand?.logo_alt_fr || "Logo de l'entreprise");
  const [defaultTheme, setDefaultTheme] = useState<ThemeMode>(
    activeBrand?.default_theme_mode || "system"
  );
  const [lightAccent, setLightAccent] = useState(activeBrand?.light_tokens?.accent || "#B8362A");
  const [lightPaper, setLightPaper] = useState(activeBrand?.light_tokens?.paper || "#FAF7F0");
  const [lightInk, setLightInk] = useState(activeBrand?.light_tokens?.ink || "#14110C");
  const [darkAccent, setDarkAccent] = useState(activeBrand?.dark_tokens?.accent || "#E36B5E");
  const [darkPaper, setDarkPaper] = useState(activeBrand?.dark_tokens?.paper || "#161412");
  const [darkInk, setDarkInk] = useState(activeBrand?.dark_tokens?.ink || "#F5F1E8");

  const [profiles, setProfiles] = useState<BrandProfile[]>([]);
  const [notice, setNotice] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [confirmKind, setConfirmKind] = useState<{
    type: "publish" | "restore" | "reset";
    version?: number;
    label: string;
  } | null>(null);

  const loadProfiles = async () => {
    if (!canAdminBrand) return;
    try {
      const res = await api.listBrandProfiles(selectedEnv);
      const list = Array.isArray(res)
        ? res
        : (res as { profiles?: BrandProfile[] })?.profiles || [];
      setProfiles(list);
    } catch {
      setProfiles([]);
    }
  };

  useEffect(() => {
    if (activeBrand) {
      setCompanyName(activeBrand.company_name);
      setLogoUrl(activeBrand.logo_url);
      setLogoAltEn(activeBrand.logo_alt_en);
      setLogoAltFr(activeBrand.logo_alt_fr);
      setDefaultTheme(activeBrand.default_theme_mode || "system");
      if (activeBrand.light_tokens?.accent) setLightAccent(activeBrand.light_tokens.accent);
      if (activeBrand.light_tokens?.paper) setLightPaper(activeBrand.light_tokens.paper);
      if (activeBrand.light_tokens?.ink) setLightInk(activeBrand.light_tokens.ink);
      if (activeBrand.dark_tokens?.accent) setDarkAccent(activeBrand.dark_tokens.accent);
      if (activeBrand.dark_tokens?.paper) setDarkPaper(activeBrand.dark_tokens.paper);
      if (activeBrand.dark_tokens?.ink) setDarkInk(activeBrand.dark_tokens.ink);
    }
  }, [activeBrand]);

  useEffect(() => {
    loadProfiles();
  }, [selectedEnv, canAdminBrand]);

  const buildPayload = () => ({
    company_name: companyName,
    logo_url: logoUrl,
    logo_alt_en: logoAltEn,
    logo_alt_fr: logoAltFr,
    default_theme_mode: defaultTheme,
    light_tokens: {
      ...(activeBrand?.light_tokens || {}),
      paper: lightPaper,
      ink: lightInk,
      accent: lightAccent,
    },
    dark_tokens: {
      ...(activeBrand?.dark_tokens || {}),
      paper: darkPaper,
      ink: darkInk,
      accent: darkAccent,
    },
  });

  const handlePreview = async () => {
    setNotice(null);
    try {
      const res = await api.previewBrand(selectedEnv, buildPayload());
      const dr = (res.downstream_result || {}) as { valid?: boolean };
      setNotice({
        kind: dr.valid === false ? "error" : "success",
        text:
          dr.valid === false
            ? t(locale, "branding.preview_failed")
            : `${t(locale, "branding.preview_passed")} (${res.correlation_id})`,
      });
    } catch (err) {
      setNotice({
        kind: "error",
        text: t(locale, "branding.action_error", {
          detail: err instanceof Error ? err.message : String(err),
        }),
      });
    }
  };

  const executeConfirmed = async () => {
    if (!confirmKind) return;
    const op = confirmKind;
    setConfirmKind(null);
    setNotice(null);
    try {
      const res =
        op.type === "publish"
          ? await api.publishBrand(selectedEnv, buildPayload())
          : op.type === "restore" && op.version !== undefined
          ? await api.restoreBrand(selectedEnv, op.version)
          : await api.resetBrand(selectedEnv);
      setNotice({
        kind: "success",
        text: t(locale, "operations.dispatch_success", {
          status: res.status_code,
          cid: res.correlation_id,
        }),
      });
      await loadProfiles();
      onBrandUpdated();
    } catch (err) {
      setNotice({
        kind: "error",
        text: t(locale, "branding.action_error", {
          detail: err instanceof Error ? err.message : String(err),
        }),
      });
    }
  };

  return (
    <section aria-labelledby="branding-heading">
      <div className="section-header">
        <div>
          <h2 id="branding-heading" className="section-title">
            {t(locale, "branding.title")}
          </h2>
          <p className="section-subtitle">{t(locale, "branding.subtitle")}</p>
        </div>
      </div>

      {!canAdminBrand && (
        <div className="notice-box notice-warning" role="status">
          {t(locale, "branding.read_only_notice", {
            role: t(locale, `roles.${user.primary_role}`),
          })}
        </div>
      )}

      {notice && (
        <div
          className={`notice-box ${notice.kind === "success" ? "notice-success" : "notice-error"}`}
          role="status"
        >
          {notice.text}
        </div>
      )}

      <div className="grid-2">
        <article className="panel-card">
          <h3 className="panel-card-title">{t(locale, "branding.editor_title")}</h3>
          <div className="form-grid">
            <div className="form-field">
              <label htmlFor="brand-company">{t(locale, "branding.company_name")}</label>
              <input
                id="brand-company"
                className="text-input"
                value={companyName}
                onChange={(e) => setCompanyName(e.target.value)}
                disabled={!canAdminBrand}
              />
            </div>
            <div className="form-field">
              <label htmlFor="brand-logo">{t(locale, "branding.logo_url")}</label>
              <input
                id="brand-logo"
                className="text-input"
                value={logoUrl}
                onChange={(e) => setLogoUrl(e.target.value)}
                disabled={!canAdminBrand}
              />
            </div>
            <div className="form-field">
              <label htmlFor="brand-alt-en">{t(locale, "branding.logo_alt_en")}</label>
              <input
                id="brand-alt-en"
                className="text-input"
                value={logoAltEn}
                onChange={(e) => setLogoAltEn(e.target.value)}
                disabled={!canAdminBrand}
              />
            </div>
            <div className="form-field">
              <label htmlFor="brand-alt-fr">{t(locale, "branding.logo_alt_fr")}</label>
              <input
                id="brand-alt-fr"
                className="text-input"
                value={logoAltFr}
                onChange={(e) => setLogoAltFr(e.target.value)}
                disabled={!canAdminBrand}
              />
            </div>
            <div className="form-field">
              <label htmlFor="brand-default-theme">{t(locale, "branding.default_theme")}</label>
              <select
                id="brand-default-theme"
                className="select-input"
                value={defaultTheme}
                onChange={(e) => setDefaultTheme(e.target.value as ThemeMode)}
                disabled={!canAdminBrand}
              >
                <option value="system">{t(locale, "app.theme_system")}</option>
                <option value="light">{t(locale, "app.theme_light")}</option>
                <option value="dark">{t(locale, "app.theme_dark")}</option>
              </select>
            </div>
            <div className="form-field">
              <label htmlFor="brand-l-accent">{t(locale, "branding.light_accent")}</label>
              <input
                id="brand-l-accent"
                className="text-input mono"
                value={lightAccent}
                onChange={(e) => setLightAccent(e.target.value)}
                disabled={!canAdminBrand}
              />
            </div>
            <div className="form-field">
              <label htmlFor="brand-l-paper">{t(locale, "branding.light_paper")}</label>
              <input
                id="brand-l-paper"
                className="text-input mono"
                value={lightPaper}
                onChange={(e) => setLightPaper(e.target.value)}
                disabled={!canAdminBrand}
              />
            </div>
            <div className="form-field">
              <label htmlFor="brand-l-ink">{t(locale, "branding.light_ink")}</label>
              <input
                id="brand-l-ink"
                className="text-input mono"
                value={lightInk}
                onChange={(e) => setLightInk(e.target.value)}
                disabled={!canAdminBrand}
              />
            </div>
            <div className="form-field">
              <label htmlFor="brand-d-accent">{t(locale, "branding.dark_accent")}</label>
              <input
                id="brand-d-accent"
                className="text-input mono"
                value={darkAccent}
                onChange={(e) => setDarkAccent(e.target.value)}
                disabled={!canAdminBrand}
              />
            </div>
            <div className="form-field">
              <label htmlFor="brand-d-paper">{t(locale, "branding.dark_paper")}</label>
              <input
                id="brand-d-paper"
                className="text-input mono"
                value={darkPaper}
                onChange={(e) => setDarkPaper(e.target.value)}
                disabled={!canAdminBrand}
              />
            </div>
            <div className="form-field">
              <label htmlFor="brand-d-ink">{t(locale, "branding.dark_ink")}</label>
              <input
                id="brand-d-ink"
                className="text-input mono"
                value={darkInk}
                onChange={(e) => setDarkInk(e.target.value)}
                disabled={!canAdminBrand}
              />
            </div>
          </div>

          <div className="row-actions">
            <button type="button" className="btn" disabled={!canAdminBrand} onClick={handlePreview}>
              {t(locale, "branding.preview_btn")}
            </button>
            <button
              type="button"
              className="btn btn-primary"
              disabled={!canAdminBrand}
              onClick={() =>
                setConfirmKind({
                  type: "publish",
                  label: `${t(locale, "branding.publish_btn")} (${companyName})`,
                })
              }
            >
              {t(locale, "branding.publish_btn")}
            </button>
            <button
              type="button"
              className="btn btn-danger"
              disabled={!canAdminBrand}
              onClick={() =>
                setConfirmKind({
                  type: "reset",
                  label: t(locale, "branding.reset_btn"),
                })
              }
            >
              {t(locale, "branding.reset_btn")}
            </button>
          </div>
        </article>

        <article className="panel-card">
          <h3 className="panel-card-title">{t(locale, "branding.versions_title")}</h3>
          {profiles.length === 0 ? (
            <p className="section-subtitle">{t(locale, "branding.no_versions")}</p>
          ) : (
            <table className="data-table">
              <tbody>
                {profiles.map((prof) => (
                  <tr key={prof.version}>
                    <td>
                      <strong>{t(locale, "branding.version_label", { version: prof.version })}</strong>
                      <div className="section-subtitle">{prof.company_name}</div>
                    </td>
                    <td>
                      <div className="section-subtitle">
                        {t(locale, "branding.published_by", {
                          actor: prof.published_by || "system",
                        })}
                      </div>
                      <div className="mono">{formatTimestamp(locale, prof.published_at)}</div>
                    </td>
                    <td>
                      <button
                        type="button"
                        className="btn"
                        disabled={!canAdminBrand}
                        onClick={() =>
                          setConfirmKind({
                            type: "restore",
                            version: prof.version,
                            label: `${t(locale, "branding.restore_btn")} v${prof.version}`,
                          })
                        }
                      >
                        {t(locale, "branding.restore_btn")}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </article>
      </div>

      <ConfirmModal
        open={confirmKind !== null}
        locale={locale}
        environment={selectedEnv}
        actionLabel={confirmKind ? confirmKind.label : ""}
        onConfirm={executeConfirmed}
        onCancel={() => setConfirmKind(null)}
      />
    </section>
  );
}
