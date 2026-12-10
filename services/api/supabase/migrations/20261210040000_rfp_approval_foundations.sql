-- Part 3 approval foundations.
-- Extends the approval_status check, and adds append-only decision history,
-- one final document per ticket, and attributed manual annual values.
-- Does not UPDATE or DELETE existing ticket, metadata, or section rows.

alter table rfp_intake.department_sections
    drop constraint if exists department_sections_approval_status_check;

alter table rfp_intake.department_sections
    add constraint department_sections_approval_status_check check (
        approval_status is null
        or approval_status in (
            'pending',
            'approved',
            'rejected',
            'changes_requested'
        )
    );

create table if not exists rfp_intake.approval_decisions (
    decision_id uuid primary key,
    ticket_id uuid not null references rfp_intake.tickets (ticket_id),
    department_id text null,
    decision text not null,
    actor text not null,
    comment text null,
    created_at timestamptz not null,
    constraint approval_decisions_decision_check check (
        decision in ('approved', 'rejected', 'changes_requested')
    ),
    constraint approval_decisions_department_id_check check (
        department_id is null
        or department_id in (
            'marketing',
            'operaciones',
            'procurement',
            'training'
        )
    )
);

create index if not exists approval_decisions_ticket_created_idx
    on rfp_intake.approval_decisions (ticket_id, created_at);

create or replace function rfp_intake.approval_decisions_reject_mutation()
returns trigger
language plpgsql
as $$
begin
    raise exception 'rfp_intake.approval_decisions is append-only';
end;
$$;

drop trigger if exists approval_decisions_append_only
    on rfp_intake.approval_decisions;

create trigger approval_decisions_append_only
    before update or delete on rfp_intake.approval_decisions
    for each row
    execute function rfp_intake.approval_decisions_reject_mutation();

create table if not exists rfp_intake.final_documents (
    ticket_id uuid primary key references rfp_intake.tickets (ticket_id),
    sections jsonb not null,
    total_estimated_value numeric null,
    generated_at timestamptz not null
);

create table if not exists rfp_intake.manual_annual_values (
    record_id uuid primary key,
    ticket_id uuid not null references rfp_intake.tickets (ticket_id),
    amount_usd numeric not null,
    actor text not null,
    recorded_at timestamptz not null,
    constraint manual_annual_values_amount_usd_check check (amount_usd >= 0)
);

create index if not exists manual_annual_values_ticket_recorded_idx
    on rfp_intake.manual_annual_values (ticket_id, recorded_at);
