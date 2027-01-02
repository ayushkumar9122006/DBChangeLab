import { zodResolver } from "@hookform/resolvers/zod";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from "react-router";
import { z } from "zod";
import { Button, ErrorBanner, Field, Input } from "../../components/ui";
import { ApiError, errorMessage } from "../../lib/api";
import { AuthLayout } from "./AuthLayout";
import { useLogin, useMe, useSignInOptions, useSsoCode } from "./hooks";

const schema = z.object({
  email: z.email("Enter a valid email address."),
  password: z.string().min(1, "Enter your password."),
  code: z.string().optional(),
});
type Values = z.infer<typeof schema>;

const SSO_ERRORS: Record<string, string> = {
  expired: "The sign-in took too long or was started elsewhere. Try again.",
  refused: "The sign-in was cancelled.",
  unavailable: "The sign-in provider could not be reached or refused the request. Try again later.",
  rejected: "The sign-in provider's answer could not be trusted.",
  email_unverified: "The sign-in provider has not confirmed your email address.",
  link_unverified:
    "An account with your email address exists, but the address was never confirmed here. Sign in with its password and confirm the address first.",
  already_linked: "The account with your email address belongs to another identity.",
  domain: "Your email address is not allowed to sign in here.",
  closed: "You have no account here, and sign-up is closed.",
  inactive: "This account has been turned off.",
};

function SsoCodeForm() {
  const verify = useSsoCode();
  const navigate = useNavigate();
  const [code, setCode] = useState("");
  return (
    <AuthLayout title="Sign in">
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          verify.mutate(code.trim(), { onSuccess: () => navigate("/", { replace: true }) });
        }}
      >
        {verify.error ? <ErrorBanner message={errorMessage(verify.error)} /> : null}
        <Field label="Authentication code" htmlFor="code" hint="From your authenticator app, or a recovery code.">
          <Input
            id="code"
            autoComplete="one-time-code"
            autoFocus
            required
            value={code}
            onChange={(e) => setCode(e.target.value)}
          />
        </Field>
        <Button type="submit" className="w-full" disabled={verify.isPending}>
          Continue
        </Button>
        <p className="text-center text-sm">
          <Link to="/login" className="text-sky-400 hover:underline">
            Start again
          </Link>
        </p>
      </form>
    </AuthLayout>
  );
}

export function LoginPage() {
  const [params] = useSearchParams();
  const options = useSignInOptions();
  const ssoError = params.get("sso_error");
  const me = useMe();
  const login = useLogin();
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state as { from?: string } | null)?.from ?? "/";
  const form = useForm<Values>({ resolver: zodResolver(schema) });

  const code = login.error instanceof ApiError ? login.error.code : undefined;
  const [needsCode, setNeedsCode] = useState(false);
  if (code === "mfa_required" && !needsCode) setNeedsCode(true);

  if (me.data) return <Navigate to={from} replace />;

  if (params.get("sso") === "code") return <SsoCodeForm />;

  const onSubmit = form.handleSubmit(async ({ code: typed, ...values }) => {
    await login.mutateAsync({ ...values, code: typed?.trim() || undefined }).then(() => navigate(from, { replace: true })).catch(() => {});
  });

  return (
    <AuthLayout title="Sign in">
      {ssoError ? (
        <div className="mb-4">
          <ErrorBanner message={SSO_ERRORS[ssoError] ?? "The sign-in did not work. Try again."} />
        </div>
      ) : null}
      {options.data?.sso_label ? (
        <>
          <a
            href="/api/v1/auth/oidc/start"
            className="block rounded border border-slate-700 px-3 py-2 text-center text-sm text-slate-200 hover:border-slate-400"
          >
            Continue with {options.data.sso_label}
          </a>
          <p className="my-4 text-center text-xs text-slate-500">or with a password</p>
        </>
      ) : null}
      <form onSubmit={onSubmit} className="space-y-4" noValidate>
        {login.error && code !== "mfa_required" ? <ErrorBanner message={errorMessage(login.error)} /> : null}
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
        {needsCode ? (
          <Field
            label="Authentication code"
            htmlFor="code"
            hint="From your authenticator app, or a recovery code."
          >
            <Input id="code" autoComplete="one-time-code" autoFocus {...form.register("code")} />
          </Field>
        ) : null}
        <Button type="submit" className="w-full" disabled={login.isPending}>
          {login.isPending ? "Signing in…" : "Sign in"}
        </Button>
        <p className="text-center text-sm">
          <Link to="/forgot-password" className="text-sky-400 hover:underline">
            Forgot your password?
          </Link>
        </p>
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
