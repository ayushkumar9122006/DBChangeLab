import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { useNavigate } from "react-router";
import { z } from "zod";
import { Button, ErrorBanner, Field, Input } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { AuthLayout } from "../auth/AuthLayout";
import { useCreateOrganization } from "./hooks";

const schema = z.object({ name: z.string().trim().min(1, "Enter a name.").max(120) });

export function CreateOrganizationPage() {
  const create = useCreateOrganization();
  const navigate = useNavigate();
  const form = useForm<z.infer<typeof schema>>({ resolver: zodResolver(schema) });

  const onSubmit = form.handleSubmit(async (values) => {
    await create
      .mutateAsync(values)
      .then((org) => navigate(`/orgs/${org.id}`, { replace: true }))
      .catch(() => {});
  });

  return (
    <AuthLayout title="Create an organization">
      <p className="mb-4 text-sm text-slate-400">
        Organizations own projects, database connections and change evidence. Data never crosses
        organization boundaries.
      </p>
      <form onSubmit={onSubmit} className="space-y-4" noValidate>
        {create.error ? <ErrorBanner message={errorMessage(create.error)} /> : null}
        <Field label="Organization name" htmlFor="name" error={form.formState.errors.name?.message}>
          <Input id="name" {...form.register("name")} />
        </Field>
        <Button type="submit" className="w-full" disabled={create.isPending}>
          Create organization
        </Button>
      </form>
    </AuthLayout>
  );
}
