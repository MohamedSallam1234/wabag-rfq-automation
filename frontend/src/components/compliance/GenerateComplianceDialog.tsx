import { useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { ClipboardCheck, Clock, Loader2, Plus } from "lucide-react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

import { ComplianceSummaryCard } from "./ComplianceSummaryCard";
import { RfqFilePicker } from "./RfqFilePicker";
import { VendorOfferCard } from "./VendorOfferCard";
import { useGenerateComplianceMatrix } from "@/hooks/use-compliance";
import { useDocuments } from "@/hooks/use-documents";
import { ApiError } from "@/lib/api/client";
import {
  MAX_COMPLIANCE_VENDORS,
  type ComplianceMatrixResponse,
  type Uuid,
} from "@/lib/api/types";
import type { ComplianceRfqSource } from "@/lib/api/compliance";
import {
  validateComplianceForm,
  type RfqDraft,
  type VendorDraft,
} from "@/lib/compliance-form";
import { isRfqPackageDoc } from "@/lib/derive";
import { cn, formatDate } from "@/lib/utils";

type RfqMode = RfqDraft["kind"];

interface GenerateComplianceDialogProps {
  projectId: Uuid;
}

/**
 * Compliance-matrix entry point: pick one generated RFQ Package or upload an
 * RFQ file, add vendors with their offer files (uploads are converted on the
 * fly — never stored), and run one long LLM evaluation. The resulting .xlsx
 * is stored as a project document.
 */
export function GenerateComplianceDialog({
  projectId,
}: GenerateComplianceDialogProps) {
  const nextId = useRef(1);
  const newVendor = (): VendorDraft => ({
    id: nextId.current++,
    name: "",
    files: [],
  });

  const [open, setOpen] = useState(false);
  const [rfqMode, setRfqMode] = useState<RfqMode | undefined>();
  const [rfqId, setRfqId] = useState<string | undefined>();
  const [rfqFile, setRfqFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [vendors, setVendors] = useState<VendorDraft[]>(() => [newVendor()]);
  const [result, setResult] = useState<ComplianceMatrixResponse | null>(null);

  const { data: documents } = useDocuments(projectId);
  const generate = useGenerateComplianceMatrix(projectId);
  const pending = generate.isPending;

  const rfqPackages = useMemo(
    () =>
      (documents ?? [])
        .filter(isRfqPackageDoc)
        .sort((a, b) => b.created_at.localeCompare(a.created_at)),
    [documents],
  );
  const selectedRfq = rfqId ?? rfqPackages[0]?.id;
  const hasPackages = rfqPackages.length > 0;
  // Until the user picks, default to a generated package when one exists.
  const mode: RfqMode = rfqMode ?? (hasPackages ? "package" : "upload");
  const rfqDraft: RfqDraft =
    mode === "package"
      ? { kind: "package", documentId: selectedRfq }
      : { kind: "upload", file: rfqFile };

  const reset = () => {
    setRfqMode(undefined);
    setRfqId(undefined);
    setRfqFile(null);
    setTitle("");
    setVendors([newVendor()]);
    setResult(null);
  };

  const submit = async () => {
    const problem = validateComplianceForm(rfqDraft, vendors);
    const rfq: ComplianceRfqSource | null =
      rfqDraft.kind === "package"
        ? rfqDraft.documentId
          ? { kind: "package", documentId: rfqDraft.documentId }
          : null
        : rfqDraft.file
          ? { kind: "upload", file: rfqDraft.file }
          : null;
    if (problem || !rfq) {
      toast.error(problem ?? "Choose the RFQ to evaluate against");
      return;
    }
    try {
      const res = await generate.mutateAsync({
        rfq,
        vendors: vendors.map((v) => ({ name: v.name.trim(), files: v.files })),
        title,
      });
      setResult(res);
      toast.success("Compliance matrix generated");
    } catch (err) {
      const message =
        err instanceof ApiError
          ? (err.detail ?? err.message)
          : "Compliance matrix generation failed";
      toast.error(message);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!o && pending) return; // keep the dialog while the long call runs
        setOpen(o);
        if (!o) reset();
      }}
    >
      <DialogTrigger asChild>
        <Button variant="outline">
          <ClipboardCheck className="h-4 w-4" />
          Compliance Matrix
        </Button>
      </DialogTrigger>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Technical compliance matrix</DialogTitle>
          <DialogDescription>
            Evaluate vendor offers against a generated RFQ Package or an RFQ
            file you upload. Every RFQ row gets a Comply / Review / Non-Comply
            verdict per vendor, with reasoning and the offer page it came from.
          </DialogDescription>
        </DialogHeader>

        {result ? (
          <ComplianceSummaryCard summary={result.summary} />
        ) : (
          <div className="space-y-4">
            <Alert variant="warning">
              <Clock className="h-4 w-4" />
              <AlertTitle>This can take a while</AlertTitle>
              <AlertDescription>
                One long LLM evaluation over the RFQ and every offer — typically
                10–30 minutes. Keep this dialog open until it finishes. An
                uploaded RFQ and the offer files are used only for this run and
                are not saved.
              </AlertDescription>
            </Alert>

            <div className="space-y-2">
              <Label id="tcm-rfq-source">RFQ</Label>
              <div
                role="group"
                aria-labelledby="tcm-rfq-source"
                className="grid grid-cols-2 gap-1 rounded-control border border-border p-1"
              >
                {(
                  [
                    ["package", "Generated RFQ Package"],
                    ["upload", "Upload RFQ file"],
                  ] as const
                ).map(([value, label]) => (
                  <Button
                    key={value}
                    type="button"
                    size="sm"
                    variant={mode === value ? "secondary" : "ghost"}
                    aria-pressed={mode === value}
                    disabled={pending || (value === "package" && !hasPackages)}
                    className={cn(mode === value && "shadow-sm")}
                    onClick={() => setRfqMode(value)}
                  >
                    {label}
                  </Button>
                ))}
              </div>
              {mode === "package" ? (
                <Select
                  value={selectedRfq}
                  onValueChange={setRfqId}
                  disabled={pending}
                >
                  <SelectTrigger id="tcm-rfq" aria-label="RFQ Package">
                    <SelectValue placeholder="Select an RFQ Package" />
                  </SelectTrigger>
                  <SelectContent>
                    {rfqPackages.map((doc) => (
                      <SelectItem key={doc.id} value={doc.id}>
                        {doc.original_filename} · {formatDate(doc.created_at)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              ) : (
                <RfqFilePicker
                  file={rfqFile}
                  disabled={pending}
                  onChange={setRfqFile}
                  onRejected={(files) =>
                    toast.error(
                      `Unsupported file type: ${files.map((f) => f.name).join(", ")}`,
                    )
                  }
                />
              )}
              {!hasPackages && (
                <p className="text-xs text-text-muted">
                  No generated RFQ Packages in this project yet — upload the RFQ
                  file instead.
                </p>
              )}
            </div>

            <div className="space-y-2">
              <Label htmlFor="tcm-title">Title (optional)</Label>
              <Input
                id="tcm-title"
                placeholder="e.g. TECHNICAL COMPLIANCE MATRIX – KOHAFA WWTP AERATION BLOWER"
                value={title}
                maxLength={200}
                disabled={pending}
                onChange={(e) => setTitle(e.target.value)}
              />
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <Label>Vendors and offers</Label>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={pending || vendors.length >= MAX_COMPLIANCE_VENDORS}
                  onClick={() => setVendors((vs) => [...vs, newVendor()])}
                >
                  <Plus className="h-4 w-4" />
                  Add vendor
                </Button>
              </div>
              <div className="space-y-3">
                {vendors.map((vendor, index) => (
                  <VendorOfferCard
                    key={vendor.id}
                    index={index}
                    vendor={vendor}
                    disabled={pending}
                    canRemove={vendors.length > 1}
                    onChange={(updated) =>
                      setVendors((vs) =>
                        vs.map((v) => (v.id === updated.id ? updated : v)),
                      )
                    }
                    onRemove={() =>
                      setVendors((vs) => vs.filter((v) => v.id !== vendor.id))
                    }
                    onRejected={(files) =>
                      toast.error(
                        `Unsupported file type: ${files.map((f) => f.name).join(", ")}`,
                      )
                    }
                  />
                ))}
              </div>
            </div>
          </div>
        )}

        <DialogFooter>
          {result ? (
            <Button type="button" onClick={() => reset()}>
              Generate another
            </Button>
          ) : (
            <>
              <Button
                type="button"
                variant="outline"
                onClick={() => setOpen(false)}
                disabled={pending}
              >
                Cancel
              </Button>
              <Button
                type="button"
                onClick={() => void submit()}
                disabled={pending}
              >
                {pending ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    Evaluating…
                  </>
                ) : (
                  "Generate matrix"
                )}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
