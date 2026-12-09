import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { Link, Navigate, useNavigate } from "react-router";
import { z } from "zod";
import { Button, ErrorBanner, Field, Input } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { AuthLayout } from "./AuthLayout";
import { useMe, useRegister } from "./hooks";

const schema = z
  .object({
    display_name: z.string().trim().min(1, "Enter your name.").max(120),
    email: z.email("Enter a valid email address."),
    password: z.string().min(12, "Use at least 12 characters.").max(128),
    confirm: z.string(),
  })
  .refine((v) => v.password === v.confirm, {
    path: ["confirm"],
    message: "Passwords do not match.",
  });
type Values = z.infer<typeof schema>;

export function RegisterPage() {
  const me = useMe();
  const register = useRegister();
  const navigate = useNavigate();
  const form = useForm<Values>({ resolver: zodResolver(schema) });
  const errors = form.formState.errors;

  if (me.data) return <Navigate to="/" replace />;

  const onSubmit = form.handleSubmit(async ({ confirm: _confirm, ...body }) => {
    await register.mutateAsync(body).then(() => navigate("/", { replace: true })).catch(() => {});
  });

  return (
    <AuthLayout title="Create your account">
      <form onSubmit={onSubmit} className="space-y-4" noValidate>
        {register.error ? <ErrorBanner message={errorMessage(register.error)} /> : null}
        <Field label="Name" htmlFor="display_name" error={errors.display_name?.message}>
          <Input id="display_name" autoComplete="name" {...form.register("display_name")} />
        </Field>
        <Field label="Email" htmlFor="email" error={errors.email?.message}>
          <Input id="email" type="email" autoComplete="email" {...form.register("email")} />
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
        <Field label="Confirm password" htmlFor="confirm" error={errors.confirm?.message}>
          <Input id="confirm" type="password" autoComplete="new-password" {...form.register("confirm")} />
        </Field>
        <Button type="submit" className="w-full" disabled={register.isPending}>
          {register.isPending ? "Creating account…" : "Create account"}
        </Button>
        <p className="text-center text-sm text-slate-400">
          Already registered?{" "}
          <Link to="/login" className="text-sky-400 hover:underline">
            Sign in
          </Link>
        </p>
      </form>
    </AuthLayout>
  );
}
