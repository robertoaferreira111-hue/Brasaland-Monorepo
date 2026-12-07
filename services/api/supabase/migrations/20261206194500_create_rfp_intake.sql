-- RFP intake domain (Milestone 9 Part 1).
-- Does not alter brasaland_knowledge, public.telemetry_events, reporting,
-- agent_memory, job_runs, or dlq_tasks.
-- Apply with psql or the Supabase SQL editor. The API does not run this file.

create schema if not exists rfp_intake;

revoke all on schema rfp_intake from public;

create table if not exists rfp_intake.tickets (
    ticket_id uuid primary key,
    rfp_id uuid not null,
    status text not null,
    raw_pdf_path text not null,
    markdown_path text null,
    synthesizer_summary text null,
    synthesizer_payload jsonb null,
    created_at timestamptz not null,
    updated_at timestamptz not null,
    analyzing_at timestamptz null,
    discarded_at timestamptz null,
    intake_complete_at timestamptz null,
    drafting_at timestamptz null,
    under_evaluation_at timestamptz null,
    needs_human_review_at timestamptz null,
    waiting_for_approval_at timestamptz null,
    done_at timestamptz null,
    constraint tickets_status_check check (
        status in (
            'analyzing',
            'discarded',
            'intake_complete',
            'drafting',
            'under_evaluation',
            'needs_human_review',
            'waiting_for_approval',
            'done'
        )
    )
);

create index if not exists tickets_rfp_id_idx
    on rfp_intake.tickets (rfp_id);

create index if not exists tickets_status_idx
    on rfp_intake.tickets (status);

create table if not exists rfp_intake.rfp_metadata (
    ticket_id uuid primary key references rfp_intake.tickets (ticket_id),
    client_name text null,
    location text null,
    service_type text null,
    scope text null,
    deadline text null,
    budget_range text null,
    departments_needed jsonb null,
    readability_scores jsonb null,
    classifier_is_rfp boolean null,
    classifier_confidence double precision null,
    classifier_reason text null,
    classifier_detected_departments jsonb null
);

create table if not exists rfp_intake.department_sections (
    section_id uuid primary key,
    ticket_id uuid not null references rfp_intake.tickets (ticket_id),
    department_id text not null,
    key_aspects jsonb not null default '[]'::jsonb,
    open_questions jsonb not null default '[]'::jsonb,
    suggested_contact_role text null,
    draft_content text null,
    evaluation_results jsonb null,
    approval_status text null,
    approver text null,
    approved_at timestamptz null,
    constraint department_sections_department_id_check check (
        department_id in (
            'marketing',
            'operaciones',
            'procurement',
            'training'
        )
    ),
    constraint department_sections_approval_status_check check (
        approval_status is null
        or approval_status in ('pending', 'approved', 'rejected')
    ),
    constraint department_sections_ticket_department_key unique (ticket_id, department_id)
);

create index if not exists department_sections_ticket_id_idx
    on rfp_intake.department_sections (ticket_id);
