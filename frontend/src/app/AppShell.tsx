import clsx from "clsx";
import { useEffect } from "react";
import { NavLink, Outlet, useNavigate } from "react-router";
import { Button, ErrorBanner, Spinner } from "../components/ui";
import { ApiError, errorMessage } from "../lib/api";
import { AccountPage } from "../features/settings/AccountPage";
import { useLogout, useMe } from "../features/auth/hooks";
import { rememberOrg } from "../features/organizations/HomeRedirect";
import {
  useOrganization,
  useOrganizations,
  useOrgId,
} from "../features/organizations/hooks";
import { NAV_ITEMS } from "./navigation";

export function AppShell() {
  const orgId = useOrgId();
  const org = useOrganization(orgId);
  const orgs = useOrganizations();
  const me = useMe();
  const logout = useLogout();
  const navigate = useNavigate();

  useEffect(() => {
    if (org.data) rememberOrg(org.data.id);
  }, [org.data]);

  return (
    <div className="flex min-h-screen">
      <aside className="sticky top-0 flex h-screen w-64 shrink-0 flex-col border-r border-slate-800 bg-slate-950">
        <div className="border-b border-slate-800 px-4 py-4">
          <p className="font-mono text-sm tracking-wider text-sky-400">
            DBChangeLab
          </p>
          <label htmlFor="org-switcher" className="sr-only">
            Organization
          </label>
          <select
            id="org-switcher"
            className="mt-3 w-full rounded-md border border-slate-700 bg-slate-900 px-2 py-1.5 text-sm"
            value={orgId}
            onChange={(e) =>
              e.target.value === "__new"
                ? navigate("/onboarding")
                : navigate(`/orgs/${e.target.value}`)
            }
          >
            {orgs.data?.map((o) => (
              <option key={o.id} value={o.id}>
                {o.name}
              </option>
            ))}
            <option value="__new">+ New organization</option>
          </select>
        </div>
        <nav aria-label="Main" className="flex-1 overflow-y-auto px-2 py-3">
          <ul className="space-y-0.5">
            {NAV_ITEMS.map((item) => (
              <li key={item.label}>
                <NavLink
                  end={item.path === ""}
                  to={`/orgs/${orgId}${item.path ? `/${item.path}` : ""}`}
                  className={({ isActive }) =>
                    clsx(
                      "block rounded-md px-3 py-1.5 text-sm",
                      isActive
                        ? "bg-slate-800 text-slate-100"
                        : "text-slate-300 hover:bg-slate-900",
                    )
                  }
                >
                  {item.label}
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>
        <div className="border-t border-slate-800 px-4 py-3 text-sm">
          <p className="truncate text-slate-300">{me.data?.display_name}</p>
          <p className="truncate text-xs text-slate-500">{me.data?.email}</p>
          <button
            type="button"
            className="mt-2 text-xs text-slate-400 hover:text-slate-200"
            onClick={() =>
              logout.mutate(undefined, { onSettled: () => navigate("/login") })
            }
          >
            Sign out
          </button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 px-8 py-6">
        {org.isPending ? (
          <Spinner />
        ) : org.error instanceof ApiError && org.error.code === "mfa_setup_required" ? (
          <>
            <ErrorBanner message={errorMessage(org.error)} />
            <div className="mt-4">
              <AccountPage />
            </div>
            {/* Not automatic: the recovery codes must stay on screen. */}
            <Button className="mt-4" onClick={() => org.refetch()}>
              Continue to the organization
            </Button>
          </>
        ) : org.isError ? (
          <ErrorBanner
            message={
              org.error instanceof ApiError && org.error.status === 404
                ? "Organization not found, or you are not a member of it."
                : errorMessage(org.error)
            }
          />
        ) : (
          <Outlet />
        )}
      </main>
    </div>
  );
}
