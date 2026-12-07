-- Additive Phase 4a columns for orchestrator workstreams and routing audit.
-- Does not alter tickets status checks or other schemas.

alter table rfp_intake.rfp_metadata
    add column if not exists routing_notes jsonb null;

alter table rfp_intake.department_sections
    add column if not exists section_refs jsonb not null default '[]'::jsonb;

alter table rfp_intake.department_sections
    add column if not exists prompt_context text null;
