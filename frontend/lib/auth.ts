export type WorkspaceSession = {
  state: "local" | "setup" | "signed-out" | "member" | "recovery" | "mfa" | "restricted";
  role?: "admin" | "member";
  message?: string;
  google?: boolean;
  selfRegistration?: boolean;
  email?: string;
  factorId?: string;
};
