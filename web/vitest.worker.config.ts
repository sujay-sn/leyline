import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  cloudflareTest,
  readD1Migrations,
} from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig(async () => {
  const migrationsPath = path.join(__dirname, "migrations");
  const migrations = await readD1Migrations(migrationsPath);

  return {
    plugins: [
      cloudflareTest({
        wrangler: { configPath: "./wrangler.jsonc" },
        miniflare: {
          bindings: {
            TEST_MIGRATIONS: migrations,
            WEB_INGEST_TOKEN: "test-local-ingest-token",
            GUIDES_SYNC_TOKEN: "test-guides-sync-token",
            // As in local .dev.vars: localhost skips Access. test/access.test.ts
            // turns it off to test the check itself.
            ACCESS_DISABLED: "1",
          },
        },
      }),
    ],
    test: {
      include: [
        "test/worker.test.ts",
        "test/access.test.ts",
        "test/calculator.test.ts",
        "test/sources.test.ts",
        "test/account.test.ts",
        "test/plan.test.ts",
      ],
      setupFiles: ["./test/apply-migrations.ts"],
    },
  };
});
