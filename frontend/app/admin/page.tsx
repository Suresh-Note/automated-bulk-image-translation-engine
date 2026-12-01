import { AuthWorkspace } from "@/components/auth-workspace";

export const dynamic = "force-dynamic";

export default function AdminPage() {
  return <AuthWorkspace adminOnly />;
}
