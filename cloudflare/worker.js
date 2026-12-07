// Exact alarm: every day at 17:00 Tbilisi time it triggers GitHub Actions "Daily school digest".
// Does no parsing itself, so the Cloudflare free plan is enough.
export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(dispatch(env));
  },
  async fetch() {
    return new Response("school-bot trigger ok");
  },
};

async function dispatch(env) {
  const r = await fetch(
    "https://api.github.com/repos/FedotovDmitriy/school-bot/actions/workflows/daily.yml/dispatches",
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "school-bot-trigger",
      },
      body: JSON.stringify({ ref: "main" }),
    }
  );
  if (r.status !== 204) throw new Error(`GitHub dispatch failed: ${r.status} ${await r.text()}`);
}
