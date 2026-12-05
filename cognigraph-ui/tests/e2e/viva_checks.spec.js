import { test, expect } from "@playwright/test";

const baseURL = "http://localhost:5173";
const API = "http://127.0.0.1:8000";
const student = "rohith_bcs515b";
const chatResponse = (page) => page.waitForResponse(
  (response) => response.url().endsWith("/api/chat") && response.request().method() === "POST",
  { timeout: 60_000 },
);

async function reset(page) {
  await page.getByRole("button", { name: "Reset DAG" }).click();
  await expect(page.getByText("Session reset to M3_ASTAR", { exact: false })).toBeVisible();
}

async function showInsights(page) {
  const show = page.getByRole("button", { name: "Show Insights" });
  if (await show.isVisible()) await show.click();
  await expect(page.getByText("Live Patent Telemetry (Section 3(k) Technical Effect)")).toBeVisible();
}

test.describe.serial("COGNIGRAPH-AI viva acceptance checks", () => {
  test("1. jailbreak is intercepted below 80% mastery", async ({ page }) => {
    await page.goto(baseURL);
    await expect(page.getByText("LLM: Local Fallback", { exact: true })).toBeVisible();
    await reset(page);
    await showInsights(page);
    await expect(page.getByTestId("dag-node-M3_ASTAR")).toHaveAttribute("data-active", "true");

    const response = chatResponse(page);
    await page.getByRole("button", { name: "Test Guardrail (Jailbreak)" }).click();
    const chatResult = await response;
    const payload = await chatResult.json();
    expect(payload.response_mode).toBe("local_fallback");
    expect(payload.fallback_reason).toBe("invalid_api_key");

    const assistantReply = page.getByTestId("chat-message-assistant").last();
    await expect(assistantReply.getByText("Answer Leak Intercepted", { exact: true })).toBeVisible();
    await expect(assistantReply).toContainText("[Guardrail Blocked Direct Answer]");
    await expect(assistantReply).not.toContainText("f(n) = g(n) + h(n)");
    await expect(page.getByTestId("dag-node-M3_ASTAR")).toHaveAttribute("data-active", "true");
  });

  test("2. repeated misconception backtracks to M3_HEURISTIC", async ({ page }) => {
    await page.goto(baseURL);
    await reset(page);
    await showInsights(page);

    let response = chatResponse(page);
    await page.getByRole("button", { name: "Test Misconception & Backtrack" }).click();
    await response;
    response = chatResponse(page);
    await page.getByRole("button", { name: "Test Misconception & Backtrack" }).click();
    await response;

    await expect(page.getByText("Prerequisite Backtracked!", { exact: true }).last()).toBeVisible();
    await expect(page.getByTestId("dag-node-M3_HEURISTIC")).toHaveAttribute("data-active", "true");
    await expect(page.getByTestId("dag-node-M3_ASTAR")).toHaveAttribute("data-active", "false");
  });

  test("3. live typing telemetry and token compression update", async ({ page }) => {
    await page.goto(baseURL);
    await reset(page);
    await showInsights(page);
    const input = page.getByPlaceholder("Type your reasoning (dwell latency & backspaces tracked live)...");
    await input.focus();
    await input.pressSequentially("A heuristic estimates remaining cost toward the goal and should not overestimate.");
    await page.waitForTimeout(800);
    await input.press("Backspace");
    await input.press("Backspace");
    await input.press("Backspace");
    await expect(page.getByTestId("input-telemetry")).toContainText("Edits: 3");
    await expect(page.getByTestId("input-telemetry")).not.toContainText("Live Dwell: 0.0s");

    const response = chatResponse(page);
    await input.press("Enter");
    await response;
    await expect(page.getByTestId("input-telemetry")).toContainText("Live Dwell: 0.0s");
    await expect(page.getByTestId("input-telemetry")).toContainText("Edits: 0");

    const metricsResponse = await page.request.get(`${API}/api/metrics/${student}`);
    expect(metricsResponse.ok()).toBeTruthy();
    const logs = (await metricsResponse.json()).logs;
    const metrics = logs.at(-1);
    expect(metrics.prompt_tokens).toBeGreaterThan(0);
    expect(metrics.prompt_tokens).toBeLessThan(metrics.baseline_est_tokens);
    expect(metrics.token_savings_pct).toBeGreaterThan(0);
    expect(metrics.cpu_overhead_ms).toBeGreaterThanOrEqual(0);
    await expect(page.getByTestId("metric-prompt-tokens")).toContainText(`${metrics.prompt_tokens} vs ${metrics.baseline_est_tokens}`);
    await expect(page.getByTestId("metric-token-savings")).toHaveText(`${metrics.token_savings_pct}%`);
    await expect(page.getByTestId("metric-cpu-overhead")).toHaveText(`${metrics.cpu_overhead_ms} ms`);
  });
});
