import type { ReactNode } from "react";

export function AuthLayout({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex min-h-screen items-center justify-center px-4">
      <div className="w-full max-w-sm">
        <div className="mb-8 text-center">
          <p className="font-mono text-sm tracking-wider text-sky-400">DBChangeLab</p>
          <p className="mt-1 text-xs text-slate-500">
            Know the impact. Rehearse the failure. Verify the change.
          </p>
        </div>
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-6">
          <h1 className="mb-5 text-lg font-semibold text-slate-100">{title}</h1>
          {children}
        </div>
      </div>
    </div>
  );
}
