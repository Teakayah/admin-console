-- Select the dedicated catalog and schema before running these statements.
CREATE TABLE IF NOT EXISTS console_audit_log (
  event_id STRING NOT NULL, correlation_id STRING, service STRING, environment STRING,
  actor_email STRING, actor_role STRING, action STRING, resource STRING, outcome STRING,
  created_at STRING, details_json STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS ui_theme_preferences (
  id STRING NOT NULL, theme_mode STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS console_client_onboarding (
  id STRING NOT NULL, environment STRING, created_at STRING, payload_json STRING
) USING DELTA;
