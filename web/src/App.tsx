import { Navigate, Route, Routes, useParams } from "react-router-dom";
import { Shell } from "./shell";
import { SignIn } from "./pages/SignIn";
import { Chat } from "./pages/Chat";
import { Approvals } from "./pages/Approvals";
import { Inbox } from "./pages/Inbox";
import { Reports } from "./pages/Reports";
import { Admin } from "./pages/Admin";
import { Embed } from "./pages/Embed";
import { DatingDrafts } from "./pages/DatingDrafts";

export function App() {
  return (
    <Routes>
      <Route path="/sign-in" element={<SignIn />} />
      <Route path="/embed/chat" element={<Embed />} />
      <Route element={<Shell />}>
        <Route index element={<Navigate to="/chat" replace />} />
        <Route path="/chat" element={<Chat />} />
        <Route path="/approvals" element={<Approvals />} />
        <Route path="/approvals/:approvalId" element={<Approvals />} />
        <Route path="/inbox" element={<Inbox />} />
        <Route path="/reports" element={<Reports />} />
        <Route path="/drafts" element={<DatingDrafts />} />
        <Route path="/admin/:page" element={<AdminRoute />} />
      </Route>
    </Routes>
  );
}

function AdminRoute() {
  const params = useParams();
  return <Admin page={params.page || "users"} />;
}
