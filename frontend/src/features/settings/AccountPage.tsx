import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { QRCodeSVG } from "qrcode.react";
import type { FormEvent } from "react";
import { Badge, Button, Card, ErrorBanner, Field, Input, Spinner } from "../../components/ui";
import { api, errorMessage, unwrap, type Schemas } from "../../lib/api";
import { useMe, useSendVerification } from "../auth/hooks";

const securityKey = ["auth", "security"] as const;
const sessionsKey = ["auth", "sessions"] as const;

function values(event: FormEvent<HTMLFormElement>) {
  event.preventDefault();
  const data = new FormData(event.currentTarget);
  return (name: string) => String(data.get(name) ?? "");
}

function EmailCard() {
  const me = useMe();
  const state = useQuery({
    queryKey: securityKey,
    queryFn: () => unwrap(api.GET("/api/v1/auth/security")),
  });
  const send = useSendVerification();
  if (!state.data || !me.data) return null;
  const { email_verified: confirmed, email_delivery: canSend } = state.data;
  return (
    <Card className="p-4">
      <h2 className="flex items-center gap-2 text-sm font-medium text-slate-200">
        Email address
        <Badge tone={confirmed ? "emerald" : "amber"}>
          {confirmed ? "confirmed" : "not confirmed"}
        </Badge>
      </h2>
      <p className="mt-1 text-sm text-slate-400">{me.data.email}</p>
      {send.error ? <ErrorBanner message={errorMessage(send.error)} /> : null}
      {confirmed ? null : !canSend ? (
        <p className="mt-2 text-sm text-slate-400">
          This server cannot send email, so the address cannot be confirmed here.
        </p>
      ) : send.isSuccess ? (
        <p role="status" className="mt-2 text-sm text-slate-300">
          A link is on its way. Open it to confirm the address.
        </p>
      ) : (
        <Button className="mt-3" disabled={send.isPending} onClick={() => send.mutate()}>
          Send confirmation link
        </Button>
      )}
    </Card>
  );
}

function TwoFactorCard() {
  const qc = useQueryClient();
  const state = useQuery({
    queryKey: securityKey,
    queryFn: () => unwrap(api.GET("/api/v1/auth/security")),
  });
  const refresh = () => qc.invalidateQueries({ queryKey: securityKey });
  const setup = useMutation({
    mutationFn: (body: Schemas["PasswordConfirm"]) =>
      unwrap(api.POST("/api/v1/auth/mfa/setup", { body })),
  });
  const enable = useMutation({
    mutationFn: (body: Schemas["MfaCode"]) => unwrap(api.POST("/api/v1/auth/mfa/enable", { body })),
    onSuccess: () => {
      setup.reset();
      return refresh();
    },
  });
  const disable = useMutation({
    mutationFn: (body: Schemas["MfaDisable"]) =>
      unwrap(api.POST("/api/v1/auth/mfa/disable", { body })),
    onSuccess: () => {
      enable.reset();
      return refresh();
    },
  });
  const error = state.error ?? setup.error ?? enable.error ?? disable.error;
  if (state.isPending) return <Spinner />;
  return (
    <Card className="p-4">
      <h2 className="flex items-center gap-2 text-sm font-medium text-slate-200">
        Two-factor authentication
        <Badge tone={state.data?.mfa_enabled ? "emerald" : "slate"}>
          {state.data?.mfa_enabled ? "on" : "off"}
        </Badge>
      </h2>
      <p className="mt-1 text-sm text-slate-400">
        Sign-in then also needs a code from an authenticator app.
      </p>
      {error ? <ErrorBanner message={errorMessage(error)} /> : null}
      {enable.data ? (
        <div className="mt-3 rounded-md border border-amber-500/40 p-3 text-sm">
          <p className="text-amber-200">
            Save these recovery codes now. They are shown only once, and each works once if you lose
            your device.
          </p>
          <ul aria-label="Recovery codes" className="mt-2 grid grid-cols-2 gap-1 font-mono text-xs">
            {enable.data.recovery_codes.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {state.data?.mfa_enabled ? (
        <form
          className="mt-4 max-w-sm space-y-3"
          onSubmit={(e) => {
            const v = values(e);
            disable.mutate({ password: v("password"), code: v("code") });
          }}
        >
          <p className="text-sm text-slate-400">
            {state.data.recovery_codes_left} recovery codes left.
          </p>
          <Field label="Your password" htmlFor="mfa-off-password">
            <Input
              id="mfa-off-password"
              name="password"
              type="password"
              required
              autoComplete="current-password"
            />
          </Field>
          <Field label="Authenticator or recovery code" htmlFor="mfa-off-code">
            <Input id="mfa-off-code" name="code" required autoComplete="one-time-code" />
          </Field>
          <Button type="submit" variant="danger" disabled={disable.isPending}>
            Turn off
          </Button>
        </form>
      ) : setup.data ? (
        <form
          className="mt-4 max-w-sm space-y-3"
          onSubmit={(e) => enable.mutate({ code: values(e)("code") })}
        >
          <p className="text-sm text-slate-400">Scan this with your authenticator app:</p>
          <div className="w-fit rounded bg-white p-3">
            <QRCodeSVG value={setup.data.otpauth_uri} size={176} title="Setup QR code" />
          </div>
          <p className="text-xs text-slate-400">
            Or type this key: <code className="break-all text-slate-200">{setup.data.secret}</code>
          </p>
          <Field label="Code from the app" htmlFor="mfa-code">
            <Input
              id="mfa-code"
              name="code"
              required
              inputMode="numeric"
              autoComplete="one-time-code"
            />
          </Field>
          <Button type="submit" disabled={enable.isPending}>
            Turn on
          </Button>
        </form>
      ) : (
        <form
          className="mt-4 max-w-sm space-y-3"
          onSubmit={(e) => setup.mutate({ password: values(e)("password") })}
        >
          <Field label="Your password" htmlFor="mfa-password">
            <Input
              id="mfa-password"
              name="password"
              type="password"
              required
              autoComplete="current-password"
            />
          </Field>
          <Button type="submit" disabled={setup.isPending}>
            Set up
          </Button>
        </form>
      )}
    </Card>
  );
}

function PasswordCard() {
  const qc = useQueryClient();
  const change = useMutation({
    mutationFn: (body: Schemas["PasswordChange"]) =>
      unwrap(api.POST("/api/v1/auth/password", { body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: sessionsKey }),
  });
  return (
    <Card className="p-4">
      <h2 className="text-sm font-medium text-slate-200">Password</h2>
      {change.error ? <ErrorBanner message={errorMessage(change.error)} /> : null}
      {change.isSuccess ? (
        <p role="status" className="mt-2 text-sm text-emerald-300">
          Password changed. Your other sessions were signed out.
        </p>
      ) : null}
      <form
        className="mt-3 max-w-sm space-y-3"
        onSubmit={(e) => {
          const form = e.currentTarget;
          const v = values(e);
          change.mutate(
            { current_password: v("current"), new_password: v("new") },
            { onSuccess: () => form.reset() },
          );
        }}
      >
        <Field label="Current password" htmlFor="current-password">
          <Input
            id="current-password"
            name="current"
            type="password"
            required
            autoComplete="current-password"
          />
        </Field>
        <Field label="New password" htmlFor="new-password" hint="At least 12 characters.">
          <Input
            id="new-password"
            name="new"
            type="password"
            required
            minLength={12}
            autoComplete="new-password"
          />
        </Field>
        <Button type="submit" disabled={change.isPending}>
          Change password
        </Button>
      </form>
    </Card>
  );
}

function SessionsCard() {
  const qc = useQueryClient();
  const sessions = useQuery({
    queryKey: sessionsKey,
    queryFn: () => unwrap(api.GET("/api/v1/auth/sessions")),
  });
  const revoke = useMutation({
    mutationFn: (session_id: string) =>
      unwrap(api.DELETE("/api/v1/auth/sessions/{session_id}", { params: { path: { session_id } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: sessionsKey }),
  });
  const error = sessions.error ?? revoke.error;
  return (
    <Card className="p-4">
      <h2 className="text-sm font-medium text-slate-200">Signed-in sessions</h2>
      {error ? <ErrorBanner message={errorMessage(error)} /> : null}
      <ul className="mt-2 divide-y divide-slate-800 text-sm">
        {sessions.data?.map((s) => (
          <li key={s.id} className="flex items-center justify-between gap-3 py-2">
            <div className="min-w-0">
              <p className="truncate text-slate-300">{s.user_agent ?? "Unknown client"}</p>
              <p className="text-xs text-slate-500">
                {s.ip_address ?? "unknown address"} · last used{" "}
                {new Date(s.last_seen_at).toLocaleString()}
              </p>
            </div>
            {s.current ? (
              <Badge tone="sky">this session</Badge>
            ) : (
              <Button
                variant="secondary"
                disabled={revoke.isPending}
                onClick={() => revoke.mutate(s.id)}
              >
                Sign out
              </Button>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}

export function AccountPage() {
  return (
    <div className="space-y-6">
      <EmailCard />
      <TwoFactorCard />
      <PasswordCard />
      <SessionsCard />
    </div>
  );
}
