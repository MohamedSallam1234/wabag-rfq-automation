import { apiClient } from "./client";
import type { ComplianceMatrixResponse, Uuid } from "./types";

/** One vendor's offer package as entered in the dialog. */
export interface VendorOffers {
  name: string;
  files: File[];
}

/**
 * The RFQ to evaluate against: a generated "RFQ Package" document of this
 * project, or an RFQ file uploaded for this run only (never stored).
 */
export type ComplianceRfqSource =
  | { kind: "package"; documentId: Uuid }
  | { kind: "upload"; file: File };

export interface GenerateComplianceMatrixInput {
  rfq: ComplianceRfqSource;
  vendors: VendorOffers[];
  title?: string;
}

/**
 * POST /api/v1/projects/{projectId}/compliance-matrices — evaluate vendor
 * offers against one RFQ Package.
 *
 * Multipart: exactly one of `rfq_document_id` / `rfq_file`, every offer file
 * as `offer_files`, and for each file its vendor name in `offer_vendors`
 * (same order). Uploaded files (offers and RFQ) are converted in memory and
 * discarded — never stored or classified. The backend
 * makes ONE LLM call, renders the matrix to .xlsx and persists it as a
 * Document row (doc_type = "Compliance Matrix").
 *
 * This call is SYNCHRONOUS and long-running (typically 10–30 minutes with
 * reasoning on); the request stays open for the whole run.
 */
export function generateComplianceMatrix(
  projectId: Uuid,
  { rfq, vendors, title }: GenerateComplianceMatrixInput,
): Promise<ComplianceMatrixResponse> {
  const form = new FormData();
  if (rfq.kind === "package") form.append("rfq_document_id", rfq.documentId);
  else form.append("rfq_file", rfq.file);
  for (const vendor of vendors) {
    for (const file of vendor.files) {
      form.append("offer_files", file);
      form.append("offer_vendors", vendor.name);
    }
  }
  if (title?.trim()) form.append("title", title.trim());
  return apiClient.post<ComplianceMatrixResponse>(
    `/projects/${projectId}/compliance-matrices`,
    form,
  );
}
