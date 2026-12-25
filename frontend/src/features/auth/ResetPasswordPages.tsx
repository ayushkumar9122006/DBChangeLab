import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { Link } from "react-router";
import { z } from "zod";
import { Button, ErrorBanner, Field, Input } from "../../components/ui";
import { api, errorMessage, unwrap, type Schemas } from "../../lib/api";
import { AuthLayout } from "./AuthLayout";

const requestSchema = z.object({ email: z.email("Enter a valid email address.") });

export function ForgotPasswordPage() {
  const request = useMutation({
    mutationFn: (body: Schemas["PasswordResetRequest"]) =>
      unwrap(api.POST("/api/v1/auth/password-reset", { body })),
  });
  const form = useForm<z.infer<typeof requestSchema>>({ resolver: zodResolver(requestSchema) });
  return (
    <AuthLayout title="Reset your password">
      {request.isSuccess ? (
        <p role="status" className="text-sm text-slate-300">
          If an account uses this address, a link is on its way. It works once and expires soon.
        </p>
      ) : (
        <form
          noValidate
          className="space-y-4"
          onSubmit={form.handleSubmit((values) => request.mutate(values))}
        >
          {request.error ? <ErrorBanner message={errorMessage(request.error)} /> : null}
          <Field label="Email" htmlFor="email" error={form.formState.errors.email?.message}>
            <Input id="email" type="email" autoComplete="username" {...form.register("email")} />
          </Field>
          <Button type="submit" className="w-full" disabled={request.isPending}>
            Send reset link
          </Button>
        </form>
      )}
      <BackToSignIn />
    </AuthLayout>
  );
}

const resetSchema = z
  .object({
    password: z.string().min(12, "Use at least 12 characters.").max(128),
    confirm: z.string(),
  })
  .refine((v) => v.password === v.confirm, {
    path: ["confirm"],
    message: "Passwords do not match.",
  });

export function ResetPasswordPage() {
  // Read once: the token is in the fragment, which browsers do not send to servers.
  const [token] = useState(() => new URLSearchParams(window.location.hash.slice(1)).get("token"));
  const reset = useMutation({
    mutationFn: (body: Schemas["PasswordResetConfirm"]) =>
      unwrap(api.POST("/api/v1/auth/password-reset/confirm", { body })),
  });
  const form = useForm<z.infer<typeof resetSchema>>({ resolver: zodResolver(resetSchema) });
  const errors = form.formState.errors;
  if (!token) {
    return (
      <AuthLayout title="Choose a new password">
        <ErrorBanner message="This link is incomplete. Open the whole link from the email." />
        <BackToSignIn />
      </AuthLayout>
    );
  }
  return (
    <AuthLayout title="Choose a new password">
      {reset.isSuccess ? (
        <p role="status" className="text-sm text-slate-300">
          Your password is changed and every session was signed out.
        </p>
      ) : (
        <form
          noValidate
          className="space-y-4"
          onSubmit={form.handleSubmit((v) => reset.mutate({ token, new_password: v.password }))}
        >
          {reset.error ? <ErrorBanner message={errorMessage(reset.error)} /> : null}
          <Field
            label="New password"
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
          <Field label="Confirm password" htmlFor="confirm" error={errors.confirm?.message}>
            <Input
              id="confirm"
              type="password"
              autoComplete="new-password"
              {...form.register("confirm")}
            />
          </Field>
          <Button type="submit" className="w-full" disabled={reset.isPending}>
            Change password
          </Button>
        </form>
      )}
      <BackToSignIn />
    </AuthLayout>
  );
}

function BackToSignIn() {
  return (
    <p className="mt-4 text-center text-sm">
      <Link to="/login" className="text-sky-400 hover:underline">
        Back to sign in
      </Link>
    </p>
  );
}
