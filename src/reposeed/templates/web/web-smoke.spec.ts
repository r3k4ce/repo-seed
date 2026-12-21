import { expect, test } from "@playwright/test";

test("renders backend health status", async ({ page }) => {
  await page.route("/api/health", async (route) => {
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ status: "ok", project: "demo" }),
    });
  });

  await page.goto("/");

  await expect(page.getByRole("heading", { name: "__PROJECT_NAME__" })).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("Backend: demo ok");
});
