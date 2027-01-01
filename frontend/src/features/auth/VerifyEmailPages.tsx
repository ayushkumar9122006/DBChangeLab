import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { Button, ErrorBanner, Spinner } from "../../components/ui";
import { api, errorMessage, unwrap } from "../../lib/api";
import { AuthLayout } from "./AuthLayout";
import { useLogout, useMe, useSendVerification } from "./hooks";

/** Shown instead of the application while the server insists on a confirmed address. */
export function ConfirmEmailPage({ email }: { email: string }) {
  const send = useSendVerification();
  const logout = useLogout();
  return (
    <AuthLayout title="Confirm your email address">
      <p className="text-sm text-slate-300">
        We sent a link to <strong>{email}</strong>. Open it to start using your account.
      </p>
      {send.error ? <ErrorBanner message={errorMessage(send.error)} /> : null}
      {send.isSuccess ? (
        <p role="status" className="mt-3 text-sm text-slate-300">
          A new link is on its way. Earlier links no longer work.
        </p>
      ) : null}
      <div className="mt-4 flex gap-2">
        <Button disabled={send.isPending} onClick={() => send.mutate()}>
          Send a new link
        </Button>
        <Button variant="secondary" onClick={() => logout.mutate()}>
          Sign out
        </Button>
      </div>
    </AuthLayout>
  );
}

/** Where the emailed link leads. Confirming needs a click: mail scanners open links too. */
export function VerifyEmailPage() {
  // In the fragment, which browsers do not send to servers. Kept in the state of the sign-in
  // link, because signing in leaves this page.
  const [token] = useState(
    () => new URLSearchParams(window.location.hash.slice(1)).get("token") ?? "",
  );
  const qc = useQueryClient();
  const me = useMe();
  const logout = useLogout();
  const confirm = useMutation({
    mutationFn: () =>
      unwrap(api.POST("/api/v1/auth/email-verification/confirm", { body: { token } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["auth"] }),
  });
  return (
    <AuthLayout title="Confirm your email address">
      {me.isPending ? (
        <Spinner />
      ) : !token ? (
        <ErrorBanner message="This link is incomplete. Open the whole link from the email." />
      ) : confirm.isSuccess ? (
        <p role="status" className="text-sm text-slate-300">
          Your address is confirmed.{" "}
          <Link to="/" className="text-sky-400 hover:underline">
            Continue
          </Link>
        </p>
      ) : !me.data ? (
        <p className="text-sm text-slate-300">
          <Link
            to="/login"
            state={{ from: `/verify-email#token=${token}` }}
            className="text-sky-400 hover:underline"
          >
            Sign in
          </Link>{" "}
          to the account this link was sent for.
        </p>
      ) : (
        <div className="space-y-4">
          {confirm.error ? <ErrorBanner message={errorMessage(confirm.error)} /> : null}
          <p className="text-sm text-slate-300">
            You are signed in as <strong>{me.data.email}</strong>.
          </p>
          <div className="flex gap-2">
            <Button disabled={confirm.isPending} onClick={() => confirm.mutate()}>
              Confirm this address
            </Button>
            <Button variant="secondary" onClick={() => logout.mutate()}>
              Use another account
            </Button>
          </div>
        </div>
      )}
    </AuthLayout>
  );
}
