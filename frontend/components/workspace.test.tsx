import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { AdminDashboard } from "@/components/admin-dashboard";
import { AuthWorkspace } from "@/components/auth-workspace";
import { ImageTranslator } from "@/components/image-translator";

const api = "/api/translate";
const batch = {
  id: "a".repeat(32), source_language: "de", target_language: "en", status: "needs_review", total: 1, poll: false,
  counts: { pending: 0, running: 0, failed: 0, needs_review: 1, succeeded: 0, reused: 0, already_target: 0 },
  images: [{ position: 1, filename: "ad.png", status: "needs_review", output_path: "available" }],
};
const response = (data: unknown, status = 200) => Response.json(data, { status });
const file = (name: string) => new File(["image fixture"], name, { type: "image/png" });

function backend(handler: (url: string, init?: RequestInit) => Response | undefined = () => undefined) {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const custom = handler(url, init);
    if (custom) return custom;
    if (url === api) return response({ maxFiles: 100 });
    if (url === api + "/latest") return response({ batch: null });
    return response({ detail: "Unexpected request" }, 500);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

async function openWorkspace() {
  const user = userEvent.setup();
  render(<ImageTranslator />);
  await waitFor(() => expect(screen.getByRole<HTMLButtonElement>("button", { name: "Choose images" }).disabled).toBe(false));
  return user;
}

beforeEach(() => {
  Object.defineProperty(HTMLElement.prototype, "hasPointerCapture", { configurable: true, value: () => false });
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: () => {} });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  sessionStorage.clear();
  localStorage.clear();
  document.documentElement.classList.remove("dark");
});

test("renders the login screen and displays rejected credentials", async () => {
  backend((url) => url === "/api/auth" ? response({ state: "signed-out" })
    : url === "/api/auth/sign-in" ? response({ detail: "Sign-in failed." }, 401) : undefined);
  const user = userEvent.setup();
  render(<AuthWorkspace />);
  await screen.findByRole("heading", { name: "Welcome back" });
  await user.type(screen.getByLabelText("Email address"), "member@example.test");
  await user.type(screen.getByLabelText("Password"), "Wrong-password");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  expect((await screen.findByRole("alert")).textContent).toContain("Sign-in failed");
});

test("renders admin controls and triggers the logout action", async () => {
  backend(() => response({ members: [], queue: [], batches: [], capacity: 50, counts: {} }));
  const onSignOut = vi.fn();
  const user = userEvent.setup();
  render(<AdminDashboard onSignOut={onSignOut} />);
  expect(screen.getByRole("heading", { name: "Admin Dashboard" })).toBeDefined();
  await user.click(screen.getByRole("button", { name: "Sign out" }));
  expect(onSignOut).toHaveBeenCalledOnce();
});

test("opens the file and folder choosers and keeps a selected folder path", async () => {
  backend();
  const user = await openWorkspace();
  const input = screen.getByLabelText("Image files");
  const folder = screen.getByLabelText("Image folder");
  const clickInput = vi.spyOn(input, "click");
  const clickFolder = vi.spyOn(folder, "click");
  await user.click(screen.getByRole("button", { name: "Choose images" }));
  await user.click(screen.getByRole("button", { name: "Choose folder" }));
  expect(clickInput).toHaveBeenCalledOnce();
  expect(clickFolder).toHaveBeenCalledOnce();
  const nested = file("nested.png");
  Object.defineProperty(nested, "webkitRelativePath", { value: "ads/de/nested.png" });
  fireEvent.change(folder, { target: { files: [nested] } });
  expect((await screen.findByLabelText("Selected images")).textContent).toContain("ads/de/nested.png");
});

test("accepts pasted images and images dropped into the workspace", async () => {
  backend();
  const user = await openWorkspace();
  fireEvent.paste(window, { clipboardData: { files: [file("pasted.png")] } });
  const list = await screen.findByLabelText("Selected images");
  expect(within(list).getByText("pasted.png")).toBeDefined();
  const area = screen.getByText("Drop images or folders here").parentElement!;
  fireEvent.drop(area, { dataTransfer: { items: [], files: [file("dropped.png")] } });
  expect(await within(list).findByText("dropped.png")).toBeDefined();
  vi.spyOn(navigator.clipboard, "read").mockResolvedValue([{
    types: ["image/png"], getType: async () => new Blob(["image fixture"], { type: "image/png" }),
    presentationStyle: "unspecified",
  }]);
  await user.click(screen.getByRole("button", { name: "Paste images" }));
  expect(await within(list).findByText(/^pasted-image-.*\.png$/)).toBeDefined();
});

test("submits the selected language, polls progress, and shows the image and download actions", async () => {
  let posted: FormData | undefined;
  const { images, ...progress } = batch;
  const fetch = backend((url, init) => {
    if (url === api && init?.method === "POST") {
      posted = init.body as FormData;
      return response({ ...batch, status: "queued", poll: true, counts: { ...batch.counts, pending: 1, needs_review: 0 }, images: [] }, 202);
    }
    if (url === `${api}/${batch.id}/progress`) return response(progress);
    if (url === `${api}/${batch.id}`) return response({ ...progress, images });
  });
  const user = await openWorkspace();
  await user.click(screen.getByRole("combobox", { name: "Source language" }));
  await user.click(await screen.findByRole("option", { name: "German" }));
  await user.upload(screen.getByLabelText("Image files"), file("ad.png"));
  await user.click(screen.getByRole("button", { name: "Translate Images" }));
  await screen.findByRole("heading", { name: "Results" }, { timeout: 5000 });
  expect(posted?.get("source_language")).toBe("de");
  expect(posted?.get("target_language")).toBe("en");
  expect(fetch.mock.calls.some(([url]) => url.endsWith("/progress"))).toBe(true);
  expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("100");
  expect(screen.getByRole("button", { name: "Review ad.png" })).toBeDefined();
  expect(screen.getByRole("button", { name: "Download ad.png as PNG" })).toBeDefined();
  expect(screen.getByRole("button", { name: "Download all PNGs" })).toBeDefined();
  expect(screen.getByRole("link", { name: "CSV report" }).getAttribute("href")).toBe(`${api}/${batch.id}/report`);
});

test.each(["approve", "reject"])("reviews a completed image while its batch is still running: %s", async (decision) => {
  const running = { ...batch, poll: true, status: "running", total: 2, counts: { ...batch.counts, running: 1 } };
  const fetch = backend((url, init) => {
    if (url === api + "/latest") return response({ batch: { ...running, images: [], counts: { ...running.counts, needs_review: 0 } } });
    if (url.endsWith("/progress") || url === api + "/" + batch.id) return response(running);
    if (url.endsWith("/review/1") && init?.method === "POST") {
      return response({ ...running, images: [{ ...batch.images[0], status: decision === "approve" ? "succeeded" : "failed",
        output_path: decision === "approve" ? "available" : null, error: "Rejected during review" }] });
    }
  });
  render(<ImageTranslator />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Review ad.png" }, { timeout: 5000 }));
  await user.click(screen.getByRole("button", { name: decision === "approve" ? "Approve" : "Reject" }));
  expect(fetch.mock.calls.some(([url, init]) => url.endsWith("/review/1") && init?.body === JSON.stringify({ decision }))).toBe(true);
  expect(await screen.findByText(decision === "approve" ? "0 ready for review · 1 approved" : "Rejected during review")).toBeDefined();
  expect(screen.queryByRole("button", { name: "Download all PNGs" })).toBeNull();
});

test("stops polling and allows another upload if the active batch disappears", async () => {
  backend((url, init) => {
    if (url === api && init?.method === "POST") {
      return response({ ...batch, status: "queued", poll: true, images: [] }, 202);
    }
    if (url === `${api}/${batch.id}/progress`) return response({ detail: "Batch not found." }, 404);
  });
  const user = await openWorkspace();
  await user.upload(screen.getByLabelText("Image files"), file("ad.png"));
  await user.click(screen.getByRole("button", { name: "Translate Images" }));
  await screen.findByText("This batch is no longer available. Upload the images again to start a new batch.", {}, { timeout: 5000 });
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Choose images" }).disabled).toBe(false);
  expect(sessionStorage.getItem("image-translate.batch")).toBeNull();
});

test("reconnects to the same batch after a progress outage", async () => {
  let polls = 0;
  let submissions = 0;
  backend((url, init) => {
    if (url === api && init?.method === "POST") {
      submissions++;
      return response({ ...batch, status: "running", poll: true, images: [] }, 202);
    }
    if (url === `${api}/${batch.id}/progress`) {
      return ++polls === 1 ? response({}, 503) : response(batch);
    }
    if (url === `${api}/${batch.id}`) return response(batch);
  });
  const user = await openWorkspace();
  await user.upload(screen.getByLabelText("Image files"), file("ad.png"));
  await user.click(screen.getByRole("button", { name: "Translate Images" }));
  await screen.findByText(/Connection lost/, {}, { timeout: 4000 });
  await screen.findByRole("button", { name: "Review ad.png" }, { timeout: 6000 });
  expect(screen.queryByText(/Connection lost/)).toBeNull();
  expect(submissions).toBe(1);
}, 12000);

test("searches saved batches by filename and clears the search", async () => {
  const fetch = backend(url => url.startsWith(api + "/history") ? response({ batches: [], next: null }) : undefined);
  const user = await openWorkspace();
  await user.click(screen.getByRole("button", { name: "Translation history" }));
  await user.type(screen.getByRole("searchbox", { name: "Search history by filename" }), "page 2{Enter}");
  expect(await screen.findByText("No saved batches contain a matching filename.")).toBeDefined();
  expect(fetch.mock.calls.some(([url]) => url.endsWith("/history?q=page+2"))).toBe(true);
  await user.click(screen.getByRole("button", { name: "Clear" }));
  expect(await screen.findByText(/appear here after you submit/)).toBeDefined();
});

test("opens private history and toggles light and dark mode", async () => {
  backend((url) => url === api + "/history" ? response({ batches: [], next: null }) : undefined);
  const user = await openWorkspace();
  await user.click(screen.getByRole("button", { name: "Switch to dark mode" }));
  expect(document.documentElement.classList.contains("dark")).toBe(true);
  await user.click(await screen.findByRole("button", { name: "Switch to light mode" }));
  expect(document.documentElement.classList.contains("dark")).toBe(false);
  await user.click(screen.getByRole("button", { name: "Translation history" }));
  const dialog = await screen.findByRole("dialog", { name: "Translation history" });
  expect(await within(dialog).findByText(/appear here after you submit/)).toBeDefined();
});

test("opens a past result while polling and returns to the same live batch", async () => {
  const active = { ...batch, status: "queued", poll: true, images: [], queue: { state: "waiting", position: 3 },
    counts: { ...batch.counts, pending: 1, needs_review: 0 } };
  const old = { ...batch, id: "b".repeat(32) };
  backend((url) => {
    if (url === api + "/latest") return response({ batch: active });
    if (url.endsWith("/progress")) return response({ ...active, status: "running", queue: { state: "processing", position: null } });
    if (url === api + "/history") return response({ batches: [{ ...old, first_filename: "previous.png", created_at: 1 }], next: null });
    if (url.endsWith(old.id)) return response(old);
  });
  const user = userEvent.setup();
  render(<ImageTranslator />);
  expect(await screen.findByRole("button", { name: "Queued · position 3" })).toBeDefined();
  await user.click(screen.getByRole("button", { name: "Translation history" }));
  await user.click(await screen.findByRole("button", { name: /previous.png/ }));
  expect(await screen.findByRole("button", { name: "Download ad.png as PNG" })).toBeDefined();
  expect(await screen.findByRole("button", { name: "Processing image" }, { timeout: 4000 })).toBeDefined();
  await user.click(screen.getByRole("button", { name: "Back to active batch" }));
  expect(screen.queryByRole("button", { name: "Download ad.png as PNG" })).toBeNull();
  expect(sessionStorage.getItem("image-translate.batch")).toBe(active.id);
});

test("shows a member's allowance and updates the excess when a file is removed", async () => {
  backend(url => url === api ? response({ maxFiles: 100, remainingImages: 1 }) : undefined);
  const user = await openWorkspace();
  await user.upload(screen.getByLabelText("Image files"), [file("one.png"), file("two.png")]);
  expect(await screen.findByText("Remove 1 image to fit your remaining allowance.")).toBeDefined();
  const submit = screen.getByRole<HTMLButtonElement>("button", { name: "Translate Images" });
  expect(submit.disabled).toBe(true);
  await user.click(screen.getByRole("button", { name: "Remove two.png" }));
  expect(submit.disabled).toBe(false);
});

test("reconnects and restores the saved batch after the service returns", async () => {
  let online = false;
  sessionStorage.setItem("image-translate.batch", batch.id);
  backend(url => !online ? response({}, 503) : url.endsWith(batch.id) ? response(batch) : undefined);
  render(<ImageTranslator />);
  const reconnect = await screen.findByRole("button", { name: "Reconnect" });
  online = true;
  await userEvent.click(reconnect);
  expect(await screen.findByRole("button", { name: "Review ad.png" })).toBeDefined();
  expect(screen.queryByRole("button", { name: "Reconnect" })).toBeNull();
});
