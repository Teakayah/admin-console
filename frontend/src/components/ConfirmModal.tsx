import type { Locale } from "../types";
import { t } from "../i18n";

interface ConfirmModalProps {
  open: boolean;
  locale: Locale;
  environment: string;
  actionLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
}

export function ConfirmModal({
  open,
  locale,
  environment,
  actionLabel,
  onConfirm,
  onCancel,
}: ConfirmModalProps) {
  if (!open) return null;

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-modal-title"
    >
      <div className="modal-dialog">
        <h2 id="confirm-modal-title" className="panel-card-title">
          {t(locale, "modal.confirm_title")}
        </h2>
        <dl className="meta-list">
          <dt>{t(locale, "modal.confirm_env")}</dt>
          <dd>{environment}</dd>
          <dt>{t(locale, "modal.confirm_action")}</dt>
          <dd>{actionLabel}</dd>
        </dl>
        <p className="section-subtitle">{t(locale, "modal.confirm_warning")}</p>
        <div className="row-actions">
          <button
            type="button"
            className="btn btn-primary"
            data-testid="confirm-dispatch-btn"
            onClick={onConfirm}
          >
            {t(locale, "modal.confirm_proceed")}
          </button>
          <button
            type="button"
            className="btn"
            data-testid="cancel-dispatch-btn"
            onClick={onCancel}
          >
            {t(locale, "modal.confirm_cancel")}
          </button>
        </div>
      </div>
    </div>
  );
}
