# Updated Auth Cron In Progress Bot

Modern Python remake of the legacy **Auth Cron** (`test1.exe`) — PrivateCompany1 CRM payment authorization with the same QoL shell as your newer PrivateCompany2 bots.

## What it does

1. Reads `Quote ID`, `Policy No`, `Amount` from a CSV  
2. Logs into PrivateCompany1 CRM  
3. Opens each policy → **Payments** → **Add Payment**  
4. Sets **Payment Type** (e.g. Finance Payment) and **Method Source** (**Credit Card** or **Paper Check**)  
5. Submits with `btnProcess` and classifies outcomes  

## QoL vs legacy EXE

| Feature | Legacy Auth Cron | This bot |
|---------|------------------|----------|
| Source | Frozen EXE only | Readable Python |
| UI | tkinter | CustomTkinter dashboard |
| Payment Type / Method Source | Yes | Yes (ported from recovered EXE) |
| Stop mid-run | No | Yes |
| Live stats / feed | Basic | Yes |
| Per-run logs | Monolithic `output.csv` | `runs/YYYYMMDD_HHMMSS/` + combined results |
| Notifications | No | Twilio + email |

## Setup

```powershell
cd "C:\Users\<user>\Documents\BOTS\Updated Auth Cron In Progress Bot"
pip install -r requirements.txt
```

1. Fill `[login]` in `Config.txt` (copy from `Auth Cron\dist\config.txt`)  
2. Optional: copy your `.env` Twilio credentials next to `Config.txt`  
3. Drop a CSV (or use **Template** in the UI)

## Run

**Dashboard (recommended)**

```powershell
python app.py
```

Pick **Method Source: Credit Card** or **Paper Check** before Start.

**CLI**

```powershell
python auth_bot.py --input auth_cron_input.csv --method-source "Paper Check"
```

Recovered original source also lives at:
`C:\Users\<user>\Documents\BOTS\Auth Cron\recovered_src\test1.py`
