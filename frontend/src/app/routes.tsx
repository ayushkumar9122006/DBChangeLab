import { Navigate, type RouteObject } from "react-router";
import { ChangeImpactPage } from "../features/changes/ChangeImpactPage";
import { CompatibilityPage } from "../features/compatibility/CompatibilityPage";
import { ContractsPage } from "../features/contracts/ContractsPage";
import { WorkloadPage } from "../features/workload/WorkloadPage";
import { ExperimentsPage } from "../features/experiments/ExperimentsPage";
import { RehearsalPage } from "../features/experiments/RehearsalPage";
import { RiskPage } from "../features/risk/RiskPage";
import { AssistantPage } from "../features/assistant/AssistantPage";
import { PassportPage } from "../features/passports/PassportPage";
import { VerificationPage } from "../features/verification/VerificationPage";
import { InvitationPage } from "../features/auth/InvitationPage";
import { LoginPage } from "../features/auth/LoginPage";
import { RegisterPage } from "../features/auth/RegisterPage";
import { VerifyEmailPage } from "../features/auth/VerifyEmailPages";
import { ForgotPasswordPage, ResetPasswordPage } from "../features/auth/ResetPasswordPages";
import { RequireAuth } from "../features/auth/RequireAuth";
import { ConnectionDetailPage } from "../features/connections/ConnectionDetailPage";
import { ConnectionsPage } from "../features/connections/ConnectionsPage";
import { NewConnectionPage } from "../features/connections/NewConnectionPage";
import { CreateOrganizationPage } from "../features/organizations/CreateOrganizationPage";
import { HomeRedirect } from "../features/organizations/HomeRedirect";
import { GraphPage } from "../features/graph/GraphPage";
import { OverviewPage } from "../features/overview/OverviewPage";
import { ProjectDetailPage } from "../features/projects/ProjectDetailPage";
import { ProjectsPage } from "../features/projects/ProjectsPage";
import { CapabilityMatrixPage } from "../features/schemas/CapabilityMatrixPage";
import { ExplorerPage } from "../features/schemas/ExplorerPage";
import { SchemaIntelligencePage } from "../features/schemas/SchemaIntelligencePage";
import { GithubPage, GithubSetupPage } from "../features/source/GithubPage";
import { ScanPage } from "../features/source/ScanPage";
import { SourcePage } from "../features/source/SourcePage";
import { AccountPage } from "../features/settings/AccountPage";
import { AuditLogPage } from "../features/settings/AuditLogPage";
import { MembersPage } from "../features/settings/MembersPage";
import { SettingsLayout } from "../features/settings/SettingsLayout";
import { AppShell } from "./AppShell";
import { NotFoundPage } from "./NotFoundPage";

export const routes: RouteObject[] = [
  { path: "/login", element: <LoginPage /> },
  { path: "/register", element: <RegisterPage /> },
  { path: "/forgot-password", element: <ForgotPasswordPage /> },
  { path: "/reset-password", element: <ResetPasswordPage /> },
  { path: "/verify-email", element: <VerifyEmailPage /> },
  { path: "/invitation", element: <InvitationPage /> },
  {
    element: <RequireAuth />,
    children: [
      { path: "/", element: <HomeRedirect /> },
      { path: "/onboarding", element: <CreateOrganizationPage /> },
      // GitHub App "Setup URL": GitHub redirects here after an installation.
      { path: "/github/setup", element: <GithubSetupPage /> },
      {
        path: "/orgs/:orgId",
        element: <AppShell />,
        children: [
          { index: true, element: <OverviewPage /> },
          { path: "projects", element: <ProjectsPage /> },
          { path: "projects/:projectId", element: <ProjectDetailPage /> },
          { path: "connections", element: <ConnectionsPage /> },
          { path: "connections/new", element: <NewConnectionPage /> },
          {
            path: "connections/:projectId/:connectionId",
            element: <ConnectionDetailPage />,
          },
          { path: "capabilities", element: <CapabilityMatrixPage /> },
          { path: "explorer", element: <ExplorerPage /> },
          { path: "schemas", element: <SchemaIntelligencePage /> },
          { path: "source", element: <SourcePage /> },
          { path: "source/:projectId/scans/:scanId", element: <ScanPage /> },
          { path: "graph", element: <GraphPage /> },
          { path: "change-impact", element: <ChangeImpactPage /> },
          { path: "compatibility", element: <CompatibilityPage /> },
          { path: "contracts", element: <ContractsPage /> },
          { path: "workload", element: <WorkloadPage /> },
          { path: "experiments", element: <ExperimentsPage /> },
          { path: "rehearsals", element: <RehearsalPage /> },
          { path: "risk", element: <RiskPage /> },
          { path: "verification", element: <VerificationPage /> },
          { path: "passports", element: <PassportPage /> },
          { path: "assistant", element: <AssistantPage /> },
          { path: "github", element: <GithubPage /> },
          {
            path: "settings",
            element: <SettingsLayout />,
            children: [
              { index: true, element: <Navigate to="members" replace /> },
              { path: "account", element: <AccountPage /> },
              { path: "members", element: <MembersPage /> },
              { path: "audit", element: <AuditLogPage /> },
            ],
          },
        ],
      },
    ],
  },
  { path: "*", element: <NotFoundPage /> },
];
