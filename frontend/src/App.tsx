import "./index.css";

const foundationItems = [
  {
    label: "Backend",
    value: "FastAPI + async SQLAlchemy",
    detail: "Health checks, request IDs, security headers, structured logs.",
  },
  {
    label: "Database",
    value: "Neon Postgres + Alembic",
    detail: "Pooled connection guidance and a baseline migration.",
  },
  {
    label: "Frontend",
    value: "React + Vite + Tailwind",
    detail: "TypeScript, ESLint, Prettier, and a Vitest smoke test.",
  },
] as const;

export default function App() {
  return (
    <main className="min-h-screen bg-slate-950 text-slate-100">
      <div className="mx-auto flex min-h-screen max-w-5xl flex-col justify-center px-6 py-16">
        <p className="text-sm font-semibold tracking-[0.2em] text-emerald-400 uppercase">
          Phase 0 · Foundation
        </p>
        <h1 className="mt-4 text-4xl font-semibold tracking-tight sm:text-6xl">
          Finance Dashboard
        </h1>
        <p className="mt-6 max-w-2xl text-lg leading-8 text-slate-300">
          The foundation is running. Authentication, bank connections, spending insights, and
          supportive savings advice arrive in later phases.
        </p>

        <dl className="mt-12 grid gap-4 sm:grid-cols-3">
          {foundationItems.map((item) => (
            <div
              key={item.label}
              className="rounded-2xl border border-slate-800 bg-slate-900/60 p-5"
            >
              <dt className="text-xs font-semibold tracking-[0.15em] text-slate-400 uppercase">
                {item.label}
              </dt>
              <dd className="mt-2 text-base font-medium text-slate-100">{item.value}</dd>
              <dd className="mt-2 text-sm leading-6 text-slate-400">{item.detail}</dd>
            </div>
          ))}
        </dl>

        <p className="mt-12 max-w-2xl text-sm leading-6 text-slate-500">
          Privacy first: raw transactions, merchant names, locations, balances, and personal data
          are never stored. AI receives only discretionary category totals.
        </p>
      </div>
    </main>
  );
}
