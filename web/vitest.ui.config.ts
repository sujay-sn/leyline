import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    include: [
      "test/time.test.ts",
      "test/ticks.test.ts",
      "test/resinBudgeter.test.ts",
      "test/components.test.tsx",
      "test/derive.test.ts",
      "test/reasons.test.ts",
      "test/guides.test.ts",
      "test/wrangler-config.test.ts",
      "test/api.test.ts",
    ],
  },
});
