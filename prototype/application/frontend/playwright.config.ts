import { defineConfig, devices } from "@playwright/test";

const baseURL = process.env.CODEATLAS_WEB_TEST_URL ?? "http://127.0.0.1:8080";
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(baseURL)) throw new Error("Use a disposable local Compose stack");

export default defineConfig({
  testDir: "./e2e", timeout: 150_000, workers: 1,
  use: { ...devices["Desktop Chrome"], baseURL, trace: "off" },
});
