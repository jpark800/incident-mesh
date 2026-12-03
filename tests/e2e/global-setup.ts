import { execSync } from "node:child_process";

/** The tests run against the dashboard as FastAPI serves it once built. */
export default function globalSetup(): void {
  execSync("npm run build -w dashboard", { stdio: "inherit" });
}
