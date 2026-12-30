import { Navigate, Route, Routes } from "react-router-dom";

import AuthLayout from "@/components/AuthLayout";
import AcceptInvitePage from "@/pages/AcceptInvitePage";
import UsersPage from "@/pages/UsersPage";
import ProtectedRoute from "@/components/ProtectedRoute";
import AccountingPage from "@/pages/AccountingPage";
import ActivityPage from "@/pages/ActivityPage";
import BuildingDetailPage from "@/pages/BuildingDetailPage";
import BuildingsPage from "@/pages/BuildingsPage";
import AddBuildingPage from "@/pages/AddBuildingPage";
import DashboardPage from "@/pages/DashboardPage";
import EditBuildingPage from "@/pages/EditBuildingPage";
import ExpensesPage from "@/pages/ExpensesPage";
import ManualIncomePage from "@/pages/ManualIncomePage";
import LoginPage from "@/pages/LoginPage";
import NotFoundPage from "@/pages/NotFoundPage";
import NotificationsPage from "@/pages/NotificationsPage";
import PasswordResetPage from "@/pages/PasswordResetPage";
import PasswordResetConfirmPage from "@/pages/PasswordResetConfirmPage";
import ProblemReportsPage from "@/pages/ProblemReportsPage";
import PaymentsPage from "@/pages/PaymentsPage";
import ReconciliationPage from "@/pages/ReconciliationPage";
import ReportsPage from "@/pages/ReportsPage";
import SettingsPage from "@/pages/SettingsPage";
import AddChargePage from "@/pages/AddChargePage";
import AddCreditPage from "@/pages/AddCreditPage";
import RefundCreditPage from "@/pages/RefundCreditPage";
import SettleDepositPage from "@/pages/SettleDepositPage";
import TenantDetailPage from "@/pages/TenantDetailPage";
import TenantsPage from "@/pages/TenantsPage";
import UnitsPage from "@/pages/UnitsPage";
import WaterReadingsPage from "@/pages/WaterReadingsPage";

export default function App() {
  return (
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
  );
}
