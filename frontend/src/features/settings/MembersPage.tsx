import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { Button, Card, ErrorBanner, Field, Input, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useMe } from "../auth/hooks";
import { useCan, useOrganization, useOrgId } from "../organizations/hooks";
import { ROLES, useAddMember, useChangeRole, useMembers, useRemoveMember, type Role } from "./hooks";

const schema = z.object({
  email: z.email("Enter a valid email address."),
  role: z.enum(["viewer", "analyst", "maintainer", "admin", "owner"]),
});

function AddMemberForm({ orgId, assignable }: { orgId: string; assignable: Role[] }) {
  const add = useAddMember(orgId);
  const form = useForm<z.infer<typeof schema>>({
    resolver: zodResolver(schema),
    defaultValues: { role: "viewer" },
  });
  const onSubmit = form.handleSubmit(async (values) => {
    await add.mutateAsync(values).then(() => form.reset({ email: "", role: "viewer" })).catch(() => {});
  });
  return (
    <Card className="mb-6 p-4">
      <form onSubmit={onSubmit} noValidate aria-label="Add member" className="space-y-3">
        {add.error ? <ErrorBanner message={errorMessage(add.error)} /> : null}
        <p className="text-sm text-slate-400">
          Add someone who already has a DBChangeLab account. Email invitations are not implemented
          yet.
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
          <Button type="submit" disabled={add.isPending}>
            Add member
          </Button>
        </div>
      </form>
    </Card>
  );
}

export function MembersPage() {
  const orgId = useOrgId();
  const org = useOrganization(orgId);
  const me = useMe();
  const members = useMembers(orgId);
  const canManage = useCan(orgId, "members.manage");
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
      {canManage ? <AddMemberForm orgId={orgId} assignable={assignable} /> : null}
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
