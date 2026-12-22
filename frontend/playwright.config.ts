import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests",
  timeout: 400_000,
  use: {
    baseURL: process.env.EEO_UI_URL ?? "http://127.0.0.1:5173",
    launchOptions: { executablePath: process.env.EEO_UI_BROWSER },
  },
});
