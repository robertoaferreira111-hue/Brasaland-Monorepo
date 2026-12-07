/** Mirrors API default RFP_MAX_UPLOAD_BYTES (10 MiB). API remains authoritative. */
export const RFP_MAX_UPLOAD_BYTES = 10_485_760;

export function validatePdfClientSide(file: File): string | null {
  const name = file.name.trim().toLowerCase();
  if (!name.endsWith(".pdf")) return "Only PDF uploads are accepted";
  if (file.size <= 0) return "Empty file";
  if (file.size > RFP_MAX_UPLOAD_BYTES) {
    return `File exceeds size limit of ${RFP_MAX_UPLOAD_BYTES} bytes`;
  }
  if (file.type && !["application/pdf", "application/x-pdf"].includes(file.type)) {
    // Some browsers leave type empty; API still validates magic bytes.
    if (file.type !== "application/octet-stream") {
      return "Only PDF uploads are accepted";
    }
  }
  return null;
}
