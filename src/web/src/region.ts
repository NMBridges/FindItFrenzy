// Finds the region whose cell answers fastest, so matchmaking can place this player's lobbies near them.
type Cell = { cell_id: string; region: string; gateway_url: string };

const KEY = "fif.region";
const FRESH_MS = 10 * 60 * 1000;
const PING_TIMEOUT_MS = 2000;
const ROUNDS = 2;

let pending: Promise<string> | null = null;

async function rtt(cell: Cell): Promise<number> {
  let best = Infinity;
  for (let round = 0; round < ROUNDS; round += 1) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), PING_TIMEOUT_MS);
    const started = performance.now();
    try {
      const response = await fetch(`${cell.gateway_url}/cell/ping`, { cache: "no-store", signal: controller.signal });
      if (response.ok) best = Math.min(best, performance.now() - started);
    } catch {
      // An unreachable cell stays at Infinity.
    } finally {
      window.clearTimeout(timer);
    }
  }
  return best;
}

async function measure(): Promise<string> {
  const response = await fetch("/api/cells", { cache: "no-store" });
  if (!response.ok) return "";
  const { cells } = (await response.json()) as { cells: Cell[] };
  if (cells.length <= 1) return cells[0]?.region ?? "";
  const timings = await Promise.all(cells.map(rtt));
  let nearest = "";
  let fastest = Infinity;
  cells.forEach((cell, index) => {
    if (timings[index] < fastest) {
      fastest = timings[index];
      nearest = cell.region;
    }
  });
  return nearest;
}

// Empty when nothing answered, which lets matchmaking place the player anywhere.
export function nearestRegion(): Promise<string> {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) || "null") as { region: string; at: number } | null;
    if (saved && Date.now() - saved.at < FRESH_MS) return Promise.resolve(saved.region);
  } catch {
    // A bad saved value is measured again.
  }
  if (!pending) {
    pending = measure()
      .catch(() => "")
      .then((region) => {
        if (region) localStorage.setItem(KEY, JSON.stringify({ region, at: Date.now() }));
        return region;
      })
      .finally(() => {
        pending = null;
      });
  }
  return pending;
}
