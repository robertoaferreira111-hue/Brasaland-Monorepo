/**
 * Client-side PDF checks that mirror API limits. The API remains authoritative.
 *   node --experimental-strip-types --test lib/rfpValidate.test.ts
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { RFP_MAX_UPLOAD_BYTES, validatePdfClientSide } from "./rfpValidate.ts";

function pdfFile(name: string, size: number, type = "application/pdf"): File {
  const bytes = size > 0 ? new Uint8Array(Math.min(size, 16)) : new Uint8Array();
  const file = new File([bytes], name, { type });
  Object.defineProperty(file, "size", { value: size });
  return file;
}

describe("validatePdfClientSide", () => {
  it("accepts a PDF within the size limit", () => {
    assert.equal(
      validatePdfClientSide(pdfFile("brasaland-request-1.pdf", 2048)),
      null,
    );
  });

  it("rejects non-PDF names and types", () => {
    assert.equal(
      validatePdfClientSide(pdfFile("notes.txt", 100, "text/plain")),
      "Only PDF uploads are accepted",
    );
    assert.equal(
      validatePdfClientSide(pdfFile("scan.pdf", 100, "image/png")),
      "Only PDF uploads are accepted",
    );
  });

  it("rejects empty files and files over the API size limit", () => {
    assert.equal(
      validatePdfClientSide(pdfFile("empty.pdf", 0)),
      "Empty file",
    );
    assert.equal(
      validatePdfClientSide(
        pdfFile("huge.pdf", RFP_MAX_UPLOAD_BYTES + 1),
      ),
      `File exceeds size limit of ${RFP_MAX_UPLOAD_BYTES} bytes`,
    );
  });
});
