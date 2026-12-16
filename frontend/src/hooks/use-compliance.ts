import { useMutation, useQueryClient } from "@tanstack/react-query";

import {
  generateComplianceMatrix,
  type GenerateComplianceMatrixInput,
} from "@/lib/api/compliance";
import { documentsKeys } from "@/hooks/use-documents";
import type { Uuid } from "@/lib/api/types";

/**
 * Generate a technical compliance matrix. Long-running: the POST stays open
 * for the whole LLM run. On success a new Document row with
 * doc_type = "Compliance Matrix" is created, so the project's document list is
 * invalidated to pick it up.
 */
export function useGenerateComplianceMatrix(projectId: Uuid) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (input: GenerateComplianceMatrixInput) =>
      generateComplianceMatrix(projectId, input),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: documentsKeys.list(projectId) }),
  });
}
