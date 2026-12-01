# Hosting recommendation (C7)

Written 2026-11-30. **This is a recommendation only. Nothing has been set up.** Hosting needs the owner's approval (ISSUES D2).

## What Relay needs from a host

1. **A public HTTPS address on port 443 that stays up.** The Claude chat app connects from Anthropic's cloud, not from the user's computer (Claude support article 11175166).
2. **No long cold starts.** A host that sleeps and takes about a minute to wake would likely make the first tool call fail or time out.
3. **PostgreSQL.**
4. **Durable file storage.** Today Relay saves file versions to local disk (`storage.py`). On hosts whose disk is wiped on restart or sleep, an S3-compatible backend such as Cloudflare R2 must be added first. That's about a day of work. The interface was designed for it.

## Options checked

Free-tier terms change often, and the sources disagreed in places. Each figure below needs re-checking on the provider's own pricing page before signing up.

| Option | Cost | Stays awake? | Files | Notes |
|---|---|---|---|---|
| **A. The owner's desktop + a stable free tunnel** (Cloudflare named tunnel or Tailscale Funnel) | Free (a Cloudflare named tunnel needs a domain, about $10 a year; Funnel gives a free `*.ts.net` name) | Only while the PC is on | Local disk, works today | No code changes. Data stays on the owner's machine. The tunnel quirks below need checking. |
| **B. Render free web service + Neon free Postgres + R2** | Free | **No**: sleeps after 15 minutes idle, about 1 minute to wake; local files lost on spin-down | Needs R2 backend | Cold starts make it a poor fit for an AI connector. |
| **C. Fly.io small VM + Neon (or a Fly volume) + R2** | Not reliably free for new accounts. Reported at about $2 a month for a 256 MB VM. | Yes | Volume or R2 | Sources conflict on whether any free allowance is left. Treat it as a small paid option. |
| **D. Oracle Cloud "Always Free" VM** | Free (card required) | Yes | Local disk, works today | More to manage yourself (OS updates, firewall, TLS). From general knowledge, not re-checked today. |
| **Koyeb** | Free instance now reportedly needs a card, and some say there's no free plan for new users | Scales to zero after an hour | Needs R2 | Conflicting reports. |

Supporting services:
- **Neon** (Postgres): the free plan is 1 GB storage per project, scales to zero after 5 minutes idle (a sub-second wake, which is fine), and needs no card. Source: Neon FAQ, updated November 2026.
- **Cloudflare R2** (files): 10 GB a month free on Standard storage, with no egress fees. The operation limits come from a third-party summary.

## My take

- **For the pilot with the founding pair: option A.** Run Relay on the owner's desktop and expose it through a stable free tunnel.
  - It costs nothing, needs no code changes, and keeps project files on a machine the owner controls.
  - The catch is that Nacho's Claude can only reach Relay while the desktop is on. For two people working in the same weeks, that's acceptable, and it's the fastest way to the end-to-end test.
  - Before exposing it: set `RELAY_BASE_URL` to the https address and `RELAY_COOKIE_SECURE=true`. Keep PostgreSQL bound to 127.0.0.1 (it already is). Keep Windows updated.
- **Beyond the founding pair: option C or D** (always on), with Neon for the database and R2 for files after adding the S3 backend. C costs a few dollars a month and needs approval. D is free but more hands-on.
- **Avoid option B** for the connector, because of the cold starts.

## Decisions for the owner

1. Approve option A for the pilot? If yes, which tunnel: Cloudflare (needs a domain) or Tailscale Funnel (needs a free Tailscale account)?
2. Later: C (small monthly cost) or D (free, more upkeep) when Relay grows past the pair.

## Sources

- [Claude custom connectors (remote MCP)](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp), re-checked 2026-11-30
- [Neon free plan limits](https://neon.com/faqs/free-plan-limits-and-quotas) and [Neon pricing](https://neon.com/pricing)
- [Cloudflare R2 pricing](https://developers.cloudflare.com/r2/pricing/)
- Free-hosting surveys (third-party, partly conflicting): [snapdeploy](https://snapdeploy.dev/state-of-free-hosting), [Gregale](https://gregale.dev/articles/free-backend-hosting-tiers-compared), [ExpressTech on Fly.io](https://expresstech.io/7-fly-io-alternatives-in-2026-real-pricing-after-the-free-tier-died/), [runxbuild](https://www.runxbuild.com/blog/free-python-hosting/)
