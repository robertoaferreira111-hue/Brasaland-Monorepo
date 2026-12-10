-- Arbitration records, the annual value a CEO decision was given for,
-- and coordinator rows in the existing trace table.
-- Does not UPDATE or DELETE existing ticket, section, decision, or fact rows.

alter table rfp_intake.approval_decisions
    add column if not exists annual_value_usd numeric(14, 2) null;

alter table rfp_intake.approval_traces
    drop constraint if exists approval_traces_node_check;

alter table rfp_intake.approval_traces
    add constraint approval_traces_node_check check (
        node in (
            'present',
            'apply_decision',
            'regenerate',
            'assess',
            'arbitrate',
            'ceo_gate',
            'readiness'
        )
    );

alter table rfp_intake.approval_traces
    drop constraint if exists approval_traces_department_id_check;

alter table rfp_intake.approval_traces
    add constraint approval_traces_department_id_check check (
        department_id in (
            'marketing',
            'operaciones',
            'procurement',
            'training',
            'coordinator'
        )
    );

create table if not exists rfp_intake.arbitration_records (
    record_id uuid primary key,
    ticket_id uuid not null references rfp_intake.tickets (ticket_id),
    trigger_id text not null,
    outcome text not null,
    evidence jsonb not null,
    arbiter text not null,
    actor text not null,
    resolution text not null,
    round integer not null,
    escalated boolean not null default false,
    escalated_to text null,
    idempotency_key text not null,
    created_at timestamptz not null,
    constraint arbitration_records_trigger_check check (
        trigger_id in (
            'cost-vs-feasibility',
            'setup-sla-breach',
            'ceo-threshold'
        )
    ),
    constraint arbitration_records_outcome_check check (
        outcome in ('fired', 'not_fired', 'not_evaluable')
    ),
    constraint arbitration_records_resolution_check check (
        resolution in (
            'none',
            'request_changes',
            'unresolved_escalated',
            'blocked_rejection',
            'awaiting_ceo',
            'ceo_rejected'
        )
    ),
    constraint arbitration_records_round_check check (round >= 0),
    constraint arbitration_records_idempotency_key_key unique (idempotency_key)
);

create index if not exists arbitration_records_ticket_trigger_idx
    on rfp_intake.arbitration_records (ticket_id, trigger_id, created_at);
