import { expect, test } from "@playwright/test";

const token = process.env.EEO_UI_TOKEN;
const repository = process.env.EEO_UI_PROJECT;
const manifest = process.env.EEO_UI_MANIFEST;

test("a maintainer creates, views, and deletes a manual preview", async ({ page }) => {
  test.skip(!token || !repository || !manifest, "Requires disposable EEO services and a project");
  if (!token || !repository || !manifest) return;
  const sha = crypto.randomUUID().replaceAll("-", "").padEnd(40, "0");
  await page.goto("/");
  await page.getByLabel("Access token").fill(token);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByRole("button", { name: repository, exact: true }).first().click();
  await page.getByRole("button", { name: "New preview" }).click();
  await page.getByLabel("Commit SHA").fill(sha);
  await page.getByLabel("Deployment manifest (JSON)").fill(manifest);
  await page.getByRole("button", { name: "Deploy preview" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Preview request saved." })).toBeVisible();
  const row = page.getByRole("row").filter({ hasText: sha.slice(0, 12) });
  await expect.poll(async () => {
    await page.getByRole("button", { name: "Refresh" }).click();
    return row.textContent();
  }, { timeout: 220_000, intervals: [1000, 2500] }).toContain("ready");
  await row.getByRole("button", { name: "Manual" }).click();
  await expect(page.getByRole("link", { name: "web", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Delete preview" }).click();
  await page.getByRole("button", { name: "Confirm deletion" }).click();
  await expect.poll(async () => {
    await page.getByRole("button", { name: "Refresh" }).click();
    return row.textContent();
  }, { timeout: 125_000, intervals: [1000, 3500] }).toContain("closed");
  await expect(page.getByRole("link", { name: "web", exact: true })).toHaveCount(0);
});
