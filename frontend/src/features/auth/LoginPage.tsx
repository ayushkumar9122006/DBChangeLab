import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { Link, Navigate, useLocation, useNavigate } from "react-router";
import { z } from "zod";
import { Button, ErrorBanner, Field, Input } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { AuthLayout } from "./AuthLayout";
import { useLogin, useMe } from "./hooks";

const schema = z.object({
  email: z.email("Enter a valid email address."),
  password: z.string().min(1, "Enter your password."),
});
type Values = z.infer<typeof schema>;

export function LoginPage() {
  const me = useMe();
  const login = useLogin();
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state as { from?: string } | null)?.from ?? "/";
  const form = useForm<Values>({ resolver: zodResolver(schema) });

  if (me.data) return <Navigate to={from} replace />;

  const onSubmit = form.handleSubmit(async (values) => {
    await login.mutateAsync(values).then(() => navigate(from, { replace: true })).catch(() => {});
  });

  return (
    <AuthLayout title="Sign in">
      <form onSubmit={onSubmit} className="space-y-4" noValidate>
        {login.error ? <ErrorBanner message={errorMessage(login.error)} /> : null}
        <Field label="Email" htmlFor="email" error={form.formState.errors.email?.message}>
          <Input id="email" type="email" autoComplete="username" {...form.register("email")} />
        </Field>
        <Field label="Password" htmlFor="password" error={form.formState.errors.password?.message}>
          <Input
            id="password"
            type="password"
            autoComplete="current-password"
            {...form.register("password")}
          />
        </Field>
        <Button type="submit" className="w-full" disabled={login.isPending}>
          {login.isPending ? "Signing in…" : "Sign in"}
        </Button>
        <p className="text-center text-sm text-slate-400">
          No account?{" "}
          <Link to="/register" className="text-sky-400 hover:underline">
            Create one
          </Link>
        </p>
      </form>
    </AuthLayout>
  );
}
