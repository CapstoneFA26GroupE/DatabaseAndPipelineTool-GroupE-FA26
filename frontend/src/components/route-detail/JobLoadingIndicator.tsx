import { LoaderCircle } from "lucide-react";
import "./JobLoadingIndicator.css";

export function JobLoadingIndicator({ message }: { message: string }) {
  return (
    <div role="status" aria-live="polite" className="job-loading-indicator">
      <LoaderCircle size={18} aria-hidden="true" className="job-loading-spinner" />
      <div>
        <strong>{message}</strong>
        <div className="job-loading-detail">Completion percentage and estimated finish will appear when segment progress is available.</div>
      </div>
    </div>
  );
}
