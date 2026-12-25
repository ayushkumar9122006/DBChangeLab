import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { Button, Card, ErrorBanner, Field, Input, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useMe } from "../auth/hooks";
import { useCan, useOrganization, useOrgId, useUpdateOrganization } from "../organizations/hooks";
import {
  ROLES,
  useAddMember,
  useChangeRole,
  useInvitations,
  useInvite,
  useMembers,
  useRemoveMember,
  useRevokeInvitation,
  type Role,
} from "./hooks";

const schema = z.object({
  email: z.email("Enter a valid email address."),
  role: z.enum(["viewer", "analyst", "maintainer", "admin", "owner"]),
});

function AddMemberForm({ orgId, assignable }: { orgId: string; assignable: Role[] }) {
  const add = useAddMember(orgId);
  const invite = useInvite(orgId);
  const form = useForm<z.infer<typeof schema>>({
    resolver: zodResolver(schema),
    defaultValues: { role: "viewer" },
  });
  const submit = (action: typeof add | typeof invite) =>
    form.handleSubmit(async (values) => {
      add.reset();
      invite.reset();
      await action
        .mutateAsync(values)
        .then(() => form.reset({ email: "", role: "viewer" }))
        .catch(() => {});
    });
  const error = invite.error ?? add.error;
  return (
    <Card className="mb-6 p-4">
      <form onSubmit={submit(invite)} noValidate aria-label="Add member" className="space-y-3">
        {error ? <ErrorBanner message={errorMessage(error)} /> : null}
        <p className="text-sm text-slate-400">
          Invite anyone by email, or add someone who already has an account straight away.
        </p>
        <div className="flex items-end gap-3">
          <div className="flex-1">
            <Field label="Email" htmlFor="member-email" error={form.formState.errors.email?.message}>
              <Input id="member-email" type="email" {...form.register("email")} />
            </Field>
          </div>
          <div>
            <Field label="Role" htmlFor="member-role">
              <select
                id="member-role"
                className="rounded-md border border-slate-700 bg-slate-900 px-2 py-2 text-sm"
                {...form.register("role")}
              >
                {assignable.map((r) => (
                  <option key={r} value={r}>
                    {r}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          <Button type="submit" disabled={invite.isPending}>
            Invite
          </Button>
          <Button type="button" variant="ghost" disabled={add.isPending} onClick={submit(add)}>
            Add existing account
          </Button>
        </div>
        {invite.data ? (
          <div role="status" className="text-sm text-slate-300">
            {invite.data.link ? (
              <>
                <p>
                  This server cannot send email. Pass this link to {invite.data.email} yourself. It
                  works once and is shown only now:
                </p>
                <code className="mt-1 block break-all text-xs text-sky-300">
                  {invite.data.link.startsWith("/")
                    ? window.location.origin + invite.data.link
                    : invite.data.link}
                </code>
              </>
            ) : (
              <p>An invitation is on its way to {invite.data.email}.</p>
            )}
          </div>
        ) : null}
      </form>
    </Card>
  );
}

function Invitations({ orgId }: { orgId: string }) {
  const invitations = useInvitations(orgId);
  const revoke = useRevokeInvitation(orgId);
  const error = invitations.error ?? revoke.error;
  if (error) return <ErrorBanner message={errorMessage(error)} />;
  if (!invitations.data?.length) return null;
  return (
    <Card className="mb-6 p-4">
      <h2 className="text-sm font-medium text-slate-200">Open invitations</h2>
      <ul className="mt-2 divide-y divide-slate-800 text-sm">
        {invitations.data.map((i) => (
          <li key={i.id} className="flex items-center justify-between py-2">
            <span>
              {i.email} <span className="text-slate-500">as {i.role}</span>
              <span className="block text-xs text-slate-500">
                expires {new Date(i.expires_at).toLocaleString()}
              </span>
            </span>
            <Button
              variant="ghost"
              aria-label={`Withdraw the invitation for ${i.email}`}
              onClick={() => revoke.mutate(i.id)}
            >
              Withdraw
            </Button>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function RequireTwoFactor({ orgId }: { orgId: string }) {
  const org = useOrganization(orgId);
  const update = useUpdateOrganization(orgId);
  return (
    <Card className="mb-6 p-4 text-sm">
      {update.error ? <ErrorBanner message={errorMessage(update.error)} /> : null}
      <label className="flex items-start gap-2">
        <input
          type="checkbox"
          className="mt-1"
          checked={org.data?.require_mfa ?? false}
          disabled={update.isPending}
          onChange={(e) => update.mutate({ require_mfa: e.target.checked })}
        />
        <span>
          Require two-factor authentication
          <span className="block text-slate-400">
            Members who have not turned it on cannot open this organization until they do.
          </span>
        </span>
      </label>
    </Card>
  );
}

export function MembersPage() {
  const orgId = useOrgId();
  const org = useOrganization(orgId);
  const me = useMe();
  const members = useMembers(orgId);
  const canManage = useCan(orgId, "members.manage");
  const canUpdate = useCan(orgId, "org.update");
  const changeRole = useChangeRole(orgId);
  const remove = useRemoveMember(orgId);
  const isOwner = org.data?.role === "owner";
  // Only owners may grant, change or revoke the owner role (also enforced server-side).
  const assignable = ROLES.filter((r) => r !== "owner" || isOwner);

  if (members.isPending) return <Spinner />;
  if (members.isError) return <ErrorBanner message={errorMessage(members.error)} />;

  const actionError = changeRole.error ?? remove.error;

  return (
    <>
      {canUpdate ? <RequireTwoFactor orgId={orgId} /> : null}
      {canManage ? <AddMemberForm orgId={orgId} assignable={assignable} /> : null}
      {canManage ? <Invitations orgId={orgId} /> : null}
      {actionError ? <ErrorBanner message={errorMessage(actionError)} /> : null}
      <Card className="mt-2">
        <table className="w-full text-sm">
          <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
            <tr>
              <th className="px-4 py-2 font-medium">Member</th>
              <th className="px-4 py-2 font-medium">Role</th>
              <th className="px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800">
            {members.data.map((m) => {
              const editable = canManage && (m.role !== "owner" || isOwner);
              return (
                <tr key={m.id}>
                  <td className="px-4 py-2">
                    <p className="text-slate-100">
                      {m.display_name}
                      {m.user_id === me.data?.id ? <span className="text-slate-500"> (you)</span> : null}
                    </p>
                    <p className="text-xs text-slate-500">{m.email}</p>
                  </td>
                  <td className="px-4 py-2">
                    {editable ? (
                      <select
                        aria-label={`Role for ${m.email}`}
                        className="rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-sm"
                        value={m.role}
                        onChange={(e) =>
                          changeRole.mutate({ membershipId: m.id, role: e.target.value as Role })
                        }
                      >
                        {assignable.map((r) => (
                          <option key={r} value={r}>
                            {r}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <span className="text-slate-300">{m.role}</span>
                    )}
                  </td>
                  <td className="px-4 py-2 text-right">
                    {editable ? (
                      <Button
                        variant="ghost"
                        onClick={() => {
                          if (window.confirm(`Remove ${m.email} from this organization?`)) {
                            remove.mutate(m.id);
                          }
                        }}
                      >
                        Remove
                      </Button>
                    ) : null}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </Card>
    </>
  );
}
