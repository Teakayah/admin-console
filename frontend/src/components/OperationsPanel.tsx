import { useEffect, useState } from "react";
import type { ActionDispatchResult, Locale, UserProfile } from "../types";
import { api } from "../api";
import { t } from "../i18n";
import { ConfirmModal } from "./ConfirmModal";

interface OperationsPanelProps {
  locale: Locale;
  selectedEnv: string;
  user: UserProfile;
  canOperate: boolean;
}

interface ExportJobRow {
  job_id: string;
  table_full_name?: string;
  dataset?: string;
  status: string;
  caller_email?: string;
  caller_oid?: string;
}

export function OperationsPanel({
  locale,
  selectedEnv,
  user,
  canOperate,
}: OperationsPanelProps) {
  const [retryJobId, setRetryJobId] = useState("");
  const [idempotencyKey, setIdempotencyKey] = useState("");
  const [exportsList, setExportsList] = useState<ExportJobRow[]>([]);
  const [notice, setNotice] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [pendingAction, setPendingAction] = useState<{
    label: string;
    path: string;
  } | null>(null);

  const loadExports = async () => {
    try {
      const res = await api.listExports(selectedEnv);
      const items = Array.isArray(res)
        ? res
        : (res as { exports?: ExportJobRow[] })?.exports || [];
      setExportsList(items);
    } catch {
      setExportsList([]);
    }
  };

  useEffect(() => {
    loadExports();
  }, [selectedEnv]);

  const executePending = async () => {
    if (!pendingAction) return;
    const action = pendingAction;
    setPendingAction(null);
    setNotice(null);
    try {
      const key = idempotencyKey.trim() || undefined;
      const result: ActionDispatchResult = await api.dispatchOperation(
        action.path,
        selectedEnv,
        key
      );
      const msg = result.idempotent_replay
        ? t(locale, "operations.dispatch_replay", { cid: result.correlation_id })
        : t(locale, "operations.dispatch_success", {
            status: result.status_code,
            cid: result.correlation_id,
          });
      setNotice({ kind: "success", text: msg });
      loadExports();
    } catch (err) {
      setNotice({
        kind: "error",
        text: t(locale, "operations.dispatch_error", {
          detail: err instanceof Error ? err.message : String(err),
        }),
      });
    }
  };

  return (
    <section aria-labelledby="ops-heading">
      <div className="section-header">
        <div>
          <h2 id="ops-heading" className="section-title">
            {t(locale, "operations.title")}
          </h2>
          <p className="section-subtitle">
            {t(locale, "operations.subtitle", { env: selectedEnv })}
          </p>
        </div>
        <div className="form-field">
          <label htmlFor="ops-idempotency">{t(locale, "operations.idempotency_label")}</label>
          <input
            id="ops-idempotency"
            className="text-input"
            value={idempotencyKey}
            onChange={(e) => setIdempotencyKey(e.target.value)}
            placeholder={t(locale, "operations.idempotency_placeholder")}
          />
        </div>
      </div>

      {!canOperate && (
        <div className="notice-box notice-warning" role="status">
          {t(locale, "operations.read_only_notice", {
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
          <h3 className="panel-card-title">{t(locale, "operations.portal_card_title")}</h3>
          <p className="section-subtitle">{t(locale, "operations.portal_card_desc")}</p>
          <div className="row-actions">
            <button
              type="button"
              className="btn btn-primary"
              disabled={!canOperate}
              data-testid="btn-pbi-sync"
              onClick={() =>
                setPendingAction({
                  label: t(locale, "operations.trigger_pbi_sync"),
                  path: "/api/v1/console/actions/portal/pbi-sync",
                })
              }
            >
              {t(locale, "operations.trigger_pbi_sync")}
            </button>
          </div>
        </article>

        <article className="panel-card">
          <h3 className="panel-card-title">{t(locale, "operations.dict_card_title")}</h3>
          <p className="section-subtitle">{t(locale, "operations.dict_card_desc")}</p>
          <div className="row-actions">
            <button
              type="button"
              className="btn btn-primary"
              disabled={!canOperate}
              data-testid="btn-dict-sync"
              onClick={() =>
                setPendingAction({
                  label: t(locale, "operations.trigger_dict_sync"),
                  path: "/api/v1/console/actions/dictionary/sync",
                })
              }
            >
              {t(locale, "operations.trigger_dict_sync")}
            </button>
            <button
              type="button"
              className="btn"
              disabled={!canOperate}
              data-testid="btn-groups-flush"
              onClick={() =>
                setPendingAction({
                  label: t(locale, "operations.flush_groups_cache"),
                  path: "/api/v1/console/actions/dictionary/groups-cache/flush",
                })
              }
            >
              {t(locale, "operations.flush_groups_cache")}
            </button>
          </div>

          <div className="form-field">
            <label htmlFor="retry-job-id">{t(locale, "operations.retry_job_label")}</label>
            <div className="row-actions">
              <input
                id="retry-job-id"
                className="text-input"
                value={retryJobId}
                onChange={(e) => setRetryJobId(e.target.value)}
                placeholder={t(locale, "operations.retry_job_placeholder")}
              />
              <button
                type="button"
                className="btn"
                disabled={!canOperate || !retryJobId.trim()}
                data-testid="btn-dict-retry"
                onClick={() =>
                  setPendingAction({
                    label: `${t(locale, "operations.retry_dict_sync")} (${retryJobId.trim()})`,
                    path: `/api/v1/console/actions/dictionary/sync/retry/${encodeURIComponent(
                      retryJobId.trim()
                    )}`,
                  })
                }
              >
                {t(locale, "operations.retry_dict_sync")}
              </button>
            </div>
          </div>
        </article>
      </div>

      <article className="panel-card" style={{ marginTop: 18 }}>
        <div className="panel-card-header">
          <div>
            <h3 className="panel-card-title">{t(locale, "operations.exports_card_title")}</h3>
            <p className="section-subtitle">{t(locale, "operations.exports_card_desc")}</p>
          </div>
          <button type="button" className="btn" onClick={loadExports}>
            {t(locale, "operations.refresh_exports")}
          </button>
        </div>

        {exportsList.length === 0 ? (
          <p className="section-subtitle">{t(locale, "operations.no_exports")}</p>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th>{t(locale, "operations.export_col_id")}</th>
                <th>{t(locale, "operations.export_col_table")}</th>
                <th>{t(locale, "operations.export_col_status")}</th>
                <th>{t(locale, "operations.export_col_caller")}</th>
                <th>{t(locale, "operations.export_col_action")}</th>
              </tr>
            </thead>
            <tbody>
              {exportsList.map((job) => (
                <tr key={job.job_id}>
                  <td className="mono">{job.job_id}</td>
                  <td className="mono">{job.table_full_name || job.dataset || t(locale, "common.none")}</td>
                  <td>
                    <span className="badge">{job.status}</span>
                  </td>
                  <td>{job.caller_email || job.caller_oid || t(locale, "common.none")}</td>
                  <td>
                    <button
                      type="button"
                      className="btn btn-danger"
                      disabled={!canOperate || job.status === "cancelled" || job.status === "completed"}
                      onClick={() =>
                        setPendingAction({
                          label: `${t(locale, "operations.cancel_export")} (${job.job_id})`,
                          path: `/api/v1/console/actions/table-api/exports/${encodeURIComponent(
                            job.job_id
                          )}/cancel`,
                        })
                      }
                    >
                      {t(locale, "operations.cancel_export")}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </article>

      <ConfirmModal
        open={pendingAction !== null}
        locale={locale}
        environment={selectedEnv}
        actionLabel={pendingAction ? pendingAction.label : ""}
        onConfirm={executePending}
        onCancel={() => setPendingAction(null)}
      />
    </section>
  );
}
