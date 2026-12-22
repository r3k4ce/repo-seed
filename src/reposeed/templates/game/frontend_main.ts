import Phaser from "phaser";
import type { components } from "./api/schema";
import { env } from "./env";
import { GameScene } from "./game/GameScene";
import "./style.css";

type GameState = components["schemas"]["GameStateResponse"];

const root = document.querySelector<HTMLDivElement>("#root");

if (!root) {
  throw new Error("Missing #root element");
}

root.innerHTML = `
  <main>
    <header>
      <h1>__PROJECT_NAME__</h1>
      <p id="backend-status" role="status" aria-live="polite" aria-atomic="true">Backend: checking...</p>
    </header>
    <div id="game" class="game-shell"></div>
  </main>
`;

const status = document.querySelector<HTMLParagraphElement>("#backend-status");

fetch(`${env.apiBaseUrl}/api/game/state`)
  .then((response) => response.json() as Promise<GameState>)
  .then((state) => {
    if (status) {
      status.textContent = `Backend: ${state.status}`;
    }
  })
  .catch(() => {
    if (status) {
      status.textContent = "Backend: offline";
    }
  });

new Phaser.Game({
  type: Phaser.AUTO,
  parent: "game",
  width: 800,
  height: 450,
  backgroundColor: "#101827",
  scene: [GameScene],
});
