export type WorkspaceSession = {
  state: "local" | "setup" | "signed-out" | "member" | "recovery" | "mfa" | "restricted";
  role?: "admin" | "member";
  message?: string;
  google?: boolean;
  selfRegistration?: boolean;
  captchaSiteKey?: string;
  email?: string;
  factorId?: string;
};
