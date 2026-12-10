-- Stores the internal review record beside the client proposal.
-- Nullable adds. Does not UPDATE or DELETE existing rows.

alter table rfp_intake.final_documents
    add column if not exists review_markdown text null;

alter table rfp_intake.final_documents
    add column if not exists review_sha256 text null;
