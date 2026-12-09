import { Navigate, Outlet, useLocation } from "react-router";
import { ErrorBanner, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useMe } from "./hooks";

export function RequireAuth() {
  const me = useMe();
  const location = useLocation();
  if (me.isPending) {
    return (
      <div className="p-8">
        <Spinner />
      </div>
    );
  }
  if (me.isError) {
    return (
      <div className="p-8">
        <ErrorBanner message={errorMessage(me.error)} />
      </div>
    );
  }
  if (!me.data) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <Outlet />;
}
