import { Skeleton } from "@/components/ui";

/** Shown while a page's code downloads. */
export default function PageLoading() {
  return (
    <div role="status" aria-label="Loading page" className="space-y-4 p-4">
      <Skeleton className="h-10 w-1/2" />
      <Skeleton className="h-40" />
      <Skeleton className="h-40" />
    </div>
  );
}
