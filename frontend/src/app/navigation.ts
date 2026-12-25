/**
 * Main navigation. Sections whose backend does not exist yet are listed as
 * "planned" with the roadmap phase that delivers them: they are visible so the
 * product structure is discoverable, but never pretend to work.
 */
export interface NavItem {
  label: string;
  /** Path relative to /orgs/:orgId; undefined when not implemented yet. */
  path?: string;
  plannedPhase?: number;
}

export const NAV_ITEMS: NavItem[] = [
  { label: "Overview", path: "" },
  { label: "Projects", path: "projects" },
  { label: "Database Connections", path: "connections" },
  { label: "Capability Matrix", path: "capabilities" },
  { label: "Database Explorer", path: "explorer" },
  { label: "Schema Intelligence", path: "schemas" },
  { label: "Source Analysis", path: "source" },
  { label: "Dependency Graph", path: "graph" },
  { label: "Change Impact Lab", path: "change-impact" },
  { label: "Compatibility Simulator", path: "compatibility" },
  { label: "Data Contracts", path: "contracts" },
  { label: "Workload Intelligence", path: "workload" },
  { label: "Experiments & Benchmarks", path: "experiments" },
  { label: "Failure Rehearsal", path: "rehearsals" },
  { label: "Deployment Risk", path: "risk" },
  { label: "Post-Deployment Verification", path: "verification" },
  { label: "Change Passports", path: "passports" },
  { label: "GitHub Integration", path: "github" },
  { label: "AI Assistant", path: "assistant" },
  { label: "Settings & Security", path: "settings" },
];
