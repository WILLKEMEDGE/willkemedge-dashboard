import { lazy, Suspense } from "react";
import { Navigate, Route, Routes } from "react-router-dom";

import AuthLayout from "@/components/AuthLayout";
import PageLoading from "@/components/PageLoading";
import ProtectedRoute from "@/components/ProtectedRoute";
import PwaStatus from "@/components/PwaStatus";
import LoginPage from "@/pages/LoginPage";
import NotFoundPage from "@/pages/NotFoundPage";

// Each page is its own download, so a phone opening one screen does not wait
// for all of them. Login and NotFound stay in the main bundle.
const AcceptInvitePage = lazy(() => import("@/pages/AcceptInvitePage"));
const AccountingPage = lazy(() => import("@/pages/AccountingPage"));
const ActivityPage = lazy(() => import("@/pages/ActivityPage"));
const AddBuildingPage = lazy(() => import("@/pages/AddBuildingPage"));
const AddChargePage = lazy(() => import("@/pages/AddChargePage"));
const AddCreditPage = lazy(() => import("@/pages/AddCreditPage"));
const BuildingDetailPage = lazy(() => import("@/pages/BuildingDetailPage"));
const BuildingsPage = lazy(() => import("@/pages/BuildingsPage"));
const DashboardPage = lazy(() => import("@/pages/DashboardPage"));
const EditBuildingPage = lazy(() => import("@/pages/EditBuildingPage"));
const ExpensesPage = lazy(() => import("@/pages/ExpensesPage"));
const ManualIncomePage = lazy(() => import("@/pages/ManualIncomePage"));
const NotificationsPage = lazy(() => import("@/pages/NotificationsPage"));
const PasswordResetConfirmPage = lazy(() => import("@/pages/PasswordResetConfirmPage"));
const PasswordResetPage = lazy(() => import("@/pages/PasswordResetPage"));
const PaymentsPage = lazy(() => import("@/pages/PaymentsPage"));
const ProblemReportsPage = lazy(() => import("@/pages/ProblemReportsPage"));
const ReconciliationPage = lazy(() => import("@/pages/ReconciliationPage"));
const RefundCreditPage = lazy(() => import("@/pages/RefundCreditPage"));
const ReportsPage = lazy(() => import("@/pages/ReportsPage"));
const SettingsPage = lazy(() => import("@/pages/SettingsPage"));
const SettleDepositPage = lazy(() => import("@/pages/SettleDepositPage"));
const TenantDetailPage = lazy(() => import("@/pages/TenantDetailPage"));
const TenantsPage = lazy(() => import("@/pages/TenantsPage"));
const UnitsPage = lazy(() => import("@/pages/UnitsPage"));
const UsersPage = lazy(() => import("@/pages/UsersPage"));
const WaterReadingsPage = lazy(() => import("@/pages/WaterReadingsPage"));

export default function App() {
  return (
    <>
      <Suspense fallback={<PageLoading />}>
        <Routes>
          <Route path="/" element={<Navigate to="/dashboard" replace />} />
          <Route path="/login" element={<LoginPage />} />
          <Route path="/reset-password" element={<PasswordResetPage />} />
          <Route path="/reset-password/confirm/:token" element={<PasswordResetConfirmPage />} />
          <Route path="/invite/:token" element={<AcceptInvitePage />} />

          <Route
            element={
              <ProtectedRoute>
                <AuthLayout />
              </ProtectedRoute>
            }
          >
            <Route path="/dashboard" element={<DashboardPage />} />
            <Route path="/buildings" element={<BuildingsPage />} />
            <Route path="/buildings/new" element={<AddBuildingPage />} />
            <Route path="/buildings/:id" element={<BuildingDetailPage />} />
            <Route path="/buildings/:id/edit" element={<EditBuildingPage />} />
            <Route path="/units" element={<UnitsPage />} />
            <Route path="/tenants" element={<TenantsPage />} />
            <Route path="/tenants/:id" element={<TenantDetailPage />} />
            <Route path="/tenants/:id/charges/new" element={<AddChargePage />} />
            <Route path="/tenants/:id/credits/new" element={<AddCreditPage />} />
            <Route path="/tenants/:id/credits/refund" element={<RefundCreditPage />} />
            <Route path="/tenants/:id/deposit/settle" element={<SettleDepositPage />} />
            <Route path="/payments" element={<PaymentsPage />} />
            <Route path="/reconciliation" element={<ReconciliationPage />} />
            <Route path="/expenses" element={<ExpensesPage />} />
            <Route path="/income" element={<ManualIncomePage />} />
            <Route path="/water" element={<WaterReadingsPage />} />
            <Route path="/accounting" element={<AccountingPage />} />
            <Route path="/notifications" element={<NotificationsPage />} />
            <Route path="/reports" element={<ReportsPage />} />
            <Route path="/activity" element={<ActivityPage />} />
            <Route path="/users" element={<UsersPage />} />
            <Route path="/problems" element={<ProblemReportsPage />} />
            <Route path="/settings" element={<SettingsPage />} />
          </Route>

          {/* Public catch-all: a logged-out user hitting a bad URL should see
              NotFound, not get bounced to /login by ProtectedRoute. */}
          <Route path="*" element={<NotFoundPage />} />
        </Routes>
      </Suspense>
      <PwaStatus />
    </>
  );
}
