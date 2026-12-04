-- Operational memory for the manager-support agent.
-- Does not alter brasaland_knowledge, public.telemetry_events, or reporting.
-- Apply with psql or the Supabase SQL editor. The agent does not run this file.

create schema if not exists agent_memory;

revoke all on schema agent_memory from public;

create table if not exists agent_memory.proposals (
    proposal_id uuid primary key,
    session_id text not null,
    operation text not null,
    location_key text not null,
    category text not null,
    subject_key text not null,
    subject_display text not null,
    proposed_text text not null,
    language text not null,
    rationale text not null,
    target_memory_id uuid null,
    verification_status text not null,
    verification_ref text null,
    status text not null,
    supersedes_proposal_id uuid null,
    origin_trace_id text not null,
    created_at timestamptz not null,
    updated_at timestamptz not null,
    pending_until timestamptz not null,
    constraint proposals_operation_check check (operation in ('create', 'supersede')),
    constraint proposals_category_check check (
        category in (
            'hours',
            'suppliers',
            'known_incidents',
            'procedure_exceptions',
            'communication_preferences'
        )
    ),
    constraint proposals_language_check check (language in ('en', 'es')),
    constraint proposals_verification_check check (
        verification_status in ('unverified', 'source_supported', 'verified')
    ),
    constraint proposals_status_check check (
        status in ('pending', 'approved', 'rejected', 'edited', 'discarded')
    )
);

create unique index if not exists proposals_one_pending_session
    on agent_memory.proposals (session_id)
    where status = 'pending';

create table if not exists agent_memory.decisions (
    decision_id uuid primary key,
    proposal_id uuid not null,
    session_id text not null,
    actor_id text null,
    actor_type text not null,
    outcome text not null,
    trace_id text not null,
    decided_at timestamptz not null,
    constraint decisions_actor_type_check check (
        actor_type in ('unauthenticated_session', 'staff')
    ),
    constraint decisions_outcome_check check (
        outcome in ('approve', 'reject', 'edit', 'ambiguous', 'discard')
    )
);

create table if not exists agent_memory.memories (
    memory_id uuid primary key,
    location_key text not null,
    category text not null,
    subject_key text not null,
    subject_display text not null,
    fact_text text not null,
    language text not null,
    status text not null,
    verification_status text not null,
    verification_ref text null,
    verification_process text null,
    verification_updated_at timestamptz null,
    proposal_id uuid null,
    origin_trace_id text not null,
    approved_session_id text not null,
    actor_id text null,
    actor_type text not null,
    approved_at timestamptz not null,
    created_at timestamptz not null,
    updated_at timestamptz not null,
    version integer not null,
    supersedes_memory_id uuid null,
    superseded_by_memory_id uuid null,
    review_due_at timestamptz null,
    expires_at timestamptz null,
    constraint memories_location_check check (
        location_key in (
            'Brasaland El Poblado',
            'Brasaland Laureles',
            'Brasaland Envigado',
            'Brasaland Sabaneta',
            'Brasaland Usaquén',
            'Brasaland Chapinero',
            'Brasaland Zona Rosa',
            'Brasaland Granada',
            'Brasaland Ciudad Jardín',
            'Brasaland Unicentro',
            'Brasaland Brickell',
            'Brasaland Coral Gables',
            'Brasaland Downtown',
            'Brasaland International Drive'
        )
    ),
    constraint memories_category_check check (
        category in (
            'hours',
            'suppliers',
            'known_incidents',
            'procedure_exceptions',
            'communication_preferences'
        )
    ),
    constraint memories_language_check check (language in ('en', 'es')),
    constraint memories_status_check check (status in ('active', 'superseded', 'expired')),
    constraint memories_verification_check check (
        verification_status in ('unverified', 'source_supported', 'verified')
    ),
    constraint memories_verification_process_check check (
        verification_process is null
        or verification_process = 'authoritative_manual_reconfirmation'
    ),
    constraint memories_verification_state_check check (
        (
            verification_status = 'unverified'
            and verification_process is null
        )
        or (
            verification_status = 'source_supported'
            and verification_process is null
            and verification_ref is not null
        )
        or (
            verification_status = 'verified'
            and verification_process is not null
            and verification_process = 'authoritative_manual_reconfirmation'
            and verification_ref is not null
        )
    ),
    constraint memories_actor_type_check check (
        actor_type in ('unauthenticated_session', 'staff')
    )
);

create unique index if not exists memories_one_active_subject
    on agent_memory.memories (location_key, category, subject_key)
    where status = 'active';

create table if not exists agent_memory.audit_events (
    event_id uuid primary key,
    occurred_at timestamptz not null,
    event_type text not null,
    proposal_id uuid null,
    memory_id uuid null,
    session_id text null,
    actor_id text null,
    actor_type text null,
    outcome text not null,
    reason_code text null
);

create table if not exists agent_memory.consolidations (
    consolidation_id uuid primary key,
    location_key text not null,
    category text not null,
    subject_key text not null,
    trigger text not null,
    action text not null,
    source_memory_id uuid null,
    result_memory_id uuid null,
    proposal_id uuid null,
    started_at timestamptz not null,
    finished_at timestamptz not null,
    constraint consolidations_trigger_check check (trigger in ('approval', 'review')),
    constraint consolidations_action_check check (
        action in ('created', 'superseded', 'expired', 'noop')
    )
);

revoke all on table agent_memory.proposals from public;
revoke all on table agent_memory.decisions from public;
revoke all on table agent_memory.memories from public;
revoke all on table agent_memory.audit_events from public;
revoke all on table agent_memory.consolidations from public;
