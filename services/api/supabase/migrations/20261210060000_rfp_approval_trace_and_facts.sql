-- Trace rows and structured section facts for Part 3.
-- Adds a nullable idempotency key to approval_decisions.
-- Does not UPDATE or DELETE existing ticket, section, or decision rows.

alter table rfp_intake.approval_decisions
    add column if not exists idempotency_key text null;

create unique index if not exists approval_decisions_idempotency_key_idx
    on rfp_intake.approval_decisions (idempotency_key);

create table if not exists rfp_intake.approval_traces (
    trace_id uuid primary key,
    ticket_id uuid not null references rfp_intake.tickets (ticket_id),
    department_id text not null,
    thread_id text not null,
    node text not null,
    actor text not null,
    status text not null,
    started_at timestamptz not null,
    finished_at timestamptz not null,
    input_summary jsonb not null,
    output_summary jsonb not null,
    idempotency_key text not null,
    constraint approval_traces_node_check check (
        node in ('present', 'apply_decision', 'regenerate')
    ),
    constraint approval_traces_status_check check (
        status in ('interrupted', 'completed', 'failed')
    ),
    constraint approval_traces_department_id_check check (
        department_id in (
            'marketing',
            'operaciones',
            'procurement',
            'training'
        )
    ),
    constraint approval_traces_idempotency_key_key unique (idempotency_key)
);

create index if not exists approval_traces_ticket_started_idx
    on rfp_intake.approval_traces (ticket_id, started_at, trace_id);

create table if not exists rfp_intake.section_facts (
    fact_id uuid primary key,
    ticket_id uuid not null references rfp_intake.tickets (ticket_id),
    department_id text not null,
    draft_sha256 text not null,
    fact_key text not null,
    field text not null,
    status text not null,
    currency text null,
    unit_basis text null,
    amount numeric null,
    quantity numeric null,
    span_start integer null,
    span_end integer null,
    span_text text null,
    absent_reason text null,
    handoff_sourced boolean null,
    extractor text not null,
    created_at timestamptz not null,
    constraint section_facts_department_id_check check (
        department_id in (
            'marketing',
            'operaciones',
            'procurement',
            'training'
        )
    ),
    constraint section_facts_status_check check (
        status in ('present', 'absent')
    ),
    constraint section_facts_field_check check (
        field in (
            'price_per_cover',
            'price_per_event',
            'ingredient_cost',
            'setup_lead_time',
            'offer_validity'
        )
    ),
    constraint section_facts_version_key unique (
        ticket_id,
        department_id,
        draft_sha256,
        fact_key
    )
);

create index if not exists section_facts_current_idx
    on rfp_intake.section_facts (ticket_id, department_id, draft_sha256);
