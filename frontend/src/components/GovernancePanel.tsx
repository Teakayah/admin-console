import { useEffect, useState } from "react";
import type { Locale, UserProfile } from "../types";
import { api } from "../api";
import { t } from "../i18n";
import { ConfirmModal } from "./ConfirmModal";

interface GovernancePanelProps {
  locale: Locale;
  selectedEnv: string;
  user: UserProfile;
  canApproveAccess: boolean;
}

interface AccessReqRow {
  request_id: string;
  requester_email?: string;
  workspace_name?: string;
  resource?: string;
  status: string;
}

interface DatasetRow {
  catalog: string;
  schema: string;
  table: string;
  classification: string;
  status: string;
}

interface WorkloadRow {
  workload_id: string;
  entra_app_id: string;
  uc_principal: string;
  status: string;
}

export function GovernancePanel({
  locale,
  selectedEnv,
  user,
  canApproveAccess,
}: GovernancePanelProps) {
  const [requests, setRequests] = useState<AccessReqRow[]>([]);
  const [datasets, setDatasets] = useState<DatasetRow[]>([]);
  const [workloads, setWorkloads] = useState<WorkloadRow[]>([]);
  const [onboarding, setOnboarding] = useState<Record<string, unknown>>({});

  const [dsCatalog, setDsCatalog] = useState("main");
  const [dsSchema, setDsSchema] = useState("finance");
  const [dsTable, setDsTable] = useState("grant_awards");
  const [dsClass, setDsClass] = useState("internal");
  const [dsCols, setDsCols] = useState("award_id,department,amount");
  const [dsExport, setDsExport] = useState(true);

  const [wlAppId, setWlAppId] = useState("");
  const [wlPrincipal, setWlPrincipal] = useState("");
  const [wlDatasets, setWlDatasets] = useState("");

  const [qQueries, setQQueries] = useState("10");
  const [qExports, setQExports] = useState("3");
  const [qWarehouse, setQWarehouse] = useState("20");
  const [qTimeout, setQTimeout] = useState("30");

  const [notice, setNotice] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [pendingOp, setPendingOp] = useState<{
    label: string;
    run: () => Promise<void>;
  } | null>(null);

  const loadAll = async () => {
    try {
      const ob = await api.getOnboarding(selectedEnv);
      setOnboarding(ob);
    } catch {
      setOnboarding({});
    }
    if (!canApproveAccess) return;
    try {
      const reqRes = await api.listAccessRequests(selectedEnv);
      setRequests(Array.isArray(reqRes) ? reqRes : []);
    } catch {
      setRequests([]);
    }
    try {
      const dsRes = await api.listDatasets(selectedEnv);
      setDatasets(
        Array.isArray(dsRes) ? dsRes : (dsRes as { datasets?: DatasetRow[] })?.datasets || []
      );
    } catch {
      setDatasets([]);
    }
    try {
      const wlRes = await api.listWorkloads(selectedEnv);
      setWorkloads(
        Array.isArray(wlRes) ? wlRes : (wlRes as { workloads?: WorkloadRow[] })?.workloads || []
      );
    } catch {
      setWorkloads([]);
    }
    try {
      const qRes = (await api.getQuotas(selectedEnv)) as Record<string, unknown>;
      if (qRes.max_concurrent_queries_per_caller != null)
        setQQueries(String(qRes.max_concurrent_queries_per_caller));
      if (qRes.max_concurrent_exports_per_caller != null)
        setQExports(String(qRes.max_concurrent_exports_per_caller));
      if (qRes.warehouse_max_concurrency != null)
        setQWarehouse(String(qRes.warehouse_max_concurrency));
      if (qRes.default_query_timeout_seconds != null)
        setQTimeout(String(qRes.default_query_timeout_seconds));
    } catch {
      // keep defaults
    }
  };

  useEffect(() => {
    loadAll();
  }, [selectedEnv, canApproveAccess]);

  const runAction = async (fn: () => Promise<{ status_code: number; correlation_id: string }>) => {
    setNotice(null);
    try {
      const res = await fn();
      setNotice({
        kind: "success",
        text: t(locale, "operations.dispatch_success", {
          status: res.status_code,
          cid: res.correlation_id,
        }),
      });
      await loadAll();
    } catch (err) {
      setNotice({
        kind: "error",
        text: t(locale, "governance.action_error", {
          detail: err instanceof Error ? err.message : String(err),
        }),
      });
    }
  };

  return (
    <section aria-labelledby="gov-heading">
      <div className="section-header">
        <div>
          <h2 id="gov-heading" className="section-title">
            {t(locale, "governance.title")}
          </h2>
          <p className="section-subtitle">{t(locale, "governance.subtitle")}</p>
        </div>
      </div>

      {!canApproveAccess && (
        <div className="notice-box notice-warning" role="status">
          {t(locale, "governance.read_only_notice", {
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
          <h3 className="panel-card-title">{t(locale, "governance.requests_title")}</h3>
          {requests.length === 0 ? (
            <p className="section-subtitle">{t(locale, "governance.no_requests")}</p>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>{t(locale, "governance.req_requester")}</th>
                  <th>{t(locale, "governance.req_resource")}</th>
                  <th>{t(locale, "governance.req_status")}</th>
                  <th>{t(locale, "governance.req_actions")}</th>
                </tr>
              </thead>
              <tbody>
                {requests.map((r) => (
                  <tr key={r.request_id}>
                    <td>{r.requester_email || r.request_id}</td>
                    <td>{r.workspace_name || r.resource || t(locale, "common.none")}</td>
                    <td>
                      <span className="badge">{r.status}</span>
                    </td>
                    <td>
                      <div className="row-actions">
                        <button
                          type="button"
                          className="btn btn-primary"
                          disabled={!canApproveAccess || r.status === "approved"}
                          onClick={() =>
                            setPendingOp({
                              label: `${t(locale, "governance.approve_btn")} (${r.request_id})`,
                              run: () =>
                                runAction(() =>
                                  api.decideAccessRequest(selectedEnv, r.request_id, "approved")
                                ),
                            })
                          }
                        >
                          {t(locale, "governance.approve_btn")}
                        </button>
                        <button
                          type="button"
                          className="btn btn-danger"
                          disabled={!canApproveAccess || r.status === "rejected"}
                          onClick={() =>
                            setPendingOp({
                              label: `${t(locale, "governance.deny_btn")} (${r.request_id})`,
                              run: () =>
                                runAction(() =>
                                  api.decideAccessRequest(selectedEnv, r.request_id, "rejected")
                                ),
                            })
                          }
                        >
                          {t(locale, "governance.deny_btn")}
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </article>

        <article className="panel-card">
          <h3 className="panel-card-title">{t(locale, "governance.onboarding_title")}</h3>
          <dl className="meta-list">
            <dt>{t(locale, "governance.delegated_scope")}</dt>
            <dd>{String(onboarding.delegated_scope || "TableData.Read")}</dd>
            <dt>{t(locale, "governance.workload_role")}</dt>
            <dd>{String(onboarding.workload_role || "TableData.Workload.Read")}</dd>
          </dl>
          {typeof onboarding.docs_url === "string" && (
            <div>
              <a
                href={onboarding.docs_url}
                target="_blank"
                rel="noopener noreferrer"
                className="btn"
              >
                {t(locale, "governance.open_swagger")}
              </a>
            </div>
          )}
        </article>
      </div>

      <div className="grid-2" style={{ marginTop: 18 }}>
        <article className="panel-card">
          <h3 className="panel-card-title">{t(locale, "governance.datasets_title")}</h3>
          <div className="form-grid">
            <div className="form-field">
              <label htmlFor="ds-catalog">{t(locale, "governance.ds_catalog")}</label>
              <input
                id="ds-catalog"
                className="text-input"
                value={dsCatalog}
                onChange={(e) => setDsCatalog(e.target.value)}
                disabled={!canApproveAccess}
              />
            </div>
            <div className="form-field">
              <label htmlFor="ds-schema">{t(locale, "governance.ds_schema")}</label>
              <input
                id="ds-schema"
                className="text-input"
                value={dsSchema}
                onChange={(e) => setDsSchema(e.target.value)}
                disabled={!canApproveAccess}
              />
            </div>
            <div className="form-field">
              <label htmlFor="ds-table">{t(locale, "governance.ds_table")}</label>
              <input
                id="ds-table"
                className="text-input"
                value={dsTable}
                onChange={(e) => setDsTable(e.target.value)}
                disabled={!canApproveAccess}
              />
            </div>
            <div className="form-field">
              <label htmlFor="ds-class">{t(locale, "governance.ds_classification")}</label>
              <select
                id="ds-class"
                className="select-input"
                value={dsClass}
                onChange={(e) => setDsClass(e.target.value)}
                disabled={!canApproveAccess}
              >
                <option value="public">public</option>
                <option value="internal">internal</option>
                <option value="restricted">restricted</option>
                <option value="confidential">confidential</option>
              </select>
            </div>
          </div>
          <div className="form-field">
            <label htmlFor="ds-cols">{t(locale, "governance.ds_columns")}</label>
            <input
              id="ds-cols"
              className="text-input mono"
              value={dsCols}
              onChange={(e) => setDsCols(e.target.value)}
              disabled={!canApproveAccess}
            />
          </div>
          <label className="control-group">
            <input
              type="checkbox"
              checked={dsExport}
              onChange={(e) => setDsExport(e.target.checked)}
              disabled={!canApproveAccess}
            />
            <span>{t(locale, "governance.ds_export_enabled")}</span>
          </label>
          <div className="row-actions">
            <button
              type="button"
              className="btn btn-primary"
              disabled={!canApproveAccess}
              onClick={() =>
                setPendingOp({
                  label: `${t(locale, "governance.ds_save")} (${dsCatalog}.${dsSchema}.${dsTable})`,
                  run: () =>
                    runAction(() =>
                      api.saveDataset(selectedEnv, {
                        catalog: dsCatalog,
                        schema: dsSchema,
                        table: dsTable,
                        classification: dsClass,
                        allowed_columns: dsCols
                          .split(",")
                          .map((s) => s.trim())
                          .filter(Boolean),
                        export_enabled: dsExport,
                        status: "approved",
                      })
                    ),
                })
              }
            >
              {t(locale, "governance.ds_save")}
            </button>
          </div>
          {datasets.length === 0 ? (
            <p className="section-subtitle">{t(locale, "governance.no_datasets")}</p>
          ) : (
            <table className="data-table">
              <tbody>
                {datasets.map((d) => (
                  <tr key={`${d.catalog}.${d.schema}.${d.table}`}>
                    <td className="mono">{`${d.catalog}.${d.schema}.${d.table}`}</td>
                    <td>{d.classification}</td>
                    <td>
                      <span className="badge">{d.status}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </article>

        <article className="panel-card">
          <h3 className="panel-card-title">{t(locale, "governance.workloads_title")}</h3>
          <div className="form-grid">
            <div className="form-field">
              <label htmlFor="wl-app-id">{t(locale, "governance.wl_app_id")}</label>
              <input
                id="wl-app-id"
                className="text-input mono"
                value={wlAppId}
                onChange={(e) => setWlAppId(e.target.value)}
                disabled={!canApproveAccess}
              />
            </div>
            <div className="form-field">
              <label htmlFor="wl-principal">{t(locale, "governance.wl_principal")}</label>
              <input
                id="wl-principal"
                className="text-input mono"
                value={wlPrincipal}
                onChange={(e) => setWlPrincipal(e.target.value)}
                disabled={!canApproveAccess}
              />
            </div>
          </div>
          <div className="form-field">
            <label htmlFor="wl-datasets">{t(locale, "governance.wl_datasets")}</label>
            <input
              id="wl-datasets"
              className="text-input mono"
              value={wlDatasets}
              onChange={(e) => setWlDatasets(e.target.value)}
              disabled={!canApproveAccess}
            />
          </div>
          <div>
            <button
              type="button"
              className="btn btn-primary"
              disabled={!canApproveAccess || !wlAppId.trim() || !wlPrincipal.trim()}
              onClick={() =>
                setPendingOp({
                  label: `${t(locale, "governance.wl_register")} (${wlAppId})`,
                  run: () =>
                    runAction(() =>
                      api.createWorkload(selectedEnv, {
                        entra_app_id: wlAppId.trim(),
                        uc_principal: wlPrincipal.trim(),
                        allowed_datasets: wlDatasets
                          .split(",")
                          .map((s) => s.trim())
                          .filter(Boolean),
                      })
                    ),
                })
              }
            >
              {t(locale, "governance.wl_register")}
            </button>
          </div>
          {workloads.length === 0 ? (
            <p className="section-subtitle">{t(locale, "governance.no_workloads")}</p>
          ) : (
            <table className="data-table">
              <tbody>
                {workloads.map((w) => (
                  <tr key={w.workload_id}>
                    <td className="mono">{w.entra_app_id}</td>
                    <td className="mono">{w.uc_principal}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-danger"
                        disabled={!canApproveAccess}
                        onClick={() =>
                          setPendingOp({
                            label: `${t(locale, "governance.wl_revoke")} (${w.workload_id})`,
                            run: () =>
                              runAction(() => api.revokeWorkload(selectedEnv, w.workload_id)),
                          })
                        }
                      >
                        {t(locale, "governance.wl_revoke")}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </article>
      </div>

      <article className="panel-card" style={{ marginTop: 18 }}>
        <h3 className="panel-card-title">{t(locale, "governance.quotas_title")}</h3>
        <div className="form-grid">
          <div className="form-field">
            <label htmlFor="q-queries">{t(locale, "governance.quota_queries")}</label>
            <input
              id="q-queries"
              type="number"
              className="text-input"
              value={qQueries}
              onChange={(e) => setQQueries(e.target.value)}
              disabled={!canApproveAccess}
            />
          </div>
          <div className="form-field">
            <label htmlFor="q-exports">{t(locale, "governance.quota_exports")}</label>
            <input
              id="q-exports"
              type="number"
              className="text-input"
              value={qExports}
              onChange={(e) => setQExports(e.target.value)}
              disabled={!canApproveAccess}
            />
          </div>
          <div className="form-field">
            <label htmlFor="q-warehouse">{t(locale, "governance.quota_warehouse")}</label>
            <input
              id="q-warehouse"
              type="number"
              className="text-input"
              value={qWarehouse}
              onChange={(e) => setQWarehouse(e.target.value)}
              disabled={!canApproveAccess}
            />
          </div>
          <div className="form-field">
            <label htmlFor="q-timeout">{t(locale, "governance.quota_timeout")}</label>
            <input
              id="q-timeout"
              type="number"
              className="text-input"
              value={qTimeout}
              onChange={(e) => setQTimeout(e.target.value)}
              disabled={!canApproveAccess}
            />
          </div>
        </div>
        <div>
          <button
            type="button"
            className="btn btn-primary"
            disabled={!canApproveAccess}
            onClick={() =>
              setPendingOp({
                label: t(locale, "governance.quotas_save"),
                run: () =>
                  runAction(() =>
                    api.updateQuotas(selectedEnv, {
                      max_concurrent_queries_per_caller: Number(qQueries),
                      max_concurrent_exports_per_caller: Number(qExports),
                      warehouse_max_concurrency: Number(qWarehouse),
                      default_query_timeout_seconds: Number(qTimeout),
                    })
                  ),
              })
            }
          >
            {t(locale, "governance.quotas_save")}
          </button>
        </div>
      </article>

      <ConfirmModal
        open={pendingOp !== null}
        locale={locale}
        environment={selectedEnv}
        actionLabel={pendingOp ? pendingOp.label : ""}
        onConfirm={async () => {
          const op = pendingOp;
          setPendingOp(null);
          if (op) await op.run();
        }}
        onCancel={() => setPendingOp(null)}
      />
    </section>
  );
}
