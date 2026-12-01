import { useEffect, useState } from "react";
import type { AuditQueryResponse, Locale } from "../types";
import { api } from "../api";
import { formatTimestamp, t } from "../i18n";

interface AuditPanelProps {
  locale: Locale;
  selectedEnv: string;
}

export function AuditPanel({ locale, selectedEnv }: AuditPanelProps) {
  const [corrFilter, setCorrFilter] = useState("");
  const [serviceFilter, setServiceFilter] = useState("");
  const [actorFilter, setActorFilter] = useState("");
  const [actionFilter, setActionFilter] = useState("");
  const [outcomeFilter, setOutcomeFilter] = useState("");
  const [auditData, setAuditData] = useState<AuditQueryResponse | null>(null);
  const [loading, setLoading] = useState(false);

  const loadAudit = async () => {
    setLoading(true);
    try {
      const res = await api.getAudit(selectedEnv, {
        correlation_id: corrFilter.trim() || undefined,
        service: serviceFilter || undefined,
        actor: actorFilter.trim() || undefined,
        action: actionFilter.trim() || undefined,
        outcome: outcomeFilter || undefined,
      });
      setAuditData(res);
    } catch {
      setAuditData(null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAudit();
  }, [selectedEnv]);

  return (
    <section aria-labelledby="audit-heading">
      <div className="section-header">
        <div>
          <h2 id="audit-heading" className="section-title">
            {t(locale, "audit.title")}
          </h2>
          <p className="section-subtitle">{t(locale, "audit.subtitle")}</p>
        </div>
      </div>

      <div className="panel-card" style={{ marginBottom: 18 }}>
        <div className="form-grid">
          <div className="form-field">
            <label htmlFor="audit-corr">{t(locale, "audit.filter_corr")}</label>
            <input
              id="audit-corr"
              className="text-input mono"
              value={corrFilter}
              onChange={(e) => setCorrFilter(e.target.value)}
              placeholder={t(locale, "audit.filter_corr_placeholder")}
            />
          </div>
          <div className="form-field">
            <label htmlFor="audit-svc">{t(locale, "audit.filter_service")}</label>
            <select
              id="audit-svc"
              className="select-input"
              value={serviceFilter}
              onChange={(e) => setServiceFilter(e.target.value)}
            >
              <option value="">{t(locale, "audit.filter_all_services")}</option>
              <option value="admin-console">{t(locale, "services.admin-console")}</option>
              <option value="portal">{t(locale, "services.portal")}</option>
              <option value="dictionary_api">{t(locale, "services.dictionary_api")}</option>
              <option value="table_data_api">{t(locale, "services.table_data_api")}</option>
            </select>
          </div>
          <div className="form-field">
            <label htmlFor="audit-actor">{t(locale, "audit.filter_actor")}</label>
            <input
              id="audit-actor"
              className="text-input"
              value={actorFilter}
              onChange={(e) => setActorFilter(e.target.value)}
              placeholder={t(locale, "audit.filter_actor_placeholder")}
            />
          </div>
          <div className="form-field">
            <label htmlFor="audit-action">{t(locale, "audit.filter_action")}</label>
            <input
              id="audit-action"
              className="text-input"
              value={actionFilter}
              onChange={(e) => setActionFilter(e.target.value)}
              placeholder={t(locale, "audit.filter_action_placeholder")}
            />
          </div>
          <div className="form-field">
            <label htmlFor="audit-outcome">{t(locale, "audit.filter_outcome")}</label>
            <select
              id="audit-outcome"
              className="select-input"
              value={outcomeFilter}
              onChange={(e) => setOutcomeFilter(e.target.value)}
            >
              <option value="">{t(locale, "audit.filter_all_outcomes")}</option>
              <option value="success">success</option>
              <option value="denied">denied</option>
              <option value="conflict">conflict</option>
              <option value="error">error</option>
            </select>
          </div>
        </div>
        <div>
          <button type="button" className="btn btn-primary" onClick={loadAudit} disabled={loading}>
            {loading ? t(locale, "common.loading") : t(locale, "audit.apply_filters")}
          </button>
        </div>
      </div>

      {auditData && auditData.unavailable_services.length > 0 && (
        <div className="notice-box notice-warning" role="status">
          {t(locale, "audit.partial_warning", {
            services: auditData.unavailable_services.join(", "),
          })}
        </div>
      )}

      {!auditData || auditData.events.length === 0 ? (
        <p className="notice-box">{t(locale, "audit.empty")}</p>
      ) : (
        <table className="data-table">
          <thead>
            <tr>
              <th>{t(locale, "audit.col_time")}</th>
              <th>{t(locale, "audit.col_corr")}</th>
              <th>{t(locale, "audit.col_service")}</th>
              <th>{t(locale, "audit.col_actor")}</th>
              <th>{t(locale, "audit.col_role")}</th>
              <th>{t(locale, "audit.col_action")}</th>
              <th>{t(locale, "audit.col_resource")}</th>
              <th>{t(locale, "audit.col_outcome")}</th>
            </tr>
          </thead>
          <tbody>
            {auditData.events.map((ev) => (
              <tr key={`${ev.service}-${ev.event_id}`}>
                <td className="mono">{formatTimestamp(locale, ev.created_at)}</td>
                <td className="mono">{ev.correlation_id}</td>
                <td>{ev.service}</td>
                <td>{ev.actor_email}</td>
                <td>{ev.actor_role}</td>
                <td className="mono">{ev.action}</td>
                <td className="mono">{ev.resource}</td>
                <td>
                  <span className="badge">{ev.outcome}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
