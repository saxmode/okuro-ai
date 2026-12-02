import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { FieldLabel } from "@/components/ui/form-primitives";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { projectsApi } from "@/lib/projects-api";

/**
 * The project picker of the KNOW/CORPORA library views. GAPS and COMPARE each
 * carry their own copy of `useProjectSlugs`; new views use this one.
 */

/** Registered project slugs, sorted. Shares the ["projects", "slugs"] cache. */
function useProjectSlugs(): string[] {
  const { data } = useQuery({
    queryKey: ["projects", "slugs"],
    queryFn: () => projectsApi.list(),
    staleTime: 60_000,
  });
  return useMemo(
    () => (data?.projects ?? []).map((p) => p.slug).sort((a, b) => a.localeCompare(b)),
    [data],
  );
}

export function ProjectSelect({
  id,
  value,
  onChange,
  label = "Project",
  placeholder = "Pick a project",
}: {
  id: string;
  value: string;
  onChange: (slug: string) => void;
  label?: string;
  placeholder?: string;
}) {
  const slugs = useProjectSlugs();
  return (
    <div className="min-w-field-xs">
      <FieldLabel>{label}</FieldLabel>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger id={id} aria-label={label}>
          <SelectValue placeholder={placeholder} />
        </SelectTrigger>
        <SelectContent>
          {slugs.map((s) => (
            <SelectItem key={s} value={s}>
              {s}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}
