import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { Link, useNavigate } from "react-router";
import { z } from "zod";
import { Button, ErrorBanner, Field, Input, Spinner } from "../../components/ui";
import { api, errorMessage, unwrap } from "../../lib/api";
import { AuthLayout } from "./AuthLayout";
import { useLogout, useMe, useRegister } from "./hooks";

const schema = z.object({
  display_name: z.string().trim().min(1, "Enter your name.").max(120),
  password: z.string().min(12, "Use at least 12 characters.").max(128),
});

function SignUp({ email, token }: { email: string; token: string }) {
  const register = useRegister();
  const navigate = useNavigate();
  const form = useForm<z.infer<typeof schema>>({ resolver: zodResolver(schema) });
  const errors = form.formState.errors;
  const onSubmit = form.handleSubmit(async (values) => {
    await register
      .mutateAsync({ ...values, email, invitation: token })
      .then(() => navigate("/", { replace: true }))
      .catch(() => {});
  });
  return (
    <form onSubmit={onSubmit} noValidate className="space-y-4">
      {register.error ? <ErrorBanner message={errorMessage(register.error)} /> : null}
      <Field label="Name" htmlFor="display_name" error={errors.display_name?.message}>
        <Input id="display_name" autoComplete="name" {...form.register("display_name")} />
      </Field>
      <Field
        label="Password"
        htmlFor="password"
        error={errors.password?.message}
        hint="At least 12 characters."
      >
        <Input
          id="password"
          type="password"
          autoComplete="new-password"
          {...form.register("password")}
        />
      </Field>
      <Button type="submit" className="w-full" disabled={register.isPending}>
        Create account and join
      </Button>
    </form>
  );
}

export function InvitationPage() {
  // In the fragment, which browsers do not send to servers.
  const [token] = useState(
    () => new URLSearchParams(window.location.hash.slice(1)).get("token") ?? "",
  );
  const me = useMe();
  const logout = useLogout();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const preview = useQuery({
    queryKey: ["invitation", token],
    queryFn: () => unwrap(api.POST("/api/v1/auth/invitations/preview", { body: { token } })),
    enabled: token !== "",
    retry: false,
    staleTime: Infinity, // used up once accepted
  });
  const accept = useMutation({
    mutationFn: () => unwrap(api.POST("/api/v1/auth/invitations/accept", { body: { token } })),
    onSuccess: async ({ org_id }) => {
      await qc.invalidateQueries({ queryKey: ["organizations"] });
      await navigate(`/orgs/${org_id}`, { replace: true });
    },
  });

  if (!token) {
    return (
      <AuthLayout title="Invitation">
        <ErrorBanner message="This link is incomplete. Open the whole link you received." />
      </AuthLayout>
    );
  }
  if (preview.isPending || me.isPending) return <Spinner />;
  if (preview.isError) {
    return (
      <AuthLayout title="Invitation">
        <ErrorBanner message={errorMessage(preview.error)} />
      </AuthLayout>
    );
  }
  const { organization, email, role, has_account } = preview.data;
  return (
    <AuthLayout title={`Join ${organization}`}>
      <p className="mb-4 text-sm text-slate-300">
        {email} is invited as {role}.
      </p>
      {accept.error ? <ErrorBanner message={errorMessage(accept.error)} /> : null}
      {me.data?.email === email ? (
        <Button className="w-full" disabled={accept.isPending} onClick={() => accept.mutate()}>
          Join
        </Button>
      ) : me.data ? (
        <div className="space-y-3 text-sm text-slate-300">
          <p>You are signed in as {me.data.email}. Sign out to use this invitation.</p>
          <Button className="w-full" onClick={() => logout.mutate()}>
            Sign out
          </Button>
        </div>
      ) : has_account ? (
        <Link
          to="/login"
          state={{ from: `/invitation#token=${token}` }}
          className="text-sm text-sky-400 hover:underline"
        >
          Sign in to join
        </Link>
      ) : (
        <SignUp email={email} token={token} />
      )}
    </AuthLayout>
  );
}
