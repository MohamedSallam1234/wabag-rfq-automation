import { useRef, useState, type DragEvent } from "react";
import { FileText, UploadCloud, X } from "lucide-react";

import { OFFER_EXTENSIONS } from "@/lib/api/types";
import { isAcceptedOffer } from "@/lib/compliance-form";
import { cn, formatBytes } from "@/lib/utils";

const ACCEPT = OFFER_EXTENSIONS.join(",");

interface RfqFilePickerProps {
  file: File | null;
  disabled: boolean;
  onChange: (file: File | null) => void;
  /** Called with a file that was dropped/picked but has an unsupported type. */
  onRejected: (files: File[]) => void;
}

/** One RFQ file uploaded for this run only (single-file drop zone). */
export function RfqFilePicker({
  file,
  disabled,
  onChange,
  onRejected,
}: RfqFilePickerProps) {
  const [dragging, setDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  const pick = (incoming: FileList | null) => {
    const next = incoming?.[0];
    if (!next || disabled) return;
    if (!isAcceptedOffer(next)) {
      onRejected([next]);
      return;
    }
    onChange(next);
  };

  const onDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(false);
    pick(e.dataTransfer.files);
  };

  if (file) {
    return (
      <div className="flex items-center gap-2 rounded-control border border-border bg-surface-subtle px-3 py-2 text-sm">
        <FileText
          className="h-4 w-4 shrink-0 text-text-muted"
          aria-hidden="true"
        />
        <span className="truncate text-text-primary">{file.name}</span>
        <span className="shrink-0 text-xs text-text-muted tabular-nums">
          {formatBytes(file.size)}
        </span>
        <button
          type="button"
          className="ml-auto shrink-0 rounded p-0.5 text-text-muted hover:text-text-primary disabled:opacity-50"
          aria-label={`Remove ${file.name}`}
          disabled={disabled}
          onClick={() => onChange(null)}
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>
    );
  }

  return (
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
        Drop the RFQ file or click to browse
      </p>
      <p className="text-xs text-text-muted">
        PDF, Word, Excel, Markdown or text · used for this run only, not saved
      </p>
      <input
        ref={inputRef}
        type="file"
        accept={ACCEPT}
        className="hidden"
        onChange={(e) => {
          pick(e.target.files);
          e.target.value = "";
        }}
      />
    </div>
  );
}
