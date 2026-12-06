# Back-Office Automation Platform

A production automation system that runs the daily payment and collections back office for a multi-location
service-contract business (auto and home plans). It was designed and built by Jammy MacAlton, working with a team of AI agents
(Grok Bot agents and Claude) under a written set of safety rules.

Every weekday it refreshes a shared operations workbook from five outside systems, charges and authorizes customer
payments in two web platforms, posts mail-in payments, builds call lists for the dialer, and emails a verified
summary. People still approve anything that moves money for the first time, anything that writes to the CRM in a new
way, and every change to a dialer or contact list.

> **Privacy note:** names and business details have been removed for privacy. No customer information of any kind
> is included: no IDs, names, phone numbers, cards, addresses or sample rows. Logins, config files, data files and
> tenant IDs are removed or replaced with placeholders. See [Names in this repo](#names-in-this-repo).

## How to evaluate this repo

**In one line:** one person, directing AI agents (Grok and Claude), built and runs a production back office that moves
real money every weekday, and the safety rules are part of the code, not a policy document.

| Fact | |
|---|---|
| What runs | A desktop hub with 20+ browser bots, an unattended daily chain, an Excel refresh pipeline, and the agent workflow |
| Languages | Python (most of it), PowerShell, one HTML/JS UI file |
| Size | About 360 files, 159 Python files |
| How it's tested | Three layers: live read-only walkthroughs in hidden browsers, about 4,300 automated test cases in production, and proven runs re-checked item by item (see [How this is tested](#how-this-is-tested)) |
| Tests included here | 5 test files, 75 tests, all on fake data, all passing (see [Tests](#tests)) |
| Can it run as is? | No. It needs the private logins, configs and outside systems. It is here to be read |
| How long | Bots running since at least June 2026, months before this snapshot, built up release by release (see [Timeline](#timeline)) |
| History | A scrubbed snapshot of private repos, not the working history |

**Start here** (best files to read, in order):

1. [`pc2-cron-chain/procsafe.py`](pc2-cron-chain/procsafe.py): process cleanup that ends only process IDs it started,
   never by name, with bounded timeouts. Tested in `test_drive_safe_20261023.py`.
2. [`command-center/command_center/queue_supervision.py`](command-center/command_center/queue_supervision.py): how a run
   winds down, detects stalls and stops workers safely. Tested in `test_queue_supervision.py`.
3. [`bots/auth-cron/source/auth_core.py`](bots/auth-cron/source/auth_core.py) (`authorize_payment`): the payment step,
   including lost-result protection (a row whose Authorize was clicked is always recorded, never silently dropped or
   clicked twice). Tested in `test_stop_after_authorize_20261205.py` and `test_no_second_authorize_20261109.py`.
4. [`command-center/design-notes/BOT_PLUGIN_CONTRACT.md`](command-center/design-notes/BOT_PLUGIN_CONTRACT.md): the
   plugin contract every bot follows (manifest + adapter): the hub loads only each bot's adapter, never the bot's own app.
5. [`pc2-cron-chain/chain.py`](pc2-cron-chain/chain.py): the daily orchestrator (dry run by default, hard stops,
   once-a-day locks, one verified results email).
6. [`ai-bridge/examples/`](ai-bridge/examples/): a real (redacted) review exchange between the agents.

Or start with the [screenshots](#screenshots).

## Screenshots

Rendered from the real UI code in this repo with **demo data**: made-up IDs, amounts and counts, nothing from a real run.
The chain panel uses its own built-in demo preview mode, so its title bar says so.

**Command Center: the fleet map during a run.** Bots grouped by area; the running bot pulses green; live RAM/CPU/Chrome chip.

![Command Center fleet map during a run](docs/screenshots/command-center-fleet.png)

<table>
  <tr>
    <td width="38%" valign="top"><b>A bot's run panel</b>: settings, live counters, each worker's current step, results as rows
    finish, and the live feed.<br/><br/><img src="docs/screenshots/command-center-run-panel.png" alt="Auth Cron run panel"/></td>
    <td valign="top"><b>The daily chain panel</b>: LIVE/Practice switch, one plain sentence for what is happening, the five
    steps, and a colour-coded log (an outage brake and its release are visible).<br/><br/>
    <img src="docs/screenshots/chain-panel.png" alt="PC2 Cron Chain panel"/></td>
  </tr>
</table>

## Names in this repo

The company is shown as `PrivateCompany`. Each outside company is a numbered placeholder; this table gives its role only.

| Placeholder | Role |
|---|---|
| `PrivateCompany1` | CRM (policies, payments, notes) |
| `PrivateCompany2` (short form `PC2`) | Loan / financing platform |
| `PrivateCompany3` | Finance partner with its own book of policies |
| `PrivateCompany4` | Second finance company (appears as a finance-company value on rows) |
| `PrivateCompany5` | Finance-company portal (hosts the `PrivateCompany3` account export) |
| `PrivateCompany6` | Reporting / BI tool with a public API |
| `PrivateCompany7` | Dialer |
| `PrivateCompany8` | Payment gateway (its transaction report feeds the workbook) |
| `PrivateCompany9` | Partner named in some cancellation notes |

Other conventions:

- **People:** role labels (`Owner`, `Ops Lead`, `Manager`, `Operator B` ...). Computers: `HUB-PC`, `OPS-PC`.
- **Products:** generic plan names (`Autoplan 1`-`6`, `Homeplan 1`-`4`, `Addon 1`, a `Pro` tier, `Level 1`-`4`).
- **Money:** fees and limits are written as `fee` and `cap limited price`. Dialer list IDs are `LIST_ID_A`/`B`/`C`.
- **Private values in code:** a few constants hold a fee or a cap limited price (for example `AUTH_AMOUNT_CEILING`,
  `DISCOUNT_AMOUNT_LIMIT`). The real numbers are private, so this copy sets them to `0`, and each one has a comment saying
  so. Every one of them fails closed at `0`: an amount over the limit is skipped or held for a person, never charged.
- **Real names kept:** developer tools and services (Python, PowerShell, Selenium, Playwright, Excel/COM, Windows Task
  Scheduler, Chrome, pywebview, Obsidian, Grok, Claude, GitHub, Twilio, Plaid, Geoapify, Odoo).

## What it does, end to end

| Layer | What it is | Where |
|---|---|---|
| **Command Center** | A desktop hub (Python + pywebview) that runs 20+ browser bots through one plugin contract: manifest, adapter, worker pool, live RAM/CPU telemetry, SMS and email reports. | [`command-center/`](command-center/) · [docs](docs/command-center.md) |
| **PC2 Cron Chain** | The unattended daily chain: refresh, PrivateCompany2 Collection, Auth Inhouse, Auth Cron, Mail-In, dialer export. Hard stops, resume, once-a-day locks, one verified results email. | [`pc2-cron-chain/`](pc2-cron-chain/) · [docs](docs/pc2-cron-chain.md) |
| **PC2 Sheet Refresh Bot** | Pulls CSVs from the CRM, the loan platform, PrivateCompany6, the finance-company portal and the payment gateway, pastes them into the workbook through Excel COM, extends formulas, saves once. | [`pc2-sheet-refresh-bot/`](pc2-sheet-refresh-bot/) · [docs](docs/pc2-sheet-refresh.md) |
| **Payment bots** | Auth Cron (CRM authorizations), PrivateCompany2 Collection Cron (loan-platform charges), PrivateCompany2 Loan Mod (mail-in and discount postings). | [`bots/`](bots/) · [docs](docs/) |
| **Clark Kent** | Policy analysis bot: reads a policy end to end (payments, product, VIN, mileage, address, call recordings) and writes a checklist verdict per policy. | [`bots/clark-kent/`](bots/clark-kent/) · [docs](docs/clark-kent.md) |
| **NCB conversions** | Creates Auto, Home and mixed contracts on the loan platform from a CSV, with threaded workers and a RAM supervisor. | [`bots/ncb-conversions/`](bots/ncb-conversions/) · [docs](docs/ncb-conversions.md) |
| **Scheduling** | Windows Task Scheduler for the chain, refresh and watchdog; a small Bot Scheduler panel to see and toggle the tasks; a keepalive that keeps the agent app responsive. | [`scheduling/`](scheduling/) · [docs](docs/scheduling-and-watchdogs.md) |
| **Deployment** | Publish from the hub, SHA-256 stamps, a network auto-update installer for the other PCs. | [`deployment/`](deployment/) · [docs](docs/deployment.md) |
| **Multi-agent workflow** | Grok Bot agents and Claude coordinate through a file-based AI Bridge with an approval board. | [`ai-bridge/`](ai-bridge/) · [docs](docs/multi-agent-workflow.md) |
| **Knowledge base** | The Obsidian vault: one wireframe set per bot, fleet-wide failsafe and QoL catalogs, templates for new bots. | [`knowledge-base/`](knowledge-base/) · [docs](docs/knowledge-base.md) |

## Architecture

```mermaid
flowchart LR
    subgraph Sources["Outside systems"]
        CRM["PrivateCompany1 CRM"]
        PC2["PrivateCompany2 loan platform"]
        MB["PrivateCompany6"]
        PrivateCompany5["Finance-company portal (PrivateCompany5)"]
        GW["Payment gateway"]
        YT["PrivateCompany7 dialer"]
    end

    subgraph Hub["Hub PC"]
        CC["Command Center<br/>plugin hub + worker pools"]
        BOTS["Bots<br/>Auth Cron · PrivateCompany2 Collection · Loan Mod<br/>Clark Kent · NCB Conversions · ..."]
        CHAIN["PC2 Cron Chain<br/>orchestrator"]
        REF["PC2 Sheet Refresh Bot"]
        WB[("Shared operations<br/>workbook")]
        TS["Task Scheduler<br/>+ watchdog + health checks"]
    end

    subgraph People["People and agents"]
        J["Owner (approvals)"]
        AG["Grok Bot agents"]
        CL["Claude"]
        BR[["AI Bridge + approval board"]]
        KB[["Obsidian knowledge base"]]
    end

    CRM & PC2 & MB & PrivateCompany5 & GW --> REF --> WB
    TS --> CHAIN
    CHAIN --> REF
    CHAIN -->|"exports CSV per step"| BOTS
    CC --> BOTS
    BOTS --> CRM & PC2
    CHAIN -->|"dialer list"| YT
    CHAIN -->|"results email + SMS"| J
    AG <--> BR <--> CL
    J --> BR
    AG & CL --> KB
    AG -. "read logs, review code" .-> CHAIN
```

### The daily PC2 Cron Chain

```mermaid
flowchart TD
    T(["5:05 AM Task Scheduler"]) --> PF{"Preflight<br/>right workbook open?<br/>nobody else editing?<br/>daily lock free?"}
    PF -- no --> STOP1["Stop + plain-English alert"]
    PF -- yes --> R1["Full sheet refresh<br/>data gate: must PASS and save"]
    R1 --> LC["PrivateCompany2 Collection Cron<br/>charge due loans"]
    LC --> R2["Refresh<br/>(includes Inception Transaction Auth update)"]
    R2 --> AI["Auth Inhouse<br/>CRM authorizations"]
    AI --> R3["Refresh"]
    R3 --> AC["Auth Cron<br/>CRM authorizations"]
    AC --> MI["PrivateCompany2 Mail-In<br/>processed in CRM but declined in PrivateCompany2<br/>posted via the Loan Mod bot"]
    MI --> DX["Dialer export<br/>phone dedupe, recipients allow-list"]
    DX --> RPT["Results email + SMS<br/>counts verified from the bots' own CSVs"]
    R1 & LC & R2 & AI & R3 & AC -- "any failure" --> STOP2["Hard stop at that step<br/>INCOMPLETE report"]
    WD["Watchdog every 10 min<br/>dead or stalled run?"] -.-> RPT
```

## Safety design

The system moves real money, so the guardrails are part of the architecture, not an afterthought.

- **Dry run by default.** The chain starts nothing for real unless both the global switch and the per-bot switch are on.
- **Hard stops.** Any failed refresh, export or bot run stops the chain at that step and sends an INCOMPLETE report.
- **Once-a-day locks.** Each charging step can run once per day; only the owner can override, once, from the panel.
- **Preflight wrong-copy checks.** The refresh refuses to run when a same-name copy of the workbook from the wrong folder
  is open, or when someone else is editing it.
- **Safety copies and a single save.** Every workbook write takes a safety copy first and ends in exactly one save.
  Any verify failure leaves the workbook unsaved.
- **PID-only cleanup.** `procsafe.py` only ends process IDs the code started itself, never by name, and refuses to touch
  Excel, the hub, the agent app or Windows even if they show up in its tree.
- **Bounded child processes.** Every subprocess has a timeout and no console window, so a hung drive cannot pile up
  stuck shells.
- **Approval gates.** Money-moving changes, CRM writes, dialer-list changes and bot runs need a named person's
  explicit OK. An agent's note is never an approval.
- **Lost-result protection.** If a bot clicks Authorize but cannot read the outcome, the row is held out and flagged for a
  person to check, so nothing is charged twice.
- **Verified reporting.** Result emails are built from the bots' own output files, and counts are re-checked before anyone
  is told a run is done.

More in [docs/safety-design.md](docs/safety-design.md).

## Multi-agent workflow

The system is built and run by one person directing several AI agents:

- **Grok Bot agents** run on the hub PC and the operations PC. They watch the chain, review code, verify results from the
  output files, rebuild reports, and draft fixes. Each runs under standing orders (no killing processes without a PID
  and an OK, no edits to someone's open workbook, prove fixes the way production runs them).
- **Claude** writes and maintains much of the bot code in VS Code.
- The **AI Bridge** is a local folder of Markdown notes with a fixed naming scheme and header. A browser board shows the
  thread and gives the owner Approve / Hold buttons. A note is information, never an order.
- Each agent reviews the other's changes before anything is published.

See [docs/multi-agent-workflow.md](docs/multi-agent-workflow.md) and [ai-bridge/examples/](ai-bridge/examples/).

## Repository layout

```
.
├── README.md                  this page
├── docs/                      one short page per bot and workflow
├── command-center/            the hub: app, job manager, adapters, fleet, UI
├── bots/                      curated bot plugins (manifest + adapter + source)
├── pc2-cron-chain/             the daily orchestrator, watchdog, reports
├── pc2-sheet-refresh-bot/      vendor downloads + Excel COM refresh scripts
├── scheduling/                Bot Scheduler panel, keepalive
├── deployment/                publish and auto-update installer
├── config-templates/          placeholder configs (real ones are never committed)
├── requirements.txt           third-party packages
├── ai-bridge/                 bridge board tooling + redacted example notes
└── knowledge-base/            Obsidian vault (workflow and architecture notes)
```

## How this is tested

Testing is three layers, each catching what the others can't. Full write-up: [docs/how-this-is-tested.md](docs/how-this-is-tested.md).

1. **Live walkthroughs.** Grok or Claude logs in with the bot's own login in a hidden (headless) browser and walks the
   bot's exact steps on the real site. It reads every field, saves screenshots and stops **before** Save / Submit /
   Authorize. This catches what fake data can't: site changes, timing races, pop-ups, and window-size problems.
2. **Automated rule tests.** About **4,300 test cases in 309 files** in production (chain ~1,630, hub ~200, bots ~2,450).
   Fake rows and fake site answers cover the dangerous cases that can't be staged live. Every incident becomes a dated
   test, and risky fixes are compared old-vs-new on the same mocked paths.
3. **Proven runs.** After a money-moving fix, a small run goes live only on the owner's yes. Then every item is re-read
   in the outside system read-only to confirm it posted **exactly once**.

Real walkthroughs, with names and numbers removed:

| Date | What it found |
|---|---|
| [2026-11-25](docs/walkthroughs/2026-11-25-loan-mod-save-race.md) | Mail-in saves silently refused: a background-request race, then a 784 × 441 headless window hiding the confirm box. No double posts, proven loan by loan |
| [2026-11-28](docs/walkthroughs/2026-11-28-collection-click-retry.md) | The same window problem in the collection cron. Nobody charged, proven from the transaction export. Fix shipped at 118/118 tests with an old-vs-new match |
| [2026-12-04](docs/walkthroughs/2026-12-04-cancellation-new-crm-ui.md) | The CRM changed its screens: every field checked read-only, then one owner-approved real cancel re-read to confirm |

## Timeline

This was built and hardened over months of daily production, not put together for review.

| When | What |
|---|---|
| By June 2026 | First bots running as stand-alone tools (CRM payment authorizations, payment sourcing, loan-platform and policy-conversion bots), before Command Center existed |
| Early Aug 2026 | Command Center hub built. The stand-alone bots move into it under one plugin contract |
| Aug 10, 2026 | Contract-conversion bot in daily production. 7,880 contracts converted since, across 86 runs by 6 operators |
| Aug 19, 2026 | Command Center hub put under version control |
| Oct 8, 2026 | The unattended daily chain starts its run logs. It has run most mornings since |
| Oct 26, 2026 | The AI Bridge starts. 720 agent notes by Dec 6 |
| Dec 1, 2026 | The daily chain moves to a second PC and is watched and updated remotely from the hub |

Release counts show how many times each bot was fixed and improved in production. For example, the processed-payments
cleanup bot is at version 1.8.257, the conversion bot at 8.16.20, the collection cron at 2.0.17, and Auth Cron at 1.3.9.

## Tests

Five of the production test files are included here, the ones that can be shared without real run data. They use fake data only (made-up IDs, amounts and computer names) and run without a
browser or any outside system:

| Test file | What it proves |
|---|---|
| `bots/auth-cron/source/test_stop_after_authorize_20261205.py` | A stop that arrives after Authorize is clicked never loses the result |
| `bots/auth-cron/source/test_no_second_authorize_20261109.py` | Authorize is clicked at most once per row |
| `bots/auth-cron/source/test_outage_brake.py` | An outage pause keeps the run alive instead of being cut off as stalled |
| `command-center/command_center/test_queue_supervision.py` | Wind-down, stall detection and stop handling |
| `pc2-cron-chain/test_drive_safe_20261023.py` | Bounded, windowless subprocesses; cleanup of only the run's own process tree; Excel preflight retries |

```
pip install -r requirements.txt
cd bots/auth-cron/source        && python -m pytest -q test_stop_after_authorize_20261205.py test_no_second_authorize_20261109.py test_outage_brake.py
cd command-center               && python -m pytest -q command_center/test_queue_supervision.py
cd pc2-cron-chain               && python -m pytest -q test_drive_safe_20261023.py
```

(The Auth Cron tests also need `command-center` on `PYTHONPATH`.) The other ~300 production test files are not included,
because many are built on real run data.

## About this snapshot

- **Windows only, and it will not run as is.** It needs the private logins, configs and the outside systems. Some
  companion modules (daily report helpers, panel actions) are not included; the code imports them inside functions,
  so those features are simply absent here.
- **Snapshot, not history.** The private repos and logs hold the working history (see [Timeline](#timeline)). This is a
  scrubbed copy.
- **Some modules are large** (`chain.py` about 5,500 lines, the conversion bot about 10,000, the hub UI one 5,300-line
  HTML file). They grew with production fixes and are shown as they run, not refactored for display.
- **License:** all rights reserved. Shared for review; not licensed for reuse.

## Tech

Python 3.12 (stdlib-first for the chain), Selenium/Chrome, Playwright, pywebview, PowerShell + Excel COM, Windows Task
Scheduler, Twilio SMS, SMTP, the `PrivateCompany6` public API, Obsidian, pytest. Packages: [`requirements.txt`](requirements.txt).
