import type { Locale, OverviewResponse, ServiceStatusPanel } from "../types";
import { formatTimestamp, t } from "../i18n";

interface OverviewPanelProps {
  locale: Locale;
  selectedEnv: string;
  overview: OverviewResponse | null;
  loading: boolean;
  error: string | null;
  onRefresh: () => void;
}

function statusBadgeClass(status: ServiceStatusPanel["status"]): string {
  if (status === "healthy") return "badge badge-healthy";
  if (status === "degraded") return "badge badge-degraded";
  return "badge badge-unavailable";
}

export function OverviewPanel({
  locale,
  selectedEnv,
  overview,
  loading,
  error,
  onRefresh,
}: OverviewPanelProps) {
  return (
    <section aria-labelledby="overview-heading">
      <div className="section-header">
        <div>
          <h2 id="overview-heading" className="section-title">
            {t(locale, "overview.title")}
          </h2>
          <p className="section-subtitle">
            {t(locale, "overview.subtitle", { env: selectedEnv })}
          </p>
        </div>
        <div className="row-actions">
          {overview && (
            <span className={statusBadgeClass(overview.overall_status)} data-testid="overall-status-badge">
              {t(locale, "overview.overall_label")}: {t(locale, `status.${overview.overall_status}`)}
            </span>
          )}
          <button
            type="button"
            className="btn"
            onClick={onRefresh}
            disabled={loading}
          >
            {loading ? t(locale, "common.loading") : t(locale, "overview.refresh")}
          </button>
        </div>
      </div>

      {error && (
        <div className="notice-box notice-error" role="alert">
          {error}
        </div>
      )}

      {overview && (
        <div className="grid-3">
          {overview.services.map((svc) => {
            const metricEntries = Object.entries(svc.metrics || {});
            return (
              <article
                key={svc.service}
                className="panel-card"
                data-testid={`service-panel-${svc.service}`}
              >
                <div className="panel-card-header">
                  <h3 className="panel-card-title">{t(locale, `services.${svc.service}`)}</h3>
                  <span className={statusBadgeClass(svc.status)}>
                    {t(locale, `status.${svc.status}`)}
                  </span>
                </div>

                {svc.stale && (
                  <div className="notice-box notice-warning" role="status">
                    {svc.last_successful_at
                      ? t(locale, "status.stale_notice", {
                          timestamp: formatTimestamp(locale, svc.last_successful_at),
                        })
                      : t(locale, "status.never_healthy")}
                  </div>
                )}

                <dl className="meta-list">
                  <dt>{t(locale, "overview.version")}</dt>
                  <dd>{svc.version}</dd>
                  <dt>{t(locale, "overview.git_sha")}</dt>
                  <dd>{svc.git_sha}</dd>
                  <dt>{t(locale, "overview.checked_at")}</dt>
                  <dd>{formatTimestamp(locale, svc.checked_at)}</dd>
                  <dt>{t(locale, "overview.last_sync")}</dt>
                  <dd>{formatTimestamp(locale, svc.last_successful_sync_at)}</dd>
                  {svc.last_failure && (
                    <>
                      <dt>{t(locale, "overview.last_failure")}</dt>
                      <dd>{svc.last_failure}</dd>
                    </>
                  )}
                </dl>

                <div>
                  <p className="control-label" style={{ marginBottom: 6 }}>
                    {t(locale, "overview.metrics")}
                  </p>
                  {metricEntries.length === 0 ? (
                    <p className="section-subtitle">{t(locale, "overview.no_metrics")}</p>
                  ) : (
                    <dl className="meta-list">
                      {metricEntries.map(([mk, mv]) => (
                        <div key={mk} style={{ display: "contents" }}>
                          <dt>{mk}</dt>
                          <dd>{String(mv)}</dd>
                        </div>
                      ))}
                    </dl>
                  )}
                </div>

                {svc.diagnostics_url && (
                  <div>
                    <a
                      href={svc.diagnostics_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="btn"
                    >
                      {t(locale, "overview.open_diagnostics")}
                    </a>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
