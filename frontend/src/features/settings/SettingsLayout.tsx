import clsx from "clsx";
import { NavLink, Outlet } from "react-router";
import { PageHeader } from "../../components/ui";
import { useCan, useOrgId } from "../organizations/hooks";

export function SettingsLayout() {
  const orgId = useOrgId();
  const canAudit = useCan(orgId, "audit.read");
  const tabs = [
    { to: `/orgs/${orgId}/settings/members`, label: "Members" },
    { to: `/orgs/${orgId}/settings/account`, label: "Your account" },
    ...(canAudit ? [{ to: `/orgs/${orgId}/settings/audit`, label: "Audit log" }] : []),
  ];
  return (
    <>
      <PageHeader title="Settings & Security" />
      <div className="mb-6 flex gap-1 border-b border-slate-800">
        {tabs.map((t) => (
          <NavLink
            key={t.to}
            to={t.to}
            className={({ isActive }) =>
              clsx(
                "-mb-px border-b-2 px-3 py-2 text-sm",
                isActive ? "border-sky-400 text-slate-100" : "border-transparent text-slate-400",
              )
            }
          >
            {t.label}
          </NavLink>
        ))}
      </div>
      <Outlet />
    </>
  );
}
