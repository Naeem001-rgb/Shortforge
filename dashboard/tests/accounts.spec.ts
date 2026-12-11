import { test, expect } from "./fixtures";
import type { Page } from "@playwright/test";
import { mkdir } from "node:fs/promises";

const base = "/api/security/account";
const user = {
  id: "d610b61c-b9f1-488b-b369-3b6dc8452022",
  email: "editor@example.test",
};
async function accountProvider(page: Page) {
  let signedIn = false;
  let recovery = false;
  const status = () => ({
    configured: true,
    local_only: false,
    local_authenticated: false,
    user: signedIn ? user : null,
    recovery,
  });
  const requests: string[] = [];
  const choices: Record<string, boolean> = {};
  await page.route("**/api/security/account**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (route.request().method() === "POST") {
      requests.push(path);
      if (
        [base + "/signup", base + "/login", base + "/google"].includes(path)
      ) {
        choices[path] = route.request().postDataJSON().remember;
      }
    }
    if (path === base + "/login") {
      if (route.request().postDataJSON().password !== "correct-password") {
        return route.fulfill({
          status: 400,
          json: { detail: "The email or password is incorrect." },
        });
      }
      signedIn = true;
    }
    if (path === base + "/logout") signedIn = false;
    if (path === base + "/password") {
      recovery = false;
      signedIn = true;
    }
    if (path === base + "/google")
      return route.fulfill({
        json: {
          url: "https://shortforge-test.supabase.co/auth/v1/authorize?provider=google",
        },
      });
    await route.fulfill({ json: status() });
  });
  return {
    requests,
    choices,
    recover: () => {
      recovery = true;
    },
  };
}

test("email signup, confirmation, sign-in and sign-out", async ({ page }) => {
  const provider = await accountProvider(page);
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "Sign in to ShortForge" }),
  ).toBeVisible();
  const remember = page.getByRole("checkbox", {
    name: "Keep me signed in on this computer",
  });
  await expect(remember).not.toBeChecked();
  await page.getByRole("button", { name: "Create an account" }).click();
  await remember.check();
  await page.getByRole("textbox", { name: "Email address" }).fill(user.email);
  await page.locator("input[name=password]").fill("correct-password");
  await page.getByRole("button", { name: "Show password" }).click();
  await expect(page.locator("input[name=password]")).toHaveAttribute(
    "type",
    "text",
  );
  await page.getByRole("button", { name: "Sign up with email" }).click();
  await expect(page.getByRole("status")).toContainText("confirm your account");
  await page.locator("input[name=password]").fill("incorrect");
  await page.getByRole("button", { name: "Sign in with email" }).click();
  await expect(page.getByRole("alert")).toContainText("incorrect");
  await page.locator("input[name=password]").fill("correct-password");
  await page.getByRole("button", { name: "Sign in with email" }).click();
  await expect(
    page.getByRole("heading", { name: "Your library" }),
  ).toBeVisible();
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "Your library" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Sign in to ShortForge" }),
  ).toBeVisible();
  expect(provider.requests).toContain(base + "/signup");
  expect(provider.choices[base + "/signup"]).toBe(true);
  expect(provider.choices[base + "/login"]).toBe(true);
  await expect(remember).not.toBeChecked();
});

test("password reset and Google use the configured account endpoints", async ({
  page,
  context,
}) => {
  const provider = await accountProvider(page);
  await context.route("https://shortforge-test.supabase.co/**", (r) =>
    r.fulfill({ body: "Provider consent" }),
  );
  await page.goto("/");
  await page
    .getByRole("checkbox", { name: "Keep me signed in on this computer" })
    .check();
  const popupEvent = page.waitForEvent("popup");
  await page.getByRole("button", { name: "Continue with Google" }).click();
  const popup = await popupEvent;
  await expect(popup).toHaveURL(/\/authorize\?provider=google/);
  await popup.close();
  expect(provider.choices[base + "/google"]).toBe(true);
  await page.getByRole("button", { name: "Forgot password?" }).click();
  await page.getByRole("textbox", { name: "Email address" }).fill(user.email);
  await page.getByRole("button", { name: "Send reset link" }).click();
  await expect(page.getByRole("status")).toContainText("reset link");
  provider.recover();
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(
    page.getByRole("heading", { name: "Choose a new password" }),
  ).toBeVisible();
  await page.locator("input[name=password]").fill("new-password-test");
  await page.getByRole("button", { name: "Save new password" }).click();
  await expect(
    page.getByRole("heading", { name: "Your library" }),
  ).toBeVisible();
});

test("account layout fits desktop and mobile", async ({ page }) => {
  await accountProvider(page);
  await page.goto("/");
  for (const [label, width, height] of [
    ["desktop", 1024, 768],
    ["mobile", 390, 844],
  ] as const) {
    await page.setViewportSize({ width, height });
    await expect(
      page.getByRole("button", { name: "Continue with Google" }),
    ).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    if (process.env.SHORTFORGE_ACCOUNT_SCREENSHOTS) {
      await mkdir(process.env.SHORTFORGE_ACCOUNT_SCREENSHOTS, {
        recursive: true,
      });
      await page.screenshot({
        path: process.env.SHORTFORGE_ACCOUNT_SCREENSHOTS + "/" + label + ".png",
      });
    }
  }
});

test.describe("ordinary browser onboarding", () => {
  test.use({ signedInBrowser: false });
  test("a direct visit can register, sign in, reopen the library and sign out", async ({
    page,
  }) => {
    const handle = "c".repeat(43);
    let authenticated = false;
    let created = false;
    const status = (known: boolean) => ({
      configured: true,
      local_only: false,
      local_authenticated: false,
      recovery: false,
      user: known && authenticated ? user : null,
    });
    await page.route("**/api/security/account**", async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      const known = req.headers()["x-shortforge-session"] === handle;
      expect(req.headers().authorization).toBeUndefined();
      if (path === base + "/signup") {
        created = true;
        return route.fulfill({
          json: status(false),
          headers: { "X-ShortForge-Session": handle },
        });
      }
      if (path === base + "/login") {
        if (!known)
          return route.fulfill({
            status: 401,
            json: { detail: "Missing browser session" },
          });
        authenticated = true;
      }
      if (path === base + "/logout") authenticated = false;
      await route.fulfill({ json: status(known) });
    });
    await page.route("**/api/clips", (route) => {
      const authorized =
        route.request().headers()["x-shortforge-session"] === handle &&
        authenticated;
      return route.fulfill(
        authorized
          ? { json: { clips: [] } }
          : { status: 401, json: { detail: "Sign in" } },
      );
    });
    await page.goto("/");
    await page.getByRole("button", { name: "Create an account" }).click();
    await page.getByRole("textbox", { name: "Email address" }).fill(user.email);
    await page.locator("input[name=password]").fill("correct-password");
    await page.getByRole("button", { name: "Sign up with email" }).click();
    await expect(page.getByRole("status")).toContainText(
      "confirm your account",
    );
    expect(created).toBe(true);
    await expect(page.getByText(/launcher|connect this device/i)).toHaveCount(
      0,
    );
    await page.locator("input[name=password]").fill("correct-password");
    await page.getByRole("button", { name: "Sign in with email" }).click();
    await expect(
      page.getByRole("heading", { name: "Your library", exact: true }),
    ).toBeVisible();
    await page.reload();
    await expect(
      page.getByRole("heading", { name: "Your library", exact: true }),
    ).toBeVisible();
    await expect(page.getByRole("alert")).toHaveCount(0);
    await page
      .getByRole("navigation", { name: "Main navigation" })
      .getByRole("button", { name: "Studio" })
      .click();
    await expect(
      page.getByRole("button", { name: "Open Concat", exact: true }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Sign out", exact: true }).click();
    await expect(
      page.getByRole("heading", { name: "Sign in to ShortForge" }),
    ).toBeVisible();
    expect(
      await page.evaluate(() =>
        localStorage.getItem("shortforge-browser-session"),
      ),
    ).toBeNull();
  });
});
