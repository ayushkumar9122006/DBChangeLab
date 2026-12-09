import { Navigate } from "react-router";
import { ErrorBanner, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useOrganizations } from "./hooks";

const LAST_ORG_KEY = "dbcl:last-org";

export function rememberOrg(orgId: string) {
  try {
    localStorage.setItem(LAST_ORG_KEY, orgId);
  } catch {
    /* storage unavailable: not important */
  }
}

/** Sends the user to their last-used organization, or to onboarding if they have none. */
export function HomeRedirect() {
  const orgs = useOrganizations();
  if (orgs.isPending) return <div className="p-8"><Spinner /></div>;
  if (orgs.isError) return <div className="p-8"><ErrorBanner message={errorMessage(orgs.error)} /></div>;
  if (orgs.data.length === 0) return <Navigate to="/onboarding" replace />;
  let last: string | null = null;
  try {
    last = localStorage.getItem(LAST_ORG_KEY);
  } catch {
    last = null;
  }
  const target = orgs.data.find((o) => o.id === last) ?? orgs.data[0]!;
  return <Navigate to={`/orgs/${target.id}`} replace />;
}
