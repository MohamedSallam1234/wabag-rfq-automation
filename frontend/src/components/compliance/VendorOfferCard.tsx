import { useRef, useState, type DragEvent } from "react";
import { FileText, Trash2, UploadCloud, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { OFFER_EXTENSIONS } from "@/lib/api/types";
import { isAcceptedOffer, type VendorDraft } from "@/lib/compliance-form";
import { cn, formatBytes } from "@/lib/utils";

const ACCEPT = OFFER_EXTENSIONS.join(",");

interface VendorOfferCardProps {
  index: number;
  vendor: VendorDraft;
  disabled: boolean;
  canRemove: boolean;
  onChange: (vendor: VendorDraft) => void;
  onRemove: () => void;
  /** Called with files that were dropped/picked but have an unsupported type. */
  onRejected: (files: File[]) => void;
}

/** One vendor's name plus its offer files (multi-file drop zone). */
export function VendorOfferCard({
  index,
  vendor,
  disabled,
  canRemove,
  onChange,
  onRemove,
  onRejected,
}: VendorOfferCardProps) {
  const [dragging, setDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const inputId = `vendor-name-${vendor.id}`;

  const addFiles = (incoming: FileList | null) => {
    if (!incoming || disabled) return;
    const list = Array.from(incoming);
    const accepted = list.filter(isAcceptedOffer);
    const rejected = list.filter((f) => !isAcceptedOffer(f));
    if (rejected.length > 0) onRejected(rejected);
    if (accepted.length === 0) return;
    // De-duplicate by name + size so re-dropping the same file is harmless.
    const seen = new Set(vendor.files.map((f) => `${f.name}:${f.size}`));
    const fresh = accepted.filter((f) => !seen.has(`${f.name}:${f.size}`));
    onChange({ ...vendor, files: [...vendor.files, ...fresh] });
  };

  const onDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(false);
    addFiles(e.dataTransfer.files);
  };

  return (
    <div className="space-y-3 rounded-control border border-border p-3">
      <div className="flex items-end gap-2">
        <div className="flex-1 space-y-1.5">
          <Label htmlFor={inputId}>Vendor {index + 1}</Label>
          <Input
            id={inputId}
            placeholder="e.g. AERZEN"
            value={vendor.name}
            disabled={disabled}
            maxLength={100}
            onChange={(e) => onChange({ ...vendor, name: e.target.value })}
          />
        </div>
        {canRemove && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={`Remove vendor ${index + 1}`}
            disabled={disabled}
            onClick={onRemove}
          >
            <Trash2 className="h-4 w-4" />
          </Button>
        )}
      </div>

      <div
        role="button"
        tabIndex={disabled ? -1 : 0}
        aria-disabled={disabled}
        onClick={() => !disabled && inputRef.current?.click()}
        onKeyDown={(e) => {
          if (!disabled && (e.key === "Enter" || e.key === " "))
            inputRef.current?.click();
        }}
        onDragOver={(e) => {
          e.preventDefault();
          if (!disabled) setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={cn(
          "flex cursor-pointer flex-col items-center justify-center gap-1 rounded-control border-2 border-dashed p-4 text-center transition-colors",
          disabled && "cursor-not-allowed opacity-60",
          dragging
            ? "border-info bg-info-soft/50"
            : "border-border-strong hover:border-info/60",
        )}
      >
        <UploadCloud className="h-5 w-5 text-text-muted" aria-hidden="true" />
        <p className="text-sm text-text-muted">
          Drop this vendor&apos;s offer files or click to browse
        </p>
        <p className="text-xs text-text-muted">
          PDF, Word, Excel, Markdown or text · several files allowed
        </p>
        <input
          ref={inputRef}
          type="file"
          multiple
          accept={ACCEPT}
          className="hidden"
          onChange={(e) => {
            addFiles(e.target.files);
            e.target.value = "";
          }}
        />
      </div>

      {vendor.files.length > 0 && (
        <ul className="flex flex-wrap gap-1.5">
          {vendor.files.map((file, i) => (
            <li
              key={`${file.name}:${file.size}`}
              className="flex max-w-full items-center gap-1 rounded-control border border-border bg-surface-subtle px-2 py-1 text-xs"
            >
              <FileText
                className="h-3.5 w-3.5 shrink-0 text-text-muted"
                aria-hidden="true"
              />
              <span className="truncate text-text-primary">{file.name}</span>
              <span className="shrink-0 text-text-muted tabular-nums">
                {formatBytes(file.size)}
              </span>
              <button
                type="button"
                className="shrink-0 rounded p-0.5 text-text-muted hover:text-text-primary disabled:opacity-50"
                aria-label={`Remove ${file.name}`}
                disabled={disabled}
                onClick={() =>
                  onChange({
                    ...vendor,
                    files: vendor.files.filter((_, j) => j !== i),
                  })
                }
              >
                <X className="h-3 w-3" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
