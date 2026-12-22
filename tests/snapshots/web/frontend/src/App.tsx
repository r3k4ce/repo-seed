import { useEffect, useState } from "react";
import type { components } from "./api/schema";
import { env } from "./env";

type Health = components["schemas"]["HealthResponse"];

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);

  useEffect(() => {
    fetch(`${env.apiBaseUrl}/api/health`)
      .then((response) => response.json() as Promise<Health>)
      .then(setHealth)
      .catch(() => setHealth({ status: "offline", project: "demo-app" }));
  }, []);

  return (
    <main>
      <h1>demo-app</h1>
      <p role="status" aria-live="polite" aria-atomic="true">
        Backend: {health ? health.project + " " + health.status : "checking..."}
      </p>
    </main>
  );
}
