"use client";

import { FormEvent, useId, useState } from "react";
import {
  RFP_MAX_UPLOAD_BYTES,
  uploadRfpPdf,
  validatePdfClientSide,
} from "@/services/rfp";

export default function RfpUpload({
  onUploaded,
}: {
  onUploaded: (ticketId: string) => void;
}) {
  const inputId = useId();
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file || busy) return;
    const clientError = validatePdfClientSide(file);
    if (clientError) {
      setError(clientError);
      setSuccess("");
      return;
    }
    setBusy(true);
    setError("");
    setSuccess("");
    try {
      const accepted = await uploadRfpPdf(file);
      setSuccess(
        `Upload accepted. Ticket ${accepted.ticket_id} is ${accepted.status}.`,
      );
      setFile(null);
      (event.target as HTMLFormElement).reset();
      onUploaded(accepted.ticket_id);
    } catch (caught) {
      setError(
        caught instanceof Error
          ? caught.message
          : "The upload could not be completed.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-labelledby="rfp-upload-heading">
      <h2 id="rfp-upload-heading">Upload RFP PDF</h2>
      <p className="status-line">
        PDF only, up to {RFP_MAX_UPLOAD_BYTES.toLocaleString()} bytes. The API
        validates the file again after upload.
      </p>
      <form className="register-form" onSubmit={(event) => void submit(event)}>
        <label htmlFor={inputId}>
          RFP document
          <input
            id={inputId}
            name="file"
            type="file"
            accept="application/pdf,.pdf"
            required
            disabled={busy}
            onChange={(event) => {
              setFile(event.target.files?.[0] ?? null);
              setError("");
              setSuccess("");
            }}
          />
        </label>
        <div>
          <button type="submit" disabled={busy || !file}>
            {busy ? "Uploading…" : "Upload and start intake"}
          </button>
        </div>
      </form>
      {busy && (
        <p className="status-line" role="status">
          Uploading PDF…
        </p>
      )}
      {success && (
        <p className="message message-success" role="status">
          {success}
        </p>
      )}
      {error && (
        <p className="message message-error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
