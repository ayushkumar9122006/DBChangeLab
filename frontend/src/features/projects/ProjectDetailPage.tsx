import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { Link, useNavigate, useParams } from "react-router";
import { z } from "zod";
import {
  Button,
  Card,
  ErrorBanner,
  Field,
  Input,
  PageHeader,
  Spinner,
  Textarea,
} from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useCan, useOrgId } from "../organizations/hooks";
import { useDeleteProject, useProject, useUpdateProject, type Project } from "./hooks";

const schema = z.object({
  name: z.string().trim().min(1, "Enter a name.").max(120),
  description: z.string().trim().max(2000),
});

function EditForm({ orgId, project }: { orgId: string; project: Project }) {
  const update = useUpdateProject(orgId, project.id);
  const form = useForm<z.infer<typeof schema>>({
    resolver: zodResolver(schema),
    values: { name: project.name, description: project.description },
  });
  const onSubmit = form.handleSubmit(async (values) => {
    await update.mutateAsync(values).catch(() => {});
  });
  return (
    <form onSubmit={onSubmit} className="space-y-4" noValidate aria-label="Edit project">
      {update.error ? <ErrorBanner message={errorMessage(update.error)} /> : null}
      <Field label="Name" htmlFor="edit-name" error={form.formState.errors.name?.message}>
        <Input id="edit-name" {...form.register("name")} />
      </Field>
      <Field label="Description" htmlFor="edit-description">
        <Textarea id="edit-description" rows={3} {...form.register("description")} />
      </Field>
      <Button type="submit" disabled={update.isPending || !form.formState.isDirty}>
        Save changes
      </Button>
    </form>
  );
}

export function ProjectDetailPage() {
  const orgId = useOrgId();
  const { projectId = "" } = useParams();
  const project = useProject(orgId, projectId);
  const canUpdate = useCan(orgId, "project.update");
  const canDelete = useCan(orgId, "project.delete");
  const remove = useDeleteProject(orgId, projectId);
  const navigate = useNavigate();

  if (project.isPending) return <Spinner />;
  if (project.isError) return <ErrorBanner message={errorMessage(project.error)} />;
  const p = project.data;

  return (
    <>
      <PageHeader title={p.name} description={`Slug: ${p.slug}`} />
      <div className="grid gap-6 lg:grid-cols-2">
        <Card className="p-4">
          <h2 className="mb-4 text-sm font-medium text-slate-300">Details</h2>
          {canUpdate ? (
            <EditForm orgId={orgId} project={p} />
          ) : (
            <p className="text-sm text-slate-400">{p.description || "No description."}</p>
          )}
        </Card>
        <Card className="p-4">
          <h2 className="text-sm font-medium text-slate-300">Database connections</h2>
          <p className="mt-1 text-sm text-slate-400">
            Read-only connections to this project&apos;s databases.
          </p>
          <Link to={`/orgs/${orgId}/connections?project=${p.id}`}>
            <Button variant="secondary" className="mt-3">
              Manage connections
            </Button>
          </Link>
          <h2 className="mt-5 text-sm font-medium text-slate-300">Source code</h2>
          <p className="mt-1 text-sm text-slate-400">
            GitHub repositories whose code uses these databases.
          </p>
          <Link to={`/orgs/${orgId}/source?project=${p.id}`}>
            <Button variant="secondary" className="mt-3">
              Manage repositories
            </Button>
          </Link>
        </Card>
      </div>
      {canDelete ? (
        <Card className="mt-6 border-rose-500/30 p-4">
          <h2 className="text-sm font-medium text-rose-300">Delete project</h2>
          <p className="mt-1 text-sm text-slate-400">This cannot be undone.</p>
          {remove.error ? <ErrorBanner message={errorMessage(remove.error)} /> : null}
          <Button
            variant="danger"
            className="mt-3"
            disabled={remove.isPending}
            onClick={() => {
              if (window.confirm(`Delete project "${p.name}"?`)) {
                remove
                  .mutateAsync()
                  .then(() => navigate(`/orgs/${orgId}/projects`))
                  .catch(() => {});
              }
            }}
          >
            Delete project
          </Button>
        </Card>
      ) : null}
    </>
  );
}
