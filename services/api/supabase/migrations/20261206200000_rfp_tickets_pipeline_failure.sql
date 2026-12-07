-- Additive failure fields for RFP intake background jobs (Milestone 9 Part 1).
-- Does not alter statuses: tickets stay analyzing when a pipeline crash is recorded.
-- Apply with psql or the Supabase SQL editor. The API does not run this file.

alter table rfp_intake.tickets
    add column if not exists pipeline_error text null;

alter table rfp_intake.tickets
    add column if not exists pipeline_failed_at timestamptz null;
