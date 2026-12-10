"use client";

import { useCallback, useEffect, useState } from "react";
import ApiLink from "@/components/ApiLink";
import RfpApprovalPanel from "@/components/RfpApprovalPanel";
import RfpStatusBadge from "@/components/RfpStatusBadge";
import { useRfpPolling } from "@/hooks/useRfpPolling";
import {
  approvalProgressLabel,
  hasCeoRejection,
  hasSectionRejection,
} from "@/lib/rfpApprovalDisplay";
import {
  displayList,
  displayValue,
  formatTimestamp,
  NOT_STATED,
  readabilitySummary,
  rfpDetailSections,
} from "@/lib/rfpDisplay";
import { getRfpTicket, type RfpTicketDetail } from "@/services/rfp";

export default function RfpTicketDetailView({ ticketId }: { ticketId: string }) {
  const [ticket, setTicket] = useState<RfpTicketDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const data = await getRfpTicket(ticketId);
    setTicket(data);
    setError(null);
  }, [ticketId]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      try {
        await load();
      } catch (err) {
        if (!cancelled) {
          setTicket(null);
          setError(
            err instanceof Error ? err.message : "Ticket could not be loaded.",
          );
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [load]);

  useRfpPolling(Boolean(ticket) && !error, ticket, load);

  if (loading && !ticket) {
    return (
      <p className="status-line" role="status">
        Loading ticket…
      </p>
    );
  }

  if (error && !ticket) {
    return (
      <div className="message message-error" role="alert">
        <p>{error}</p>
        <p className="recovery-hint">
          <ApiLink href="/rfp">Back to RFP tickets</ApiLink>
        </p>
      </div>
    );
  }

  if (!ticket) {
    return (
      <p className="message" role="status">
        Ticket not found.
      </p>
    );
  }

  const sections = rfpDetailSections(ticket);
  const meta = ticket.metadata;
  const payload = ticket.synthesizer_payload;
  const byDepartment =
    payload?.by_department && payload.by_department.length > 0
      ? payload.by_department
      : null;

  return (
    <div className="rfp-detail">
      {error && (
        <p className="message message-error" role="alert">
          Live refresh failed: {error}
        </p>
      )}

      <section className="panel" aria-labelledby="rfp-detail-status">
        <h2 id="rfp-detail-status">Status</h2>
        <p>
          <RfpStatusBadge
            status={ticket.status}
            pipeline_error={ticket.pipeline_error}
            stalled={ticket.stalled}
          />
        </p>
        <dl className="rfp-meta-grid">
          <div>
            <dt>Ticket id</dt>
            <dd>
              <code>{ticket.ticket_id}</code>
            </dd>
          </div>
          <div>
            <dt>Uploaded</dt>
            <dd>{formatTimestamp(ticket.created_at)}</dd>
          </div>
          <div>
            <dt>Updated</dt>
            <dd>{formatTimestamp(ticket.updated_at)}</dd>
          </div>
          {(ticket.status === "waiting_for_approval" || ticket.status === "done") && (
            <div>
              <dt>Approval progress</dt>
              <dd>{approvalProgressLabel(ticket.approval_progress)}</dd>
            </div>
          )}
        </dl>
        {hasCeoRejection(ticket.approval_progress) && (
          <p className="message message-error" role="alert">
            Blocked: CEO rejection.
          </p>
        )}
        {hasSectionRejection(ticket.approval_progress) && (
          <p className="message message-error" role="alert">
            Blocked: a department section was rejected.
          </p>
        )}
      </section>

      <RfpApprovalPanel ticket={ticket} onTicketChanged={load} />

      {sections.includes("progress") && (
        <p className="message" role="status">
          Intake is in progress. This page updates automatically until a terminal
          result arrives.
        </p>
      )}

      {sections.includes("stalled_warning") && (
        <div className="message message-error rfp-stalled-warning" role="alert">
          <p>
            <strong>Processing appears stuck.</strong> The ticket is still
            analyzing with no recorded pipeline error past the stall threshold.
          </p>
          <p className="recovery-hint">
            Reprocessing is available from the CLI only (
            <code>scripts/rfp_intake_reprocess.py</code>), not from this UI.
          </p>
        </div>
      )}

      {sections.includes("pipeline_failure") && (
        <section className="panel" aria-labelledby="rfp-fail-heading">
          <h2 id="rfp-fail-heading">Pipeline failure</h2>
          <p role="alert" className="message message-error">
            {displayValue(ticket.pipeline_error)}
          </p>
          <p className="status-line">
            Failed at: {formatTimestamp(ticket.pipeline_failed_at)}
          </p>
        </section>
      )}

      {sections.includes("discarded") && (
        <section className="panel" aria-labelledby="rfp-discard-heading">
          <h2 id="rfp-discard-heading">Discarded</h2>
          <p>
            Classifier reason:{" "}
            {displayValue(meta?.classifier_reason)}
          </p>
          <p className="status-line">
            No department analysis was performed for this document.
          </p>
          <p className="status-line">
            Discarded at: {formatTimestamp(ticket.discarded_at)}
          </p>
        </section>
      )}

      {sections.includes("metadata") && (
        <section className="panel" aria-labelledby="rfp-meta-heading">
          <h2 id="rfp-meta-heading">Extracted metadata</h2>
          <dl className="rfp-meta-grid">
            <div>
              <dt>Client</dt>
              <dd>{displayValue(meta?.client_name)}</dd>
            </div>
            <div>
              <dt>Location</dt>
              <dd>{displayValue(meta?.location)}</dd>
            </div>
            <div>
              <dt>Service type</dt>
              <dd>{displayValue(meta?.service_type)}</dd>
            </div>
            <div>
              <dt>Deadline</dt>
              <dd>{displayValue(meta?.deadline)}</dd>
            </div>
            <div>
              <dt>Budget range</dt>
              <dd>{displayValue(meta?.budget_range)}</dd>
            </div>
            <div>
              <dt>Scope</dt>
              <dd>{displayValue(meta?.scope)}</dd>
            </div>
            <div>
              <dt>Departments needed</dt>
              <dd>{displayList(meta?.departments_needed)}</dd>
            </div>
            <div>
              <dt>Classifier confidence</dt>
              <dd>
                {meta?.classifier_confidence == null
                  ? NOT_STATED
                  : String(meta.classifier_confidence)}
              </dd>
            </div>
            <div className="span-2">
              <dt>Readability scores</dt>
              <dd>{readabilitySummary(meta?.readability_scores)}</dd>
            </div>
          </dl>
        </section>
      )}

      {sections.includes("summary") && (
        <section className="panel" aria-labelledby="rfp-summary-heading">
          <h2 id="rfp-summary-heading">Marketing summary</h2>
          {payload?.low_classifier_confidence && (
            <p className="message" role="status">
              Low classifier confidence
              {payload.classifier_confidence != null
                ? ` (${payload.classifier_confidence})`
                : ""}
              . Review carefully before acting on this intake.
            </p>
          )}
          <p>{displayValue(ticket.synthesizer_summary || payload?.summary)}</p>
          <dl className="rfp-meta-grid">
            <div>
              <dt>Effort / readability estimate</dt>
              <dd>{displayValue(payload?.readability_estimate)}</dd>
            </div>
            <div>
              <dt>Routing next</dt>
              <dd>{displayValue(payload?.routing_next)}</dd>
            </div>
            <div>
              <dt>Completed at</dt>
              <dd>{formatTimestamp(ticket.intake_complete_at)}</dd>
            </div>
          </dl>
        </section>
      )}

      {sections.includes("contradictions") && (
        <section className="panel" aria-labelledby="rfp-contradictions">
          <h2 id="rfp-contradictions">Surfaced contradictions</h2>
          <p className="status-line">
            Part 1 surfaces conflicts only; they are not resolved here.
          </p>
          <ul className="rfp-contradiction-list">
            {(payload?.contradictions ?? []).map((item, index) => (
              <li key={index}>
                <code>{JSON.stringify(item)}</code>
              </li>
            ))}
          </ul>
        </section>
      )}

      {sections.includes("departments") && (
        <section className="panel" aria-labelledby="rfp-depts-heading">
          <h2 id="rfp-depts-heading">Per-department needs</h2>
          {byDepartment ? (
            <div className="rfp-dept-stack">
              {byDepartment.map((row, index) => (
                <article
                  key={`${row.department ?? "dept"}-${index}`}
                  className="rfp-dept-card"
                >
                  <h3>{displayValue(row.department)}</h3>
                  <p>
                    <strong>Contact:</strong> {displayValue(row.contact)}
                  </p>
                  <p>
                    <strong>Needs:</strong>{" "}
                    {row.needs && row.needs.length > 0
                      ? row.needs.join("; ")
                      : NOT_STATED}
                  </p>
                  <p>
                    <strong>Open questions:</strong>{" "}
                    {row.open_questions && row.open_questions.length > 0
                      ? row.open_questions.join("; ")
                      : NOT_STATED}
                  </p>
                </article>
              ))}
            </div>
          ) : ticket.departments.length > 0 ? (
            <div className="rfp-dept-stack">
              {ticket.departments.map((section) => (
                <article
                  key={section.department_id}
                  className="rfp-dept-card"
                >
                  <h3>{section.department_id}</h3>
                  <p>
                    <strong>Contact:</strong>{" "}
                    {displayValue(section.suggested_contact_role)}
                  </p>
                  <p>
                    <strong>Key aspects:</strong>{" "}
                    {section.key_aspects.length > 0
                      ? section.key_aspects.join("; ")
                      : NOT_STATED}
                  </p>
                  <p>
                    <strong>Open questions:</strong>{" "}
                    {section.open_questions.length > 0
                      ? section.open_questions.join("; ")
                      : NOT_STATED}
                  </p>
                </article>
              ))}
            </div>
          ) : (
            <p className="status-line">{NOT_STATED}</p>
          )}
        </section>
      )}

      <p className="status-line">
        <ApiLink href="/rfp">← All RFP tickets</ApiLink>
      </p>
    </div>
  );
}
