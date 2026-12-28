import { expect, test } from "@playwright/test";
import { acmePlanner } from "./workspace-process/acmePlanner";

const WEB = process.env.TWINFLOW_WEB ?? "http://127.0.0.1:5173";

// A fresh Chromium context per repetition, with the same local fixture and no
// artificial delay. These timings include Playwright waits, not operator time.
for (const viewport of [
  { width: 1440, height: 1000 },
  { width: 390, height: 844 },
]) {
  test("Acme planner timing " + viewport.width, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("response", (response) => {
      if (response.status() >= 400) errors.push(response.url());
    });
    const { project, bodies } = await acmePlanner(page);
    await page.setViewportSize(viewport);
    await page.addInitScript(() => {
      let clicks = 0;
      document.addEventListener(
        "click",
        () => {
          document.documentElement.dataset.journeyClicks = String(++clicks);
        },
        true,
      );
    });
    const clicks = () =>
      page.evaluate(() =>
        Number(document.documentElement.dataset.journeyClicks ?? 0),
      );
    const start = performance.now();
    await page.goto(
      WEB + "/?page=overview&project=" + project.id + "&queue=risks",
    );
    const order = page.getByRole("link", { name: "Inspect BO-1044" });
    await expect(order).toBeVisible();
    const queueMs = Math.round(performance.now() - start);
    const scripts = await page.evaluate(() =>
      performance
        .getEntriesByType("resource")
        .filter((x) => x.name.includes(".js"))
        .reduce(
          (sum, x) => sum + (x as PerformanceResourceTiming).encodedBodySize,
          0,
        ),
    );
    const opened = performance.now();
    await order.click();
    const detail = page.getByRole("region", { name: "Order evidence" });
    await expect(detail).toContainText("Post the payment · CFO");
    await expect(detail).toContainText("86% late risk");
    const evidenceMs = Math.round(performance.now() - opened);
    const evidenceClicks = await clicks();
    const compare = performance.now();
    await detail.getByRole("link", { name: /Compare The bookkeeper/ }).click();
    await expect(page.getByRole("row", { name: /BO-1044/ })).toContainText(
      "On time",
    );
    const comparisonMs = Math.round(performance.now() - compare);
    const totalMs = Math.round(performance.now() - start);
    const comparisonClicks = await clicks();
    expect(bodies[0]).toEqual({
      ids: ["r-0112", "r-0113"],
      baseline: "r-0112",
    });
    expect(errors).toEqual([]);
    expect([evidenceClicks, comparisonClicks]).toEqual([1, 2]);
    await test.info().attach("acme-journey", {
      contentType: "application/json",
      body: JSON.stringify({
        viewport,
        queueMs,
        evidenceMs,
        comparisonMs,
        totalMs,
        evidenceClicks,
        comparisonClicks,
        scriptBytes: scripts,
      }),
    });
  });
}
