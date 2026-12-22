import { expect, test } from "@playwright/test";

test("starts the Phaser scene and shows backend state", async ({ page }) => {
  await page.route("/api/game/state", async (route) => {
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ status: "ready", project: "demo" }),
    });
  });

  await page.goto("/");

  await expect(page.getByRole("heading", { name: "__PROJECT_NAME__" })).toBeVisible();
  const status = page.locator("#backend-status");
  await expect(status).toHaveAttribute("role", "status");
  await expect(status).toHaveAttribute("aria-live", "polite");
  await expect(status).toHaveAttribute("aria-atomic", "true");
  await expect(status).toHaveText("Backend: ready");
  await expect(page.locator("canvas")).toBeVisible();
});
