import { OFFER_EXTENSIONS } from "@/lib/api/types";

/** One vendor card in the compliance dialog. */
export interface VendorDraft {
  id: number;
  name: string;
  files: File[];
}

const FORBIDDEN_NAME_CHARS = /["<>]/;

/**
 * The RFQ choice while the dialog is being filled in: a generated package
 * (picked from the list) or an uploaded file (none chosen yet = null).
 */
export type RfqDraft =
  | { kind: "package"; documentId: string | undefined }
  | { kind: "upload"; file: File | null };

/** True when the file's extension is one the backend converts (offers and uploaded RFQs). */
export function isAcceptedOffer(file: File): boolean {
  const dot = file.name.lastIndexOf(".");
  const ext = dot >= 0 ? file.name.slice(dot).toLowerCase() : "";
  return (OFFER_EXTENSIONS as readonly string[]).includes(ext);
}

/**
 * Client-side mirror of the backend form checks (api/v1/compliance.py);
 * returns the first problem, or null when the form can be submitted.
 */
export function validateComplianceForm(
  rfq: RfqDraft,
  vendors: VendorDraft[],
): string | null {
  if (rfq.kind === "package" && !rfq.documentId)
    return "Select the RFQ Package to evaluate against";
  if (rfq.kind === "upload" && !rfq.file)
    return "Upload the RFQ file to evaluate against";
  if (vendors.length === 0) return "Add at least one vendor";
  const seen = new Set<string>();
  for (const [i, vendor] of vendors.entries()) {
    const name = vendor.name.trim();
    if (!name) return `Enter a name for vendor ${i + 1}`;
    if (FORBIDDEN_NAME_CHARS.test(name))
      return `Vendor name "${name}" cannot contain " < or >`;
    const folded = name.toLocaleLowerCase();
    if (seen.has(folded))
      return `Vendor "${name}" is listed twice — combine its files in one card`;
    seen.add(folded);
    if (vendor.files.length === 0) return `Add offer files for ${name}`;
  }
  return null;
}
