"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  CEO_ACTOR,
  formatDurationSeconds,
  outcomeLabel,
  readinessItem,
  renderMarkdownLite,
} from "@/lib/rfpApprovalDisplay";
import { formatTimestamp } from "@/lib/rfpDisplay";
import {
  getRfpApprovalOverview,
  getRfpApprovalTrace,
  getRfpFinalDocument,
  startRfpApproval,
  submitRfpCeoDecision,
  submitRfpDepartmentDecision,
  submitRfpManualAnnualValue,
  type RfpApprovalDepartment,
  type RfpApprovalOverview,
  type RfpFinalDocumentResponse,
  type RfpTicketDetail,
} from "@/services/rfp";

type Props = {
  ticket: RfpTicketDetail;
  onTicketChanged: () => Promise<void>;
};

function downloadText(filename: string, contents: string) {
  const blob = new Blob([contents], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}

function DepartmentCard({
  ticketId,
  ticketDone,
  department,
  decisions,
  busyKey,
  setBusyKey,
  onChanged,
}: {
  ticketId: string;
  ticketDone: boolean;
  department: RfpApprovalDepartment;
  decisions: RfpApprovalOverview["decisions"];
  busyKey: string | null;
  setBusyKey: (key: string | null) => void;
  onChanged: () => Promise<void>;
}) {
  const [comment, setComment] = useState("");
  const [confirmReject, setConfirmReject] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const actor = department.owner;
  const cardBusy = busyKey === `dept:${department.department_id}`;
  const terminal =
    department.approval_status === "approved" ||
    department.approval_status === "rejected";
  const canAct =
    !ticketDone &&
    department.awaiting_decision &&
    !department.regenerating &&
    !terminal;

  const history = decisions.filter(
    (row) => row.department_id === department.department_id,
  );

  async function runDecision(
    decision: "approve" | "reject" | "request_changes",
  ) {
    if (!canAct || cardBusy) return;
    if (decision === "request_changes" && !comment.trim()) {
      setError("A comment is required for request changes.");
      return;
    }
    setError(null);
    setBusyKey(`dept:${department.department_id}`);
    try {
      await submitRfpDepartmentDecision(ticketId, department.department_id, {
        decision,
        actor,
        comment: comment.trim() || undefined,
      });
      setComment("");
      setConfirmReject(false);
      await onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Decision failed.");
    } finally {
      setBusyKey(null);
    }
  }

  let stateLabel = department.approval_status || "pending";
  if (department.regenerating) stateLabel = "regenerating";
  else if (department.regeneration_error) stateLabel = "regeneration failed";
  else if (department.change_limit_reached && department.awaiting_decision) {
    stateLabel = "change-request limit reached";
  } else if (department.awaiting_decision) stateLabel = "awaiting decision";

  return (
    <article className="rfp-dept-card rfp-approval-card" data-state={stateLabel}>
      <header className="rfp-approval-card-header">
        <h3>{department.department_id}</h3>
        <p className="status-line">
          Owner: {department.owner} · Status: {stateLabel}
        </p>
      </header>

      {department.needs_human_review && (
        <p className="message" role="status">
          Needs human review (iteration cap reached in Part 2).
        </p>
      )}
      {department.change_limit_reached && (
        <p className="message message-error" role="alert">
          Change-request limit reached. Approve or reject this draft.
        </p>
      )}
      {department.regenerating && (
        <p className="message" role="status">
          Regenerating a revised draft…
        </p>
      )}
      {department.regeneration_error && (
        <div className="message message-error" role="alert">
          <p>Regeneration failed: {department.regeneration_error}</p>
          <p className="recovery-hint">
            The previous draft is still shown. Request changes again, or approve
            or reject it.
          </p>
        </div>
      )}

      <div className="rfp-markdown" aria-label={`${department.department_id} draft`}>
        {department.draft ? (
          <div
            dangerouslySetInnerHTML={{
              __html: renderMarkdownLite(department.draft),
            }}
          />
        ) : (
          <p className="status-line">No draft yet.</p>
        )}
      </div>

      <details className="rfp-eval-details">
        <summary>Stored evaluation</summary>
        <pre className="rfp-json">
          {JSON.stringify(department.evaluation ?? {}, null, 2)}
        </pre>
      </details>

      <p className="status-line rfp-actor-note">
        Recorded actor: <strong>{actor}</strong> (selected explicitly; staff
        sign-in does not map to owners).
      </p>

      {canAct ? (
        <div className="rfp-decision-controls">
          <label className="rfp-field">
            Comment
            <textarea
              value={comment}
              onChange={(event) => setComment(event.target.value)}
              rows={3}
              disabled={cardBusy}
            />
          </label>
          <div className="rfp-decision-actions">
            <button
              type="button"
              className="button"
              disabled={cardBusy}
              onClick={() => runDecision("approve")}
            >
              Approve
            </button>
            <button
              type="button"
              className="button button-secondary"
              disabled={cardBusy || department.change_limit_reached}
              onClick={() => runDecision("request_changes")}
            >
              Request changes
            </button>
            {!confirmReject ? (
              <button
                type="button"
                className="button button-danger"
                disabled={cardBusy}
                onClick={() => setConfirmReject(true)}
              >
                Reject…
              </button>
            ) : (
              <span className="rfp-confirm-reject">
                Confirm reject?
                <button
                  type="button"
                  className="button button-danger"
                  disabled={cardBusy}
                  onClick={() => runDecision("reject")}
                >
                  Yes, reject
                </button>
                <button
                  type="button"
                  className="button button-secondary"
                  disabled={cardBusy}
                  onClick={() => setConfirmReject(false)}
                >
                  Cancel
                </button>
              </span>
            )}
          </div>
        </div>
      ) : (
        <p className="status-line">
          {ticketDone
            ? "Ticket is done; decisions are closed."
            : terminal
              ? `Section is ${department.approval_status}.`
              : department.regenerating
                ? "Controls paused while regenerating."
                : "Not awaiting a decision."}
        </p>
      )}

      {error && (
        <p className="message message-error" role="alert">
          {error}
        </p>
      )}

      <details className="rfp-eval-details">
        <summary>Decision history ({history.length})</summary>
        {history.length === 0 ? (
          <p className="status-line">No decisions yet.</p>
        ) : (
          <ul className="rfp-history-list">
            {history.map((row) => (
              <li key={row.decision_id}>
                <strong>{row.decision}</strong> by {row.actor} ·{" "}
                {formatTimestamp(row.created_at)}
                {row.comment ? ` — ${row.comment}` : ""}
              </li>
            ))}
          </ul>
        )}
      </details>

      {department.approval_time_seconds != null && (
        <p className="status-line">
          Approval time: {formatDurationSeconds(department.approval_time_seconds)}
        </p>
      )}
    </article>
  );
}

export default function RfpApprovalPanel({ ticket, onTicketChanged }: Props) {
  const [overview, setOverview] = useState<RfpApprovalOverview | null>(null);
  const [document, setDocument] = useState<RfpFinalDocumentResponse | null>(null);
  const [traces, setTraces] = useState<Array<Record<string, unknown>> | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [manualAmount, setManualAmount] = useState("");
  const [ceoComment, setCeoComment] = useState("");
  const [startPending, setStartPending] = useState(false);

  const canStart =
    ticket.status === "under_evaluation" || ticket.status === "needs_human_review";
  const inApproval =
    ticket.status === "waiting_for_approval" || ticket.status === "done";

  const loadOverview = useCallback(async () => {
    if (!inApproval) {
      setOverview(null);
      setDocument(null);
      return;
    }
    const data = await getRfpApprovalOverview(ticket.ticket_id);
    setOverview(data);
    if (data.final_document.available || ticket.status === "done") {
      try {
        setDocument(await getRfpFinalDocument(ticket.ticket_id));
      } catch {
        setDocument(null);
      }
    } else {
      setDocument(null);
    }
  }, [inApproval, ticket.status, ticket.ticket_id]);

  const refreshAll = useCallback(async () => {
    setError(null);
    await onTicketChanged();
    await loadOverview();
  }, [loadOverview, onTicketChanged]);

  useEffect(() => {
    let cancelled = false;
    if (!inApproval) {
      setOverview(null);
      setLoading(false);
      return;
    }
    (async () => {
      setLoading(true);
      try {
        await loadOverview();
        if (!cancelled) setError(null);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Approval state failed to load.");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [inApproval, loadOverview]);

  const regenerating = useMemo(
    () => (overview?.departments ?? []).some((row) => row.regenerating),
    [overview],
  );

  useEffect(() => {
    if (!regenerating || !inApproval) return;
    const timer = window.setInterval(() => {
      void loadOverview().catch(() => undefined);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [regenerating, inApproval, loadOverview]);

  async function handleStart() {
    if (!canStart || startPending) return;
    setStartPending(true);
    setError(null);
    try {
      await startRfpApproval(ticket.ticket_id);
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start approval.");
    } finally {
      setStartPending(false);
    }
  }

  async function handleManualValue() {
    if (ticket.status === "done" || busyKey) return;
    setBusyKey("manual-value");
    setError(null);
    try {
      await submitRfpManualAnnualValue(ticket.ticket_id, manualAmount);
      setManualAmount("");
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not record the annual value.");
    } finally {
      setBusyKey(null);
    }
  }

  async function handleCeo(decision: "approve" | "reject") {
    if (!overview?.ceo_gate.awaiting_decision || ticket.status === "done" || busyKey) {
      return;
    }
    const amount = overview.ceo_gate.annual_value_usd;
    if (!amount) {
      setError("CEO gate is missing the annual value to confirm.");
      return;
    }
    setBusyKey("ceo");
    setError(null);
    try {
      await submitRfpCeoDecision(ticket.ticket_id, {
        decision,
        actor: CEO_ACTOR,
        annual_value_usd: amount,
        comment: ceoComment.trim() || undefined,
      });
      setCeoComment("");
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "CEO decision failed.");
    } finally {
      setBusyKey(null);
    }
  }

  async function loadTrace() {
    setBusyKey("trace");
    setError(null);
    try {
      const data = await getRfpApprovalTrace(ticket.ticket_id);
      setTraces(data.traces);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Trace failed to load.");
    } finally {
      setBusyKey(null);
    }
  }

  return (
    <section className="panel" aria-labelledby="rfp-approval-heading">
      <h2 id="rfp-approval-heading">Approval</h2>

      {canStart && (
        <div className="rfp-start-approval">
          <p className="status-line">
            This ticket is ready to enter department approval.
          </p>
          <button
            type="button"
            className="button"
            disabled={startPending}
            onClick={() => void handleStart()}
          >
            {startPending ? "Starting…" : "Start approval"}
          </button>
        </div>
      )}

      {!canStart && !inApproval && (
        <p className="status-line" role="status">
          Approval controls appear after Part 2 reaches under evaluation or needs
          human review.
        </p>
      )}

      {loading && inApproval && !overview && (
        <p className="status-line" role="status">
          Loading approval overview…
        </p>
      )}

      {error && (
        <p className="message message-error" role="alert">
          {error}
        </p>
      )}

      {overview && (
        <>
          <dl className="rfp-meta-grid">
            <div>
              <dt>Approval status</dt>
              <dd>{overview.status}</dd>
            </div>
            <div>
              <dt>Ready for final document</dt>
              <dd>{overview.ready ? "yes" : "no"}</dd>
            </div>
            <div>
              <dt>Proposal cycle time</dt>
              <dd>{formatDurationSeconds(overview.proposal_cycle_time_seconds)}</dd>
            </div>
          </dl>

          <section aria-labelledby="rfp-readiness-heading" className="rfp-subpanel">
            <h3 id="rfp-readiness-heading">Readiness checklist</h3>
            {overview.reasons.length === 0 ? (
              <p className="status-line">All readiness checks are clear.</p>
            ) : (
              <ul className="rfp-readiness-list">
                {overview.reasons.map((reason) => {
                  const item = readinessItem(reason);
                  return (
                    <li key={reason}>
                      <strong>{item.label}</strong>
                      <span className="status-line"> Clears when: {item.clears}</span>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>

          <section aria-labelledby="rfp-value-heading" className="rfp-subpanel">
            <h3 id="rfp-value-heading">Annual contract value</h3>
            {overview.annual_value.source === "unknown" || !overview.annual_value.amount_usd ? (
              <>
                <p className="status-line">Unknown</p>
                {ticket.status !== "done" && (
                  <div className="rfp-decision-controls">
                    <label className="rfp-field">
                      Manual USD amount (Camila Ospina)
                      <input
                        type="text"
                        inputMode="decimal"
                        value={manualAmount}
                        onChange={(event) => setManualAmount(event.target.value)}
                        disabled={busyKey === "manual-value"}
                      />
                    </label>
                    <button
                      type="button"
                      className="button"
                      disabled={busyKey === "manual-value" || !manualAmount.trim()}
                      onClick={() => void handleManualValue()}
                    >
                      Record manual value
                    </button>
                    <p className="status-line rfp-actor-note">
                      Recorded actor: <strong>Camila Ospina</strong>
                    </p>
                  </div>
                )}
              </>
            ) : (
              <dl className="rfp-meta-grid">
                <div>
                  <dt>Amount (USD)</dt>
                  <dd>{overview.annual_value.amount_usd}</dd>
                </div>
                <div>
                  <dt>Source</dt>
                  <dd>
                    {overview.annual_value.source}
                    {overview.annual_value.actor
                      ? ` · ${overview.annual_value.actor}`
                      : ""}
                  </dd>
                </div>
              </dl>
            )}
          </section>

          <section aria-labelledby="rfp-ceo-heading" className="rfp-subpanel">
            <h3 id="rfp-ceo-heading">CEO gate</h3>
            {overview.ceo_gate.awaiting_decision ? (
              <>
                <p className="message" role="status">
                  Pending CEO decision for exactly{" "}
                  <strong>{overview.ceo_gate.annual_value_usd} USD</strong>
                  {overview.ceo_gate.source ? ` (${overview.ceo_gate.source})` : ""}.
                  Departments may continue while this is open.
                </p>
                <p className="status-line rfp-actor-note">
                  Recorded actor: <strong>{CEO_ACTOR}</strong>
                </p>
                <label className="rfp-field">
                  Comment
                  <textarea
                    value={ceoComment}
                    onChange={(event) => setCeoComment(event.target.value)}
                    rows={2}
                    disabled={busyKey === "ceo"}
                  />
                </label>
                <div className="rfp-decision-actions">
                  <button
                    type="button"
                    className="button"
                    disabled={busyKey === "ceo" || ticket.status === "done"}
                    onClick={() => void handleCeo("approve")}
                  >
                    CEO approve
                  </button>
                  <button
                    type="button"
                    className="button button-danger"
                    disabled={busyKey === "ceo" || ticket.status === "done"}
                    onClick={() => void handleCeo("reject")}
                  >
                    CEO reject
                  </button>
                </div>
              </>
            ) : overview.reasons.includes("ceo_rejected") ? (
              <p className="message message-error" role="alert">
                CEO rejection is terminal for this approval flow.
              </p>
            ) : overview.annual_value.above_threshold ? (
              <p className="status-line">CEO gate is not awaiting a decision.</p>
            ) : (
              <p className="status-line">CEO gate not required for this annual value.</p>
            )}
          </section>

          <section aria-labelledby="rfp-arbitration-heading" className="rfp-subpanel">
            <h3 id="rfp-arbitration-heading">Arbitration</h3>
            <div className="rfp-arbitration-grid">
              {overview.arbitration.map((row) => (
                <article key={row.trigger_id} className="rfp-dept-card">
                  <h4>{row.trigger_id}</h4>
                  <p>
                    <strong>Outcome:</strong> {outcomeLabel(row.outcome)}
                  </p>
                  <p>
                    <strong>Reason:</strong> {row.reason ?? "not recorded"}
                  </p>
                  <p>
                    <strong>Arbiter:</strong> {row.arbiter ?? "not recorded"}
                  </p>
                  <p>
                    <strong>Resolution:</strong> {row.resolution ?? "not recorded"}
                  </p>
                  <p>
                    <strong>Escalated:</strong>{" "}
                    {row.escalated
                      ? `yes${row.escalated_to ? ` → ${row.escalated_to}` : ""}`
                      : "no"}
                  </p>
                </article>
              ))}
            </div>
          </section>

          <section aria-labelledby="rfp-dept-approval-heading" className="rfp-subpanel">
            <h3 id="rfp-dept-approval-heading">Department approvals</h3>
            <div className="rfp-dept-stack">
              {overview.departments.map((department) => (
                <DepartmentCard
                  key={department.department_id}
                  ticketId={ticket.ticket_id}
                  ticketDone={ticket.status === "done"}
                  department={department}
                  decisions={overview.decisions}
                  busyKey={busyKey}
                  setBusyKey={setBusyKey}
                  onChanged={refreshAll}
                />
              ))}
            </div>
          </section>

          <details className="rfp-eval-details" onToggle={(event) => {
            if ((event.target as HTMLDetailsElement).open && !traces) {
              void loadTrace();
            }
          }}>
            <summary>Execution trace</summary>
            {busyKey === "trace" && !traces ? (
              <p className="status-line">Loading trace…</p>
            ) : traces && traces.length > 0 ? (
              <ol className="rfp-trace-list">
                {traces.map((row, index) => (
                  <li key={String(row.trace_id ?? index)}>
                    <code>{String(row.node)}</code> · {String(row.actor)} ·{" "}
                    {String(row.status)} · {formatTimestamp(String(row.started_at ?? ""))}
                    {row.department_id ? ` · ${String(row.department_id)}` : ""}
                  </li>
                ))}
              </ol>
            ) : (
              <p className="status-line">No trace rows yet.</p>
            )}
          </details>

          {ticket.status === "done" && (
            <section aria-labelledby="rfp-final-heading" className="rfp-subpanel">
              <h3 id="rfp-final-heading">Final document</h3>
              {!document ? (
                <p className="status-line">Loading final document…</p>
              ) : (
                <>
                  <div className="rfp-final-actions">
                    <button
                      type="button"
                      className="button button-secondary"
                      onClick={() =>
                        downloadText(
                          `rfp-${ticket.ticket_id}-proposal.md`,
                          document.proposal_markdown,
                        )
                      }
                    >
                      Download proposal
                    </button>
                    {document.review_markdown && (
                      <button
                        type="button"
                        className="button button-secondary"
                        onClick={() =>
                          downloadText(
                            `rfp-${ticket.ticket_id}-internal-review.md`,
                            document.review_markdown || "",
                          )
                        }
                      >
                        Download internal review
                      </button>
                    )}
                  </div>
                  <article className="rfp-dept-card">
                    <h4>Client proposal</h4>
                    <div
                      className="rfp-markdown"
                      dangerouslySetInnerHTML={{
                        __html: renderMarkdownLite(document.proposal_markdown),
                      }}
                    />
                  </article>
                  {document.review_markdown ? (
                    <article className="rfp-dept-card rfp-internal-review">
                      <h4>Internal review record</h4>
                      <p className="status-line">
                        Internal only — not part of the client proposal.
                      </p>
                      <div
                        className="rfp-markdown"
                        dangerouslySetInnerHTML={{
                          __html: renderMarkdownLite(document.review_markdown),
                        }}
                      />
                    </article>
                  ) : (
                    <p className="status-line">
                      No separate review record exists for this ticket (older
                      single-document format). Only the stored proposal is shown.
                    </p>
                  )}
                </>
              )}
            </section>
          )}
        </>
      )}
    </section>
  );
}
