-- Anantam OS core schema (PostgreSQL). Append-only where it matters: facts, events, audit.
-- Not yet applied anywhere: runs on the Oracle core in week 1.

CREATE SCHEMA IF NOT EXISTS vault;   -- participants and guardian consents; encrypted volume; never sent to outside AI

CREATE TABLE people (
  id            uuid PRIMARY KEY,
  display_name  text NOT NULL,
  roles         text[] NOT NULL DEFAULT '{}',
  whatsapp      text, telegram text, email text,
  created_at    timestamptz NOT NULL DEFAULT now()
  -- deliberately no availability/workload fields for the founder
);

CREATE TABLE grants (
  id          uuid PRIMARY KEY,
  person_id   uuid NOT NULL REFERENCES people(id),
  permission  text NOT NULL,
  granted_by  uuid REFERENCES people(id),
  valid_from  timestamptz,
  valid_to    timestamptz,
  reason      text NOT NULL DEFAULT '',
  revoked_at  timestamptz
);

CREATE TABLE organisations (
  id              uuid PRIMARY KEY,
  name            text NOT NULL,
  kind            text NOT NULL,          -- school, ngo, company, funder, media, government, network
  website         text,
  source_url      text NOT NULL,          -- where we found it (public sources only)
  do_not_contact  boolean NOT NULL DEFAULT false,
  stage           text NOT NULL DEFAULT 'discovered'
);

CREATE TABLE contacts (
  id               uuid PRIMARY KEY,
  organisation_id  uuid NOT NULL REFERENCES organisations(id),
  role             text,
  public_email     text,                  -- only addresses the organisation publishes
  source_url       text NOT NULL,
  do_not_contact   boolean NOT NULL DEFAULT false
);

CREATE TABLE activities (
  id              uuid PRIMARY KEY,
  description     text NOT NULL,
  on_date         date NOT NULL,
  status          text NOT NULL CHECK (status IN ('expected','held','cancelled','postponed')),
  organisation_id uuid REFERENCES organisations(id),
  reminders_sent  int NOT NULL DEFAULT 0,
  muted           boolean NOT NULL DEFAULT false
);

CREATE TABLE submissions (
  id           uuid PRIMARY KEY,
  sender       uuid REFERENCES people(id),
  channel      text NOT NULL,
  text         text,
  received_at  timestamptz NOT NULL DEFAULT now(),
  activity_id  uuid REFERENCES activities(id)
);

CREATE TABLE media_assets (
  id             uuid PRIMARY KEY,
  submission_id  uuid REFERENCES submissions(id),
  sha256         text NOT NULL,
  storage_path   text NOT NULL,
  generated      boolean NOT NULL DEFAULT false,   -- AI-generated assets can never illustrate a real activity
  faces_detected int NOT NULL DEFAULT 0
);

CREATE TABLE facts (
  id             uuid PRIMARY KEY,
  subject        text NOT NULL,
  kind           text NOT NULL,
  value          jsonb NOT NULL,
  source         text NOT NULL,
  writer         text NOT NULL,
  status         text NOT NULL CHECK (status IN ('asserted','sourced','verified','superseded','disputed','retracted')),
  sensitivity    text NOT NULL CHECK (sensitivity IN ('public','internal','confidential','participant')),
  claim_level    smallint CHECK (claim_level BETWEEN 1 AND 5),
  approximate    boolean NOT NULL DEFAULT false,
  route          text,
  model_version  text,
  supersedes     uuid REFERENCES facts(id),
  valid_from     timestamptz NOT NULL DEFAULT now(),
  recorded_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX facts_subject_kind ON facts(subject, kind);

CREATE TABLE events (
  id              uuid PRIMARY KEY,
  type            text NOT NULL,
  source          text NOT NULL,
  subjects        text[] NOT NULL DEFAULT '{}',
  payload         jsonb NOT NULL DEFAULT '{}',
  sensitivity     text NOT NULL,
  depth           smallint NOT NULL DEFAULT 0,
  correlation_id  uuid NOT NULL,
  causation_id    uuid,
  occurred_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE decisions (
  id          uuid PRIMARY KEY,
  title       text NOT NULL,
  decided_by  uuid REFERENCES people(id),
  readback    text NOT NULL,             -- the one-line read-back the decider confirmed
  decided_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE approvals (
  id           uuid PRIMARY KEY,
  object_type  text NOT NULL,            -- post, campaign, application, ...
  object_id    uuid NOT NULL,
  approver     uuid NOT NULL REFERENCES people(id),
  via_grant    uuid REFERENCES grants(id),
  result       text NOT NULL CHECK (result IN ('approved','edited','rejected')),
  reason       text,
  at           timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE jobs (
  id           uuid PRIMARY KEY,
  capability   text NOT NULL,
  sensitivity  text NOT NULL,
  priority     text NOT NULL CHECK (priority IN ('interactive','deadline','batch','overnight')),
  lane         text NOT NULL DEFAULT 'free_pool',   -- free_pool | claude_lane | worker
  status       text NOT NULL DEFAULT 'queued',
  reason       text,
  created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE routes (
  name             text PRIMARY KEY,
  provider         text NOT NULL,
  model            text NOT NULL,
  family           text NOT NULL,
  capabilities     text[] NOT NULL,
  allowed_classes  text[] NOT NULL,
  daily_requests   int,
  paid             boolean NOT NULL DEFAULT false,
  enabled          boolean NOT NULL DEFAULT true,
  CHECK (NOT (paid AND enabled))          -- a paid route can never be enabled from the database
);

CREATE TABLE quota_counters (
  route         text NOT NULL REFERENCES routes(name),
  provider_day  date NOT NULL,
  used          int NOT NULL DEFAULT 0,
  PRIMARY KEY (route, provider_day)
);

CREATE TABLE audit_log (
  id      bigserial PRIMARY KEY,
  actor   text NOT NULL,
  action  text NOT NULL,
  target  text NOT NULL,
  result  text NOT NULL,
  reason  text NOT NULL DEFAULT '',
  at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE vault.participants (
  id            uuid PRIMARY KEY,
  first_name    text NOT NULL,
  class         text,
  school_id     uuid,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE vault.media_permissions (
  id              uuid PRIMARY KEY,
  participant_id  uuid REFERENCES vault.participants(id),
  person_id       uuid REFERENCES people(id),       -- for adults
  scopes          text[] NOT NULL,                   -- internal, website, social, press
  name_allowed    boolean NOT NULL DEFAULT false,
  valid_to        date,
  form_image_path text NOT NULL,
  withdrawn_at    timestamptz
);

-- Append-only enforcement for the ledger tables.
CREATE OR REPLACE FUNCTION forbid_update_delete() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'append-only table: %', TG_TABLE_NAME; END; $$ LANGUAGE plpgsql;
CREATE TRIGGER facts_append_only BEFORE UPDATE OR DELETE ON facts FOR EACH ROW EXECUTE FUNCTION forbid_update_delete();
CREATE TRIGGER events_append_only BEFORE UPDATE OR DELETE ON events FOR EACH ROW EXECUTE FUNCTION forbid_update_delete();
CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE ON audit_log FOR EACH ROW EXECUTE FUNCTION forbid_update_delete();
