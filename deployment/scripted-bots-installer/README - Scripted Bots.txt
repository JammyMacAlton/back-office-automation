SCRIPTED BOTS - SHARED COPY
===========================

What this is
------------
Owner's PC2 Cron Chain and the tools around it, so another computer can run them too:

  PC2 Cron Chain            the panel + the 5:05 AM PrivateCompany2 / Auth Cron chain, LIST_ID_A / 0 Pay dialers
  PC2 Sheet Refresh Bot     refreshes the Test PC2 workbook (the chain runs it)
  Dialer Call Audit        the panel's "Call Audit" button + Dialer Watch
  PrivateCompany7 Daily Report        the panel's "PrivateCompany7 Report" and "Productivity" buttons
  Master Sales Log Puller  the panel's "Sales Log" button

S.D.I.R, R.D.I.R and the CC Card Sweep run on Owner's PC only and are not installed here.

This folder is for INSTALLING only. The tools are packed in _packages and cannot be run from
here. Do not edit anything in this folder: every publish from Owner's PC replaces it.


Install on a computer (once)
----------------------------
1. Python 3.12 or newer must be installed (python.org, tick "Add python.exe to PATH").
2. Let OneDrive finish syncing this shared folder.
3. Double-click  INSTALL OR UPDATE SCRIPTED BOTS.bat  in this folder.

What you get:
  - ONE button on the Desktop: "PC2 Cron Chain". It opens the panel, which has the
    LIST_ID_A / 0 Pay Dialer buttons, Call Audit, PrivateCompany7 Report, Productivity and Sales Log.
  - The code goes in C:\Users\<you>\Scripted Bots. You never need to open that folder.
  - The Test PC2 workbook goes in that folder too.
  - Logins come from the shared Command Center (same config files as Owner's PC).
  - The chain starts in TEST on this computer (practice: nothing is charged). Switch it to LIVE
    in the panel (Live switches) only when this computer takes over from Owner's.

ALL SCHEDULED BOT TASKS ARE INSTALLED SWITCHED OFF. Nothing runs, charges or sends on its
own from this computer until someone switches a task on in Task Scheduler.
Pressing a button in the panel is a manual run and works without switching anything on.


Your settings stay yours
------------------------
Settings you change on this computer (for example the dialer e-mail recipients, or the Live
switches) are KEPT when updates arrive. Owner's other changes to the same settings file are
merged in around yours. Code is always updated. The install log lists every setting it kept.


Updates
-------
Automatic. The task "Scripted Bots Auto-Update" installs the latest publish at each logon and at
3:30 AM. It skips while any of these bots is running and tries again later.
Updates never switch a task on, never switch off a task you switched on here, and never
overwrite this computer's own logs, exports, results, ledgers or data workbooks.
You can also double-click INSTALL OR UPDATE SCRIPTED BOTS.bat at any time.


Before sending a dialer list
----------------------------
Only ONE person sends each list per day. This computer cannot yet see whether
another computer already sent today's LIST_ID_A / 0 Pay list.


Taking over from Owner's PC (e.g. it is down)
---------------------------------------------
!! TWO COMPUTERS WITH THE CHAIN SWITCHED ON = LOANS CHARGED TWICE !!

1. Make sure the tasks on Owner's PC are switched OFF (or that PC is off).
2. Best: have Owner publish first, then on this computer run in a command window:
      INSTALL OR UPDATE SCRIPTED BOTS.bat --take-over
   This copies the latest ledgers and "already done today" markers, so nothing is mailed in,
   sent or charged a second time.
3. Check Excel opens C:\Users\<you>\Scripted Bots\Test PC2 COl Cron and Dialer for BOT.xlsx,
   Chrome works, and the Outlook web sign-in (PrivateCompany7) is done.
4. In the panel: Live switches > Weekday -> LIVE.
5. Open Task Scheduler, find the task (e.g. "PC2 Cron Chain"), right-click > Enable.
6. When Owner's PC is back: switch these tasks OFF here BEFORE switching them on there.

If the panel will not open, it shows why. Details: %LOCALAPPDATA%\ScriptedBots\panel_error.txt
Install log: %LOCALAPPDATA%\ScriptedBots\install_log.txt
