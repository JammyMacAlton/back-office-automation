# Back-Office Automation Platform

A production automation system that runs the daily payment and collections back office for a vehicle and home
service-contract business. It was designed and built by Jammy MacAlton, working with a team of AI agents
(Grok Bot agents and Claude) under a written set of safety rules.

Every weekday it refreshes a shared operations workbook from five outside systems, charges and authorizes customer
payments in two web platforms, posts mail-in payments, builds call lists for the dialer, and emails a verified
summary. People still approve anything that moves money for the first time, anything that writes to the CRM in a new
way, and every change to a dialer or contact list.

> **Privacy note:** names and business details have been removed for privacy. The company is shown as
> `PrivateCompany`, outside companies and vendors as `PrivateCompany1`, `PrivateCompany2`, and so on, staff as role
> labels (`Owner`, `Manager`, ...), products as generic plan names (`Autoplan 1`, `Homeplan 1`, ...), and fees and
> limits as `fee` / `cap limited price`. No customer information of any kind is included.
>
> This repository is a curated, scrubbed showcase. All logins, config files, data files, customer records and
> tenant IDs have been removed or replaced with placeholders.
> The code is shown as written for production; it will not run without the private configs.
>
> **Naming.** The author's company is called `PrivateCompany`. Every outside company, vendor and platform is anonymised as
> `PrivateCompany1`, `PrivateCompany2`, and so on, and `PC2` is the short form of `PrivateCompany2`. Dialer list IDs appear as
> `LIST_ID_A`, `LIST_ID_B` and `LIST_ID_C`. Only tool names (Python, PowerShell, Selenium, Excel, Task Scheduler, Obsidian, Grok, Claude) are real.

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
├── ai-bridge/                 bridge board tooling + redacted example notes
└── knowledge-base/            Obsidian vault (workflow and architecture notes)
```

## Tech

Python 3.12 (stdlib-first for the chain), Selenium/Chrome, pywebview, PowerShell + Excel COM, Windows Task Scheduler,
Twilio SMS, SMTP, PrivateCompany6 public API, Obsidian, pytest (about 70 chain test files, not included here because they are
built on real run data).
