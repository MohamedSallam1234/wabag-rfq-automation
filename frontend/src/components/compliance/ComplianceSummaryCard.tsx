import { AlertTriangle } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type {
  ComplianceSummary,
  ComplianceVendorSummary,
} from "@/lib/api/types";

const STATUS_BADGES: {
  key: keyof Omit<ComplianceVendorSummary, "vendor">;
  label: string;
  variant: "success" | "warning" | "danger" | "outline";
}[] = [
  { key: "comply", label: "Comply", variant: "success" },
  { key: "review", label: "Review", variant: "warning" },
  { key: "non_comply", label: "Non-Comply", variant: "danger" },
  { key: "na", label: "N/A", variant: "outline" },
];

/** Comply share of the rows that carry a requirement (N/A lines excluded). */
function compliancePercent(v: ComplianceVendorSummary): number | null {
  const assessed = v.comply + v.review + v.non_comply;
  return assessed > 0 ? Math.round((v.comply / assessed) * 100) : null;
}

/**
 * Result of a generated compliance matrix: per-vendor Comply / Review /
 * Non-Comply / N/A counts plus the model's note. Row-level reasoning, remarks
 * and evidence sources live in the .xlsx saved to the documents table.
 */
export function ComplianceSummaryCard({
  summary,
}: {
  summary: ComplianceSummary;
}) {
  return (
    <Card>
      <CardHeader className="space-y-1">
        <CardTitle className="text-base">{summary.title}</CardTitle>
        <p className="text-xs text-text-muted tabular-nums">
          {summary.rows_total} RFQ rows · {summary.vendors.length} vendor
          {summary.vendors.length === 1 ? "" : "s"}
        </p>
      </CardHeader>
      <CardContent className="space-y-4">
        <ul className="divide-y divide-border rounded-control border border-border">
          {summary.vendors.map((vendor) => {
            const pct = compliancePercent(vendor);
            return (
              <li
                key={vendor.vendor}
                className="flex flex-col gap-2 p-3 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0">
                  <p className="truncate font-medium text-text-primary">
                    {vendor.vendor}
                  </p>
                  {pct !== null && (
                    <p className="text-xs text-text-muted tabular-nums">
                      {pct}% of assessed rows comply
                    </p>
                  )}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {STATUS_BADGES.map(({ key, label, variant }) => (
                    <Badge key={key} variant={variant} className="tabular-nums">
                      {label} {vendor[key]}
                    </Badge>
                  ))}
                </div>
              </li>
            );
          })}
        </ul>

        {summary.note && (
          <p className="text-sm text-text-secondary">{summary.note}</p>
        )}

        {summary.coverage_repaired && summary.coverage_note && (
          <div className="flex gap-2 rounded-control bg-warning-soft p-3 text-xs text-warning">
            <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>
              {summary.coverage_note} Rows marked for re-run have no model
              evaluation — consider generating the matrix again.
            </span>
          </div>
        )}

        <p className="text-xs text-text-muted">
          The full matrix (offer, reasoning, remarks, vendor source, confidence)
          is saved as a document — download it from the documents table below.
        </p>
      </CardContent>
    </Card>
  );
}
