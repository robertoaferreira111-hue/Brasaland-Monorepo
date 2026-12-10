-- Stores the compiled proposal on the one final_documents row per ticket.
-- Nullable adds. Does not UPDATE or DELETE existing ticket, section,
-- decision, fact, or document rows.

alter table rfp_intake.final_documents
    add column if not exists document_markdown text null;

alter table rfp_intake.final_documents
    add column if not exists content_sha256 text null;

alter table rfp_intake.final_documents
    add column if not exists value_source text null;
