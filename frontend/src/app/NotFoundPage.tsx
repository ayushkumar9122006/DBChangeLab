import { Link } from "react-router";

export function NotFoundPage() {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-2">
      <p className="font-mono text-sm text-slate-500">404</p>
      <p className="text-slate-300">This page does not exist.</p>
      <Link to="/" className="text-sm text-sky-400 hover:underline">
        Go home
      </Link>
    </div>
  );
}
