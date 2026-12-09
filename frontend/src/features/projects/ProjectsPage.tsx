import { zodResolver } from "@hookform/resolvers/zod";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { Link } from "react-router";
import { z } from "zod";
import {
  Button,
  Card,
  EmptyState,
  ErrorBanner,
  Field,
  Input,
  PageHeader,
  Spinner,
  Textarea,
} from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useCan, useOrgId } from "../organizations/hooks";
import { useCreateProject, useProjects } from "./hooks";

const schema = z.object({
  name: z.string().trim().min(1, "Enter a name.").max(120),
  description: z.string().trim().max(2000),
});
type Values = z.infer<typeof schema>;

function CreateProjectForm({ orgId, onDone }: { orgId: string; onDone: () => void }) {
  const create = useCreateProject(orgId);
  const form = useForm<Values>({ resolver: zodResolver(schema), defaultValues: { description: "" } });
  const onSubmit = form.handleSubmit(async (values) => {
    await create.mutateAsync(values).then(onDone).catch(() => {});
  });
  return (
    <Card className="mb-6 p-4">
      <form onSubmit={onSubmit} className="space-y-4" noValidate aria-label="Create project">
        {create.error ? <ErrorBanner message={errorMessage(create.error)} /> : null}
        <Field label="Project name" htmlFor="project-name" error={form.formState.errors.name?.message}>
          <Input id="project-name" {...form.register("name")} />
        </Field>
        <Field label="Description" htmlFor="project-description">
          <Textarea id="project-description" rows={2} {...form.register("description")} />
        </Field>
        <div className="flex gap-2">
          <Button type="submit" disabled={create.isPending}>
            Create project
          </Button>
          <Button type="button" variant="ghost" onClick={onDone}>
            Cancel
          </Button>
        </div>
      </form>
    </Card>
  );
}

export function ProjectsPage() {
  const orgId = useOrgId();
  const [cursor, setCursor] = useState<string | undefined>();
  const projects = useProjects(orgId, cursor);
  const canCreate = useCan(orgId, "project.create");
  const [creating, setCreating] = useState(false);

  return (
    <>
      <PageHeader
        title="Projects"
        description="A project groups the repositories, database connections and changes of one application or service."
        actions={
          canCreate && !creating ? <Button onClick={() => setCreating(true)}>New project</Button> : null
        }
      />
      {creating ? <CreateProjectForm orgId={orgId} onDone={() => setCreating(false)} /> : null}
      {projects.isPending ? (
        <Spinner />
      ) : projects.isError ? (
        <ErrorBanner message={errorMessage(projects.error)} />
      ) : projects.data.items.length === 0 ? (
        <EmptyState
          title="No projects yet"
          description={
            canCreate
              ? "Create a project to start organizing your applications and databases."
              : "Nobody has created a project in this organization yet. Ask a maintainer to create one."
          }
        />
      ) : (
        <>
          <Card>
            <ul className="divide-y divide-slate-800">
              {projects.data.items.map((p) => (
                <li key={p.id}>
                  <Link
                    to={`/orgs/${orgId}/projects/${p.id}`}
                    className="block px-4 py-3 hover:bg-slate-900"
                  >
                    <p className="text-sm font-medium text-slate-100">{p.name}</p>
                    <p className="font-mono text-xs text-slate-500">{p.slug}</p>
                    {p.description ? (
                      <p className="mt-1 text-sm text-slate-400">{p.description}</p>
                    ) : null}
                  </Link>
                </li>
              ))}
            </ul>
          </Card>
          <div className="mt-3 flex gap-2">
            {cursor ? (
              <Button variant="secondary" onClick={() => setCursor(undefined)}>
                First page
              </Button>
            ) : null}
            {projects.data.next_cursor ? (
              <Button variant="secondary" onClick={() => setCursor(projects.data.next_cursor ?? undefined)}>
                Next page
              </Button>
            ) : null}
          </div>
        </>
      )}
    </>
  );
}
