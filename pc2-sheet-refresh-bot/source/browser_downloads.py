"""Automated source downloads for the PC2 Sheet Refresh Bot.

Three downloads, each in a SEPARATE Playwright Chromium (bundled with Playwright,
its own dedicated user-data-dir under %LOCALAPPDATA%\\PC2SheetRefreshBot):

  * PrivateCompany5 PRIVATECOMPANY3 Master Account Export  (skill: export-privatecompany3-master-account-from-privatecompany5)
  * PrivateCompany1 FTP master_sales_log.zip  (skill: download-master-sales-log)
  * PrivateCompany1 Policies -> Finance Pmts only CSV, 2-week window
                                     (skill: update-privatecompany8-trans-from-privatecompany1-finance-pmts)

Safety (skill: protect-open-chrome-hub-pc):
  * Never uses channel="chrome", never connects over CDP, never touches Owner's
    Chrome processes/profile. Only the browser this module launched is closed.
  * Uses the persistent context's first page; no extra about:blank / data: tabs.
  * Credentials are read at runtime from the files Owner keeps them in and are
    never logged, written to config, or included in debug dumps.

Every file passes a sanity guard before the paste step may use it. A file that
fails its guard is renamed *.rejected so "newest file" lookups can't pick it up.
"""
from __future__ import annotations

import configparser
import csv
import json
import logging
import os
import re
import shutil
import time
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

from .config import BOT_ROOT, get, get_bool, get_int, parse_privatecompany7_privatecompany1_creds, read_privatecompany4_creds

log = logging.getLogger("pc2_sheet_refresh")

PRIVATECOMPANY1_BASE = "https://<tenant>.crm.privatecompany1.example.com"
DEFAULT_PrivateCompany5_LOGIN = "https://www.privatecompany5.example.com/EntityLogin.aspx?portfolio=<PORTFOLIO_ID>"
DEFAULT_FTP_URL = PRIVATECOMPANY1_BASE + "/secure/library/exavaultFtpView.aspx"
DEFAULT_POLICIES_URL = PRIVATECOMPANY1_BASE + "/secure/sales/policy.aspx"
HISTORY_FILE = BOT_ROOT / "logs" / "download_history.json"


class DownloadError(RuntimeError):
    """A download failed; the matching sheet must not be pasted."""


class LoginError(DownloadError):
    """Bad/unchanged login page. Never auto-retried (avoid account lockouts)."""


class BlockedError(DownloadError):
    """Captcha / 2FA / bot check. Retried once headed if config allows."""


class GuardError(DownloadError):
    """Downloaded file failed its sanity check."""


class FtpNotProvisionedError(DownloadError):
    """PrivateCompany1 Library FTP is empty or not provisioned for this user."""


# ---------------------------------------------------------------- settings
@dataclass
class BrowserSettings:
    headless: bool
    headed_retry: bool
    profile_root: Path
    debug_dir: Path
    download_timeout_ms: int
    step_timeout_ms: int
    max_drop_pct: int
    network_retries: int = 2
    network_retry_wait_s: int = 30


def browser_settings(cfg, downloads: Path) -> BrowserSettings:
    local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    prof = get(cfg, "browser", "profile_dir") or str(local / "PC2SheetRefreshBot" / "playwright_profiles")
    dbg = get(cfg, "browser", "debug_dir") or str(Path(downloads) / "pc2_bot_browser_debug")
    return BrowserSettings(
        headless=get_bool(cfg, "browser", "headless", True),
        headed_retry=get_bool(cfg, "browser", "headed_retry_on_block", True),
        profile_root=Path(prof),
        debug_dir=Path(dbg),
        download_timeout_ms=get_int(cfg, "browser", "download_timeout_seconds", 900) * 1000,
        step_timeout_ms=get_int(cfg, "browser", "step_timeout_seconds", 60) * 1000,
        max_drop_pct=get_int(cfg, "browser", "max_drop_pct", 25),
        network_retries=get_int(cfg, "browser", "network_retries", 2),
        network_retry_wait_s=get_int(cfg, "browser", "network_retry_wait_seconds", 30),
    )


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _fmt_mdY(d: date) -> str:
    return f"{d.month}/{d.day}/{d.year}"


def _parse_mdY(s: str) -> date:
    s = (s or "").strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Bad date {s!r} (use M/D/YYYY)")


# ---------------------------------------------------------------- history
def _load_history() -> dict:
    try:
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_history(kind: str, rows: int, path: Path) -> None:
    h = _load_history()
    h[kind] = {"rows": rows, "file": path.name, "at": datetime.now().isoformat(timespec="seconds")}
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(h, indent=2), encoding="utf-8")


def _drop_check(kind: str, rows: int, max_drop_pct: int, problems: list[str]) -> None:
    last = (_load_history().get(kind) or {}).get("rows")
    if last and max_drop_pct > 0 and rows < last * (1 - max_drop_pct / 100.0):
        problems.append(
            f"{rows} rows is >{max_drop_pct}% below the last good download ({last} rows) — looks short"
        )


def _reject(path: Path) -> Path:
    bad = path.with_name(path.name + ".rejected")
    try:
        if bad.exists():
            bad.unlink()
        path.rename(bad)
        return bad
    except OSError:
        return path


# ---------------------------------------------------------------- browser
@contextmanager
def _browser(profile: str, bs: BrowserSettings, headless: bool):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover
        raise DownloadError(
            "Playwright is not installed. Run: py -3 -m pip install --user playwright "
            "&& py -3 -m playwright install chromium"
        ) from exc
    user_dir = bs.profile_root / profile
    user_dir.mkdir(parents=True, exist_ok=True)
    pw = sync_playwright().start()
    ctx = None
    try:
        # Bundled Playwright Chromium + dedicated user-data-dir. No channel="chrome",
        # no connect_over_cdp: Owner's Chrome can't be reached from here.
        ctx = pw.chromium.launch_persistent_context(
            str(user_dir),
            headless=headless,
            accept_downloads=True,
            viewport={"width": 1400, "height": 900},
        )
        ctx.set_default_timeout(bs.step_timeout_ms)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        yield ctx, page
    finally:
        if ctx is not None:
            try:
                ctx.close()  # closes ONLY the browser this module launched
            except Exception:  # noqa: BLE001
                pass
        pw.stop()


def _dump(page, bs: BrowserSettings, tag: str) -> None:
    """Screenshot + HTML for debugging. Typed input values are not serialized."""
    try:
        bs.debug_dir.mkdir(parents=True, exist_ok=True)
        base = bs.debug_dir / f"{_stamp()}_{tag}"
        page.screenshot(path=str(base) + ".png", full_page=True)
        Path(str(base) + ".html").write_text(page.content(), encoding="utf-8")
        log.info("Debug dump: %s.png/.html", base)
    except Exception as exc:  # noqa: BLE001
        log.info("Debug dump failed (%s)", exc)


_BLOCK_FRAMES = (
    "iframe[src*='recaptcha'], iframe[src*='hcaptcha'], iframe[src*='turnstile'], "
    "iframe[src*='challenges.cloudflare.com']"
)
_BLOCK_TEXT = re.compile(r"(?i)verify you are human|are you a robot|unusual traffic|checking your browser")


def _check_blocked(page, site: str) -> None:
    try:
        if page.locator(_BLOCK_FRAMES).count():
            raise BlockedError(f"{site}: captcha / bot check on page")
        title = page.title() or ""
        if re.search(r"(?i)just a moment|attention required", title):
            raise BlockedError(f"{site}: bot check page ({title})")
        otp = page.locator("#otpInput")
        if otp.count() and otp.first.is_visible():
            raise BlockedError(f"{site}: asks for a one-time verification code (2FA)")
        body = page.locator("body").inner_text(timeout=5000)
        if _BLOCK_TEXT.search(body or ""):
            raise BlockedError(f"{site}: bot check text on page")
    except BlockedError:
        raise
    except Exception:  # noqa: BLE001
        return


_NET_ERR = re.compile(
    r"net::ERR_|NS_ERROR_|ERR_NAME_NOT_RESOLVED|ERR_INTERNET_DISCONNECTED|ERR_CONNECTION|ERR_TIMED_OUT|"
    r"ERR_NETWORK_CHANGED|ERR_ADDRESS_UNREACHABLE|ECONNRESET|ECONNREFUSED|ETIMEDOUT|getaddrinfo|"
    r"Navigation failed because page crashed|Target page, context or browser has been closed|"
    r"\b50[0234]\b|Service Unavailable|Bad Gateway|Gateway Time-?out",
    re.I,
)


def _is_transient_network(exc: BaseException) -> bool:
    """Transient navigation/network failure (DNS, reset, 5xx page). Login/guard/block errors never count."""
    if isinstance(exc, (LoginError, GuardError, BlockedError)):
        return False
    return bool(_NET_ERR.search(f"{type(exc).__name__}: {exc}"))


def _run_modes(site: str, profile: str, bs: BrowserSettings, flow: Callable) -> dict:
    """Run flow(page) headless (default); retry headed once if blocked / timed out.

    Transient network/navigation errors (DNS, connection reset, 5xx) are retried in the SAME mode up to
    bs.network_retries times, waiting bs.network_retry_wait_s * attempt between tries. Guards are unchanged:
    every retry produces a brand-new file that must pass its guard again. LoginError is never retried.
    """
    from playwright.sync_api import TimeoutError as PwTimeout

    modes = [bs.headless]
    if bs.headless and bs.headed_retry:
        modes.append(False)
    last: Exception | None = None
    for i, headless in enumerate(modes):
        mode = "headless" if headless else "headed"
        net_try = 0
        while True:
            t0 = time.time()
            log.info("%s: starting separate Playwright Chromium (%s, profile %s)%s", site, mode, profile,
                     f" [network retry {net_try}/{bs.network_retries}]" if net_try else "")
            try:
                with _browser(profile, bs, headless) as (_ctx, page):
                    try:
                        res = flow(page)
                    except (BlockedError, PwTimeout):
                        _dump(page, bs, f"{profile}_{mode}_fail")
                        raise
                    except LoginError:
                        _dump(page, bs, f"{profile}_{mode}_login_fail")
                        raise
                    except Exception:
                        _dump(page, bs, f"{profile}_{mode}_error")
                        raise
                res["mode"] = mode
                res["browser_seconds"] = round(time.time() - t0, 1)
                if net_try:
                    res["network_retries"] = net_try
                log.info("%s: browser part done in %ss (%s)", site, res["browser_seconds"], mode)
                return res
            except (BlockedError, PwTimeout) as exc:
                last = exc
                more = i + 1 < len(modes)
                log.warning("%s: %s mode failed: %s%s", site, mode, str(exc).splitlines()[0],
                            " - retrying headed" if more else "")
                break
            except LoginError:
                raise
            except Exception as exc:  # noqa: BLE001
                if _is_transient_network(exc) and net_try < bs.network_retries:
                    net_try += 1
                    wait = bs.network_retry_wait_s * net_try
                    log.warning("%s: transient network error (%s) - waiting %ss then retry %s/%s",
                                site, str(exc).splitlines()[0][:200], wait, net_try, bs.network_retries)
                    time.sleep(wait)
                    continue
                raise
    if len(modes) == 1 and isinstance(last, BlockedError):
        raise last
    raise DownloadError(f"{site}: download failed in all modes ({', '.join('headless' if m else 'headed' for m in modes)}): {last}")


def _visible(locator, timeout_ms: int):
    locator.first.wait_for(state="visible", timeout=timeout_ms)
    return locator.first


def _save_download(dl, dest: Path) -> Path:
    fail = dl.failure()
    if fail:
        raise DownloadError(f"Browser download failed: {fail}")
    part = dest.with_name(dest.name + ".part")
    dl.save_as(str(part))
    if not part.is_file() or part.stat().st_size == 0:
        raise DownloadError(f"Download saved 0 bytes ({dest.name})")
    os.replace(part, dest)
    return dest


# ================================================================ PrivateCompany5 PRIVATECOMPANY3
PrivateCompany5_USER = "#ctlLogin_ctlNewUserLogin_acct"
PrivateCompany5_PWD = "#ctlLogin_ctlNewUserLogin_pwd"
PrivateCompany5_LOGIN_BTN = "button[onclick='submitLogin()']"
PrivateCompany5_REPORT = "PRIVATECOMPANY3 Master Account Export"
_LITERAL = re.compile(r"LiteralName=([0-9a-fA-F-]{36})")


def _privatecompany3_creds(cfg) -> tuple[str, str]:
    path = Path(get(cfg, "privatecompany3", "privatecompany3_config"))
    if not path.is_file():
        raise LoginError(f"PrivateCompany3 Policy Conversion config not found: {path}")
    p = configparser.RawConfigParser()
    p.read(path, encoding="utf-8")
    if "privatecompany3_login" not in p:
        raise LoginError(f"[privatecompany3_login] missing in {path}")
    user = (p["privatecompany3_login"].get("username") or "").strip()
    pwd = (p["privatecompany3_login"].get("password") or "").strip()
    if not user or not pwd:
        raise LoginError(f"[privatecompany3_login] username/password empty in {path}")
    return user, pwd


def _privatecompany5_monitor_rows(mon) -> list[dict]:
    rows = []
    for tr in mon.locator("#grdvw_ReportDetail tr").all():
        tds = tr.locator("td")
        if tds.count() < 3:
            continue
        name = (tds.nth(1).inner_text() or "").strip()
        status = (tds.nth(2).inner_text() or "").replace("\xa0", " ").strip()
        lit = None
        dl = tds.nth(2).locator("a", has_text="Download")
        if dl.count():
            m = _LITERAL.search(dl.first.get_attribute("onclick") or "")
            lit = m.group(1) if m else None
        if name:
            rows.append({"name": name, "status": status, "literal": lit, "link": dl.first if dl.count() else None})
    return rows


def _privatecompany5_flow(cfg, bs: BrowserSettings, downloads: Path, begin: date, end: date, include_archived: bool):
    def flow(page) -> dict:
        url = get(cfg, "privatecompany3", "privatecompany5_login_url") or DEFAULT_PrivateCompany5_LOGIN
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        _check_blocked(page, "PrivateCompany5")
        user_box = page.locator(PrivateCompany5_USER)
        if user_box.count() and user_box.first.is_visible():
            user, pwd = _privatecompany3_creds(cfg)
            log.info("PrivateCompany5: signing in as %s ([privatecompany3_login])", user)
            page.fill(PrivateCompany5_USER, user)
            page.fill(PrivateCompany5_PWD, pwd)
            del pwd
            page.click(PrivateCompany5_LOGIN_BTN)
            deadline = time.time() + 45
            while time.time() < deadline:
                page.wait_for_timeout(1000)
                if "mainview" in page.url.lower():
                    break
                _check_blocked(page, "PrivateCompany5")
            if "mainview" not in page.url.lower():
                errs = [e.strip() for e in page.locator("#acctError, #pwdError, .error").all_inner_texts() if e.strip()]
                raise LoginError(f"PrivateCompany5 login did not reach Mainview ({'; '.join(errs) or 'no error text'})")
        _check_blocked(page, "PrivateCompany5")
        if "mainview" not in page.url.lower():
            raise LoginError(f"PrivateCompany5: unexpected page after login: {page.url.split('?')[0]}")

        page.get_by_text("Reports", exact=True).filter(visible=True).first.click()
        _visible(page.get_by_text(PrivateCompany5_REPORT, exact=True).filter(visible=True), bs.step_timeout_ms).click()
        beg = _visible(page.locator("td[data-param-name='BeginDateLimit'] input[id$='dtbDate']"), bs.step_timeout_ms)
        endb = page.locator("td[data-param-name='EndDateLimit'] input[id$='dtbDate']").first
        beg.fill(_fmt_mdY(begin)); beg.press("Tab")
        endb.fill(_fmt_mdY(end)); endb.press("Tab")
        page.wait_for_timeout(500)
        got = (beg.input_value().strip(), endb.input_value().strip())
        if got != (_fmt_mdY(begin), _fmt_mdY(end)):
            raise DownloadError(f"PrivateCompany5 date fields did not take: {got}")
        chk = page.locator("td[data-param-name='IncludeArchivedAccounts'] input[type=checkbox]").first
        if chk.is_checked() != include_archived:
            cid = chk.get_attribute("id") or ""
            lbl = page.locator(f"label[for='{cid}']") if cid else None
            if lbl is not None and lbl.count():
                lbl.first.click()  # styled checkbox: the label receives the click
            else:
                chk.set_checked(include_archived, force=True)
            page.wait_for_timeout(400)
        if chk.is_checked() != include_archived:
            chk.set_checked(include_archived, force=True)
            page.wait_for_timeout(400)
        if chk.is_checked() != include_archived:
            raise DownloadError("PrivateCompany5: could not set Include Archived Accounts")
        fmt = page.locator("table[id$='cboReportFormat']").first.get_attribute("i1selectedtext") or ""
        if fmt.strip().lower() != "excel":
            raise DownloadError(f"PrivateCompany5 report format is {fmt!r}, expected Excel")
        log.info("PrivateCompany5: %s %s..%s, Include Archived=%s, format=Excel",
                 PrivateCompany5_REPORT, got[0], got[1], include_archived)

        # Baseline of exports that already exist, so we only take the NEW one.
        baseline: set[str] = set()
        base_count = 0
        baseline_ok = False
        link = page.locator("#ctlBanner_lnkReportMonitor")
        if link.count():
            try:
                with page.expect_popup(timeout=15000) as pi:
                    link.first.click()
                m0 = pi.value
                m0.wait_for_load_state("domcontentloaded")
                m0.wait_for_timeout(2500)
                rows0 = [r for r in _privatecompany5_monitor_rows(m0) if r["name"] == PrivateCompany5_REPORT]
                baseline = {r["literal"] for r in rows0 if r["literal"]}
                base_count = len(rows0)
                baseline_ok = True
                m0.close()
            except Exception as exc:  # noqa: BLE001
                log.info("PrivateCompany5: baseline monitor read skipped (%s)", exc)
        log.info("PrivateCompany5: %s existing export(s) in Report Monitor (ignored)", base_count)

        t_run = time.time()
        with page.expect_popup(timeout=30000) as pi:
            page.locator("input[type=submit][value='Run']").filter(visible=True).first.click()
        mon = pi.value
        mon.wait_for_load_state("domcontentloaded")
        wait_s = get_int(cfg, "privatecompany3", "export_wait_seconds", 600)
        deadline = time.time() + wait_s
        target = None
        last_status = None
        while time.time() < deadline:
            mon.wait_for_timeout(4000)
            rows = [r for r in _privatecompany5_monitor_rows(mon) if r["name"] == PrivateCompany5_REPORT]
            if not baseline_ok:
                # Baseline read failed: treat whatever is listed on the first poll as old.
                baseline_ok = True
                baseline = {r["literal"] for r in rows if r["literal"]}
                continue
            new = [r for r in rows if r["literal"] and r["literal"] not in baseline and r["status"].startswith("Ready")]
            top = rows[0]["status"] if rows else "?"
            if top != last_status:
                log.info("PrivateCompany5 Report Monitor: newest export status = %s (%ss)", top, round(time.time() - t_run))
                last_status = top
            if rows and re.search(r"(?i)error|fail", rows[0]["status"]):
                raise DownloadError(f"PrivateCompany5 export failed: {rows[0]['status']}")
            if new:
                target = new[0]
                break
        if not target:
            raise DownloadError(f"PrivateCompany5: new export not Ready after {wait_s}s (last status {last_status})")
        export_s = round(time.time() - t_run, 1)
        dest = downloads / f"PRIVATECOMPANY3MasterAccountExport_{_stamp()}.xlsx"
        with mon.expect_download(timeout=bs.download_timeout_ms) as di:
            target["link"].click()
        _save_download(di.value, dest)
        mon.close()
        log.info("PrivateCompany5: downloaded %s (%s bytes) export took %ss", dest.name, dest.stat().st_size, export_s)
        return {"file": dest, "export_seconds": export_s}

    return flow


def xlsx_sheet1_stats(path: Path) -> tuple[int, int]:
    """(rows incl. header, columns) from the first worksheet XML, streamed."""
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(path) as z:
        sheets = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
        if not sheets:
            raise GuardError(f"{path.name}: no worksheet inside")
        rows = 0
        max_col = 0
        with z.open(sheets[0]) as fh:
            for _ev, el in ET.iterparse(fh):
                tag = el.tag.rsplit("}", 1)[-1]
                if tag == "row":
                    if len(el):
                        rows += 1
                    if rows == 1:
                        max_col = max(max_col, len(el))
                    el.clear()
        return rows, max_col


def guard_privatecompany3(path: Path, cfg, bs: BrowserSettings) -> dict:
    rows, cols = xlsx_sheet1_stats(path)
    data = max(rows - 1, 0)
    lo = get_int(cfg, "privatecompany3", "min_rows", 4000)
    hi = get_int(cfg, "privatecompany3", "max_rows", 20000)
    problems: list[str] = []
    if data <= 0:
        problems.append("0 data rows")
    if data < lo:
        problems.append(f"{data} rows < min {lo} (short export — Include Archived unchecked / old export?)")
    if data > hi:
        problems.append(f"{data} rows > max {hi}")
    if cols < 70:
        problems.append(f"only {cols} header columns (expected 70+ for A–BR)")
    _drop_check("privatecompany3", data, bs.max_drop_pct, problems)
    log.info("PRIVATECOMPANY3 GUARD: %s data rows, %s columns (min %s, max %s)", data, cols, lo, hi)
    if problems:
        bad = _reject(path)
        raise GuardError("PRIVATECOMPANY3 GUARD FAILED — not pasting: " + "; ".join(problems) + f" (file → {bad.name})")
    _save_history("privatecompany3", data, path)
    return {"rows": data, "columns": cols}


def download_privatecompany3(cfg, downloads: Path) -> dict:
    t0 = time.time()
    bs = browser_settings(cfg, downloads)
    begin = _parse_mdY(get(cfg, "privatecompany3", "begin_date") or "1/1/2020")
    end_s = get(cfg, "privatecompany3", "end_date")
    end = _parse_mdY(end_s) if end_s else date.today()
    res = _run_modes("PrivateCompany5 PRIVATECOMPANY3 export", "privatecompany5", bs,
                     _privatecompany5_flow(cfg, bs, Path(downloads), begin, end, get_bool(cfg, "privatecompany3", "include_archived", True)))
    res.update(guard_privatecompany3(res["file"], cfg, bs))
    res.update({"kind": "privatecompany3", "begin": _fmt_mdY(begin), "end": _fmt_mdY(end), "seconds": round(time.time() - t0, 1)})
    return res


# ================================================================ PrivateCompany1 login
def _privatecompany1_creds(cfg) -> tuple[str, str]:
    path = Path(get(cfg, "privatecompany1", "privatecompany7config"))
    if not path.is_file():
        raise LoginError(f"privatecompany7config.txt not found: {path}")
    try:
        c = parse_privatecompany7_privatecompany1_creds(path)
    except Exception as exc:  # noqa: BLE001
        raise LoginError(f"Could not read PrivateCompany1 Crm login from {path}: {exc}") from None
    want = (get(cfg, "privatecompany1", "required_username") or "<privatecompany1_ftp_user>").lower()
    if c["username"].strip().lower() != want:
        raise LoginError(
            f"privatecompany7config PrivateCompany1 Crm username is {c['username']!r}, expected {want!r} "
            "(only <privatecompany1_ftp_user> has FTP/Library access)"
        )
    return c["username"].strip(), c["password"]


def _privatecompany1_open(page, cfg, bs: BrowserSettings, target_url: str) -> None:
    page.goto(target_url, wait_until="domcontentloaded")
    page.wait_for_timeout(1500)
    _check_blocked(page, "PrivateCompany1")
    box = page.locator("#txtUsername")
    if box.count() and box.first.is_visible():
        user, pwd = _privatecompany1_creds(cfg)
        log.info("PrivateCompany1: signing in as %s (privatecompany7config PrivateCompany1 Crm)", user)
        page.fill("#txtUsername", user)
        page.fill("#txtPassword", pwd)
        del pwd
        page.click("#btnLogin")
        deadline = time.time() + 45
        while time.time() < deadline:
            page.wait_for_timeout(1000)
            if "login.aspx" not in page.url.lower():
                break
            _check_blocked(page, "PrivateCompany1")
        if "login.aspx" in page.url.lower():
            raise LoginError("PrivateCompany1 login failed for <privatecompany1_ftp_user> (still on login page)")
        page.wait_for_load_state("domcontentloaded")
    path = target_url.split(PRIVATECOMPANY1_BASE, 1)[-1].lower()
    if path not in page.url.lower():
        page.goto(target_url, wait_until="domcontentloaded")
    _check_blocked(page, "PrivateCompany1")
    if "login.aspx" in page.url.lower():
        raise LoginError("PrivateCompany1: bounced back to login page")


def _wait_privatecompany1_grid_ajax(page, sec: int = 180) -> None:
    """Telerik loading overlay on Policies tabs blocks right-clicks until it clears."""
    overlay = page.locator("#ctl00_ContentPlaceHolder1_GridsLoadingPanelUnderTabsDiv .raDiv")
    deadline = time.time() + sec
    while time.time() < deadline:
        try:
            if overlay.count() and overlay.first.is_visible():
                page.wait_for_timeout(400)
                continue
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(250)
        if not overlay.count() or not overlay.first.is_visible():
            return
    log.warning("PrivateCompany1 grid: loading overlay still visible after %ss", sec)


def _policy_grid_index(page) -> str:
    dsc = page.locator("span[id$='_ctl00DSC']").filter(visible=True).first
    _visible(dsc, 15000)
    m = re.search(r"rg(\d+)_ctl00DSC", dsc.get_attribute("id") or "")
    if not m:
        raise DownloadError("Policies grid: could not read rgNN from item count label")
    return m.group(1)


def _export_policy_grid_csv(page, bs: BrowserSettings, downloads: Path, grid_n: str,
                            dest: Path, label: str, download_timeout_ms: int | None = None) -> Path:
    _wait_privatecompany1_grid_ajax(page, 180)
    row = _visible(page.locator(f"tr[id^='ctl00_ContentPlaceHolder1_rg{grid_n}_ctl00__']"),
                   bs.step_timeout_ms)
    row.click(button="right", force=True)
    menu = page.locator(f"#ctl00_ContentPlaceHolder1_rcm{grid_n}_detached")
    _visible(menu.locator("span.rmText", has_text="Export Grid Data"), 10000).hover()
    _visible(menu.locator("span.rmText", has_text="CSV (Comma Delimited)"), 10000).click()
    frame = None
    dl_deadline = time.time() + 45
    while time.time() < dl_deadline and frame is None:
        page.wait_for_timeout(500)
        frame = next((f for f in page.frames if "exportgrid.aspx" in (f.url or "").lower()), None)
    if frame is None:
        raise DownloadError(f"{label}: Export Grid Data dialog did not open")
    btn = frame.locator("#btnExport_input")
    btn.wait_for(state="visible", timeout=bs.step_timeout_ms)
    t1 = time.time()
    with page.expect_download(timeout=download_timeout_ms or bs.download_timeout_ms) as di:
        btn.click()
    _save_download(di.value, dest)
    log.info("%s: downloaded %s (%s bytes) in %ss", label, dest.name, dest.stat().st_size,
             round(time.time() - t1, 1))
    return dest


def saleslog_grid_window(cfg) -> tuple[date, date]:
    raw = (get(cfg, "privatecompany1", "saleslog_grid_start") or "1/1/2000").strip()
    start = _parse_mdY(raw)
    return start, date.today()


# ================================================================ Master Saleslog FTP
def _ftp_flow(cfg, bs: BrowserSettings, downloads: Path):
    def flow(page) -> dict:
        url = get(cfg, "privatecompany1", "ftp_view_url") or DEFAULT_FTP_URL
        _privatecompany1_open(page, cfg, bs, url)
        err = page.locator("#ctl00_ContentPlaceHolder1_lblErrorMessage")
        if err.count():
            msg = (err.inner_text(timeout=2000) or "").strip()
            if msg and re.search(r"FTP has not been setup|not been setup", msg, re.I):
                raise FtpNotProvisionedError(msg)
        grid = "#ctl00_ContentPlaceHolder1_rgDocuments"
        link = page.locator(f"{grid} a", has_text=re.compile(r"^\s*master_sales_log\.zip\s*$", re.I))
        if link.count() == 0 and err.count():
            msg = (err.inner_text(timeout=2000) or "").strip() or "master_sales_log.zip not listed"
            if re.search(r"FTP|No Documents|not been setup", msg, re.I):
                raise FtpNotProvisionedError(msg)
        _visible(link, bs.step_timeout_ms)
        cells = link.first.locator("xpath=ancestor::tr[1]").locator("td").all_inner_texts()
        created = cells[2].strip() if len(cells) > 2 else "?"
        size = cells[3].strip() if len(cells) > 3 else "?"
        log.info("PrivateCompany1 FTP: master_sales_log.zip listed — created %s, size %s", created, size)
        dest = downloads / f"master_sales_log_{_stamp()}.zip"
        t0 = time.time()
        with page.expect_download(timeout=bs.download_timeout_ms) as di:
            link.first.click()  # the file-name link only (never the Delete icon)
        _save_download(di.value, dest)
        log.info("PrivateCompany1 FTP: downloaded %s (%s bytes) in %ss", dest.name, dest.stat().st_size, round(time.time() - t0, 1))
        return {"zip": dest, "ftp_created": created, "ftp_size": size}

    return flow


def csv_stats(path: Path, date_col: str | None = None) -> dict:
    """Stream a CSV: header, data rows, optional min/max of a date column."""
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        r = csv.reader(fh)
        try:
            header = next(r)
        except StopIteration:
            return {"header": [], "rows": 0, "min": None, "max": None, "bad_dates": 0}
        idx = None
        if date_col:
            low = [h.strip().lower() for h in header]
            idx = low.index(date_col.lower()) if date_col.lower() in low else None
        rows = bad = 0
        mn = mx = None
        for rec in r:
            if not rec or not any(x.strip() for x in rec):
                continue
            rows += 1
            if idx is not None and idx < len(rec):
                v = rec[idx].strip().split(" ")[0]
                try:
                    d = datetime.strptime(v, "%m/%d/%Y").date() if "/" in v else datetime.strptime(v[:10], "%Y-%m-%d").date()
                except ValueError:
                    bad += 1
                    continue
                mn = d if mn is None or d < mn else mn
                mx = d if mx is None or d > mx else mx
    return {"header": header, "rows": rows, "min": mn, "max": mx, "bad_dates": bad}


def guard_saleslog(csv_path: Path, cfg, bs: BrowserSettings) -> dict:
    st = csv_stats(csv_path, "EffectiveDate")
    lo = get_int(cfg, "privatecompany1", "saleslog_min_rows", 150000)
    hi = get_int(cfg, "privatecompany1", "saleslog_max_rows", 400000)
    problems: list[str] = []
    hdr = [h.strip().lower() for h in st["header"]]
    if "quoteid" not in hdr or "effectivedate" not in hdr:
        problems.append(f"header missing QuoteId/EffectiveDate ({st['header'][:5]})")
    if st["rows"] <= 0:
        problems.append("0 data rows")
    if st["rows"] < lo:
        problems.append(f"{st['rows']} rows < min {lo}")
    if st["rows"] > hi:
        problems.append(f"{st['rows']} rows > max {hi}")
    _drop_check("saleslog", st["rows"], bs.max_drop_pct, problems)
    log.info("MASTER SALESLOG GUARD: %s rows, %s columns, EffectiveDate %s..%s (min %s, max %s)",
             st["rows"], len(st["header"]), st["min"], st["max"], lo, hi)
    if problems:
        raise GuardError("MASTER SALESLOG GUARD FAILED — not pasting: " + "; ".join(problems))
    return {"rows": st["rows"], "columns": len(st["header"]),
            "effective_min": str(st["min"]), "effective_max": str(st["max"])}


def unzip_saleslog(zip_path: Path, out_csv: Path) -> Path:
    tmp = out_csv.with_name(out_csv.name + ".part")
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        target = next((n for n in names if n.lower().endswith("master_sales_log.csv")), None) or \
            next((n for n in names if n.lower().endswith(".csv")), None)
        if not target:
            raise GuardError(f"No CSV inside {zip_path.name} ({names[:5]})")
        with zf.open(target) as src, open(tmp, "wb") as dst:
            while True:
                b = src.read(1 << 20)
                if not b:
                    break
                dst.write(b)
    return tmp


def _saleslog_grid_flow(cfg, bs: BrowserSettings, downloads: Path):
  """Policies -> Master Saleslog -> Export Grid (Owner 11/17: FTP view down). QuoteId is column 1, same as policyid."""
  start, end = saleslog_grid_window(cfg)

  def flow(page) -> dict:
    url = get(cfg, "privatecompany1", "policies_url") or DEFAULT_POLICIES_URL
    _privatecompany1_open(page, cfg, bs, url)
    tab = page.locator("span.rtsTxt", has_text=re.compile(r"^\s*Master Saleslog\s*$", re.I))
    _visible(tab, bs.step_timeout_ms).click()
    _wait_privatecompany1_grid_ajax(page, 120)
    page.wait_for_timeout(1500)
    n = _policy_grid_index(page)
    before = _grid_count(page, n)
    sd = page.locator(f"input[id*='StartDate{n}'][id$='_dateInput']").first
    ed = page.locator(f"input[id*='EndDate{n}'][id$='_dateInput']").first
    _visible(sd, bs.step_timeout_ms)
    sd.click(); sd.fill(_fmt_mdY(start)); sd.press("Tab")
    ed.click(); ed.fill(_fmt_mdY(end)); ed.press("Tab")
    page.wait_for_timeout(600)
    got = (sd.input_value().strip(), ed.input_value().strip())
    if got != (_fmt_mdY(start), _fmt_mdY(end)):
        raise DownloadError(f"Master Saleslog: date fields did not take: {got}")
    log.info("Master Saleslog Export Grid: StartDate=%s EndDate=%s (grid before: %s)", got[0], got[1], before)
    page.click(f"#ctl00_ContentPlaceHolder1_ibtnSearch{n}")
    _wait_privatecompany1_grid_ajax(page, 300)
    deadline = time.time() + max(240, bs.step_timeout_ms / 1000)
    count = None
    stable = 0
    t0g = time.time()
    while time.time() < deadline:
        page.wait_for_timeout(2500)
        c = _grid_count(page, n)
        if c is None:
            continue
        changed_or_waited = (c != before) or (time.time() - t0g > 30)
        stable = stable + 1 if (c == count and changed_or_waited) else 0
        count = c
        if stable >= 2:
            break
    if not count or count < get_int(cfg, "privatecompany1", "saleslog_min_rows", 150000):
        raise DownloadError(f"Master Saleslog grid shows {count} items after search (need full master log)")
    dest = downloads / f"master_sales_log_grid_{_stamp()}.csv"
    grid_dl = max(bs.download_timeout_ms, get_int(cfg, "privatecompany1", "saleslog_grid_download_seconds", 2400) * 1000)
    _export_policy_grid_csv(page, bs, downloads, n, dest, "PrivateCompany1 Master Saleslog Export Grid",
                            download_timeout_ms=grid_dl)
    return {"file": dest, "grid_count": count, "via": "grid"}

  return flow


def _commit_saleslog_csv(tmp: Path, final_csv: Path, cfg, bs: BrowserSettings, res: dict, t0: float,
                         extra_reject: Path | None = None) -> dict:
    try:
        g = guard_saleslog(tmp, cfg, bs)
    except GuardError:
        _reject(tmp)
        if extra_reject:
            _reject(extra_reject)
        raise
    try:
        os.replace(tmp, final_csv)
    except OSError as exc:
        raise DownloadError(f"Could not replace {final_csv} (open in Excel?): {exc}") from exc
    _save_history("saleslog", g["rows"], final_csv)
    res.update(g)
    res.update({"kind": "saleslog", "file": final_csv, "seconds": round(time.time() - t0, 1)})
    return res


def download_master_saleslog(cfg, downloads: Path) -> dict:
    t0 = time.time()
    downloads = Path(downloads)
    bs = browser_settings(cfg, downloads)
    mode = (get(cfg, "privatecompany1", "saleslog_source") or "ftp_then_grid").strip().lower()
    final_csv = downloads / "master_sales_log.csv"
    res: dict = {}
    zip_path: Path | None = None
    tmp: Path | None = None
    if mode != "grid_only":
        try:
            res = _run_modes("PrivateCompany1 Master Saleslog FTP", "privatecompany1", bs, _ftp_flow(cfg, bs, downloads))
            zip_path = res["zip"]
            tmp = unzip_saleslog(zip_path, final_csv)
            res["via"] = "ftp"
        except DownloadError as exc:
            if mode == "ftp_only":
                raise
            if mode != "ftp_then_grid":
                raise
            log.warning("PrivateCompany1 FTP failed — trying Master Saleslog Export Grid (%s)", str(exc).splitlines()[0])
    if tmp is None:
        res = _run_modes("PrivateCompany1 Master Saleslog Export Grid", "privatecompany1", bs,
                         _saleslog_grid_flow(cfg, bs, downloads))
        tmp = Path(res["file"])
    return _commit_saleslog_csv(tmp, final_csv, cfg, bs, res, t0, zip_path)


# ================================================================ Finance Pmts
FIN_COLUMNS = ["QuoteId", "Status", "PolicyNumber", "ResponseCode", "PaymentDate", "CreateUsername",
               "PaymentStatus", "PaymentAmount", "FullNameFL", "PaymentType", "PaymentMethodName",
               "AccountNumberLast4", "CheckNumber", "ProductType", "FinanceRemitNumber", "Phone1"]


def finance_window(cfg, as_of: date | None = None) -> tuple[date, date]:
    end = as_of or date.today()
    return end - timedelta(days=get_int(cfg, "privatecompany1", "finance_window_days", 14)), end


def _grid_count(page, n: str) -> int | None:
    try:
        t = page.locator(f"#ctl00_ContentPlaceHolder1_rg{n}_ctl00DSC").first.inner_text(timeout=3000)
        return int(re.sub(r"[^\d]", "", t) or "0")
    except Exception:  # noqa: BLE001
        return None


def _finance_flow(cfg, bs: BrowserSettings, downloads: Path, start: date, end: date):
    def flow(page) -> dict:
        url = get(cfg, "privatecompany1", "policies_url") or DEFAULT_POLICIES_URL
        _privatecompany1_open(page, cfg, bs, url)
        tab = page.locator("span.rtsTxt", has_text=re.compile(r"^\s*Finance Pmts only\s*$"))
        _visible(tab, bs.step_timeout_ms).click()
        sd = _visible(page.locator("input[id*='StartDate'][id$='_dateInput']").filter(visible=True), bs.step_timeout_ms)
        m = re.search(r"StartDate(\d+)_dateInput", sd.get_attribute("id") or "")
        if not m:
            raise DownloadError("Finance Pmts: StartDate field not recognised")
        n = m.group(1)
        ed = page.locator(f"input[id$='EndDate{n}_dateInput']").first
        # Skill step 3: wait until the Finance Pmts only grid has FINISHED loading (item count visible and
        # unchanged across consecutive polls) BEFORE touching the date filters.
        before = None
        same = 0
        load_deadline = time.time() + max(90, bs.step_timeout_ms / 1000)
        t_load = time.time()
        while time.time() < load_deadline:
            page.wait_for_timeout(2000)
            c0 = _grid_count(page, n)
            if c0 is None:
                same = 0
                continue
            same = same + 1 if c0 == before else 0
            before = c0
            if same >= 2:
                break
        log.info("PrivateCompany1 Finance Pmts only: initial grid loaded (%s items) after %ss", before, round(time.time() - t_load, 1))
        sd.click(); sd.fill(_fmt_mdY(start)); sd.press("Tab")
        ed.click(); ed.fill(_fmt_mdY(end)); ed.press("Tab")
        page.wait_for_timeout(600)
        got = (sd.input_value().strip(), ed.input_value().strip())
        if got != (_fmt_mdY(start), _fmt_mdY(end)):
            raise DownloadError(f"Finance Pmts date fields did not take: {got}")
        log.info("PrivateCompany1 Finance Pmts only: StartDate=%s EndDate=%s (grid before: %s items)", got[0], got[1], before)
        page.click(f"#ctl00_ContentPlaceHolder1_ibtnSearch{n}")
        # Wait for the grid to reload and its item count to settle.
        deadline = time.time() + max(120, bs.step_timeout_ms / 1000)
        count = None
        stable = 0
        t0 = time.time()
        while time.time() < deadline:
            page.wait_for_timeout(2500)
            c = _grid_count(page, n)
            if c is None:
                continue
            changed_or_waited = (c != before) or (time.time() - t0 > 20)
            stable = stable + 1 if (c == count and changed_or_waited) else 0
            count = c
            if stable >= 2:  # same item count on 3 consecutive polls (~7.5s) = grid fully reloaded
                break
        if not count:
            raise DownloadError(f"Finance Pmts grid shows {count} items after filtering")
        got2 = (sd.input_value().strip(), ed.input_value().strip())
        if got2 != got:
            raise DownloadError(f"Finance Pmts dates changed after search: {got2}")
        log.info("PrivateCompany1 Finance Pmts only: grid shows %s items", count)

        row = _visible(page.locator(f"tr[id^='ctl00_ContentPlaceHolder1_rg{n}_ctl00__']"), bs.step_timeout_ms)
        row.click(button="right")
        menu = page.locator(f"#ctl00_ContentPlaceHolder1_rcm{n}_detached")
        _visible(menu.locator("span.rmText", has_text="Export Grid Data"), 10000).hover()
        _visible(menu.locator("span.rmText", has_text="CSV (Comma Delimited)"), 10000).click()
        frame = None
        dl_deadline = time.time() + 30
        while time.time() < dl_deadline and frame is None:
            page.wait_for_timeout(500)
            frame = next((f for f in page.frames if "exportgrid.aspx" in (f.url or "").lower()), None)
        if frame is None:
            raise DownloadError("Finance Pmts: Export Grid Data dialog did not open")
        fu = frame.url
        sm = re.search(r"StartDate=([\d/]+)", fu)
        em = re.search(r"EndDate=([\d/]+)", fu)
        if not sm or not em or _parse_mdY(sm.group(1)) != start or _parse_mdY(em.group(1)) != end:
            raise DownloadError(f"Finance Pmts export dialog has wrong window: {fu.split('?', 1)[-1][:120]}")
        btn = frame.locator("#btnExport_input")
        btn.wait_for(state="visible", timeout=bs.step_timeout_ms)
        t1 = time.time()
        with page.expect_download(timeout=bs.download_timeout_ms) as di:
            btn.click()
        dl = di.value
        name = dl.suggested_filename or ""
        if not re.match(r"(?i)FinancePmts.*\.csv$", name):
            name = f"FinancePmtsonly_<privatecompany1_ftp_user>_{datetime.now():%m%d%y_%H%M%S}.csv"
        dest = downloads / name
        _save_download(dl, dest)
        log.info("PrivateCompany1 Finance Pmts: downloaded %s (%s bytes) in %ss", dest.name, dest.stat().st_size, round(time.time() - t1, 1))
        return {"file": dest, "grid_count": count}

    return flow


def guard_finance(path: Path, cfg, bs: BrowserSettings, start: date, end: date, grid_count: int | None,
                  strict_window: bool = True) -> dict:
    st = csv_stats(path, "PaymentDate")
    lo = get_int(cfg, "privatecompany1", "finance_min_rows", 3000)
    hi = get_int(cfg, "privatecompany1", "finance_max_rows", 40000)
    problems: list[str] = []
    hdr = [h.strip() for h in st["header"]]
    if hdr[:16] != FIN_COLUMNS:
        problems.append(f"unexpected columns {hdr[:16]}")
    if st["rows"] <= 0:
        problems.append("0 data rows")
    if st["rows"] < lo:
        problems.append(f"{st['rows']} rows < min {lo}")
    if st["rows"] > hi:
        problems.append(f"{st['rows']} rows > max {hi}")
    if strict_window:
        if st["min"] and st["min"] < start:
            problems.append(f"PaymentDate {st['min']} is before window start {start}")
        if st["max"] and st["max"] > end:
            problems.append(f"PaymentDate {st['max']} is after window end {end}")
    elif st["max"] and st["max"] < end - timedelta(days=1):
        log.warning("Finance Pmts file is STALE: newest PaymentDate %s (today %s)", st["max"], end)
    if st["rows"] and st["bad_dates"] > st["rows"] * 0.01:
        problems.append(f"{st['bad_dates']} unparseable PaymentDate values")
    if grid_count and abs(st["rows"] - grid_count) > max(5, grid_count * 0.02):
        problems.append(f"CSV rows {st['rows']} differ from grid count {grid_count}")
    _drop_check("finance", st["rows"], bs.max_drop_pct, problems)
    log.info("FINANCE PMTS GUARD: %s rows (grid %s), PaymentDate %s..%s, window %s..%s",
             st["rows"], grid_count, st["min"], st["max"], start, end)
    if problems:
        bad = _reject(path)
        raise GuardError("FINANCE PMTS GUARD FAILED — not pasting: " + "; ".join(problems) + f" (file → {bad.name})")
    _save_history("finance", st["rows"], path)
    return {"rows": st["rows"], "payment_min": str(st["min"]), "payment_max": str(st["max"])}


def download_finance_pmts(cfg, downloads: Path) -> dict:
    t0 = time.time()
    downloads = Path(downloads)
    bs = browser_settings(cfg, downloads)
    start, end = finance_window(cfg)
    res = _run_modes("PrivateCompany1 Finance Pmts", "privatecompany1", bs, _finance_flow(cfg, bs, downloads, start, end))
    res.update(guard_finance(res["file"], cfg, bs, start, end, res.get("grid_count")))
    res.update({"kind": "finance", "start": _fmt_mdY(start), "end": _fmt_mdY(end), "seconds": round(time.time() - t0, 1)})
    return res


def ita_window(cfg, as_of: date | None = None) -> tuple[date, date]:
    """Inception Transaction Auth daily window: yesterday .. today (Owner 2026-10-14)."""
    end = as_of or date.today()
    return end - timedelta(days=get_int(cfg, "privatecompany1", "ita_window_days", 1)), end


def guard_finance_daily(path: Path, start: date, end: date, grid_count: int | None, cfg) -> dict:
    """Guard for the small yesterday..today Finance Pmts export (own row bounds + history key)."""
    st = csv_stats(path, "PaymentDate")
    lo = get_int(cfg, "privatecompany1", "ita_min_rows", 50)
    if end.weekday() == 0:  # Monday: window is Sunday..Monday, so fewer payments (11/16: 32-36 rows)
        lo = get_int(cfg, "privatecompany1", "ita_min_rows_monday", 20)
    hi = get_int(cfg, "privatecompany1", "ita_max_rows", 5000)
    problems: list[str] = []
    if [h.strip() for h in st["header"]][:16] != FIN_COLUMNS:
        problems.append(f"unexpected columns {st['header'][:16]}")
    if not lo <= st["rows"] <= hi:
        problems.append(f"{st['rows']} rows outside {lo}..{hi}")
    if st["min"] and st["min"] < start:
        problems.append(f"PaymentDate {st['min']} before window start {start}")
    if st["max"] and st["max"] > end:
        problems.append(f"PaymentDate {st['max']} after window end {end}")
    if st["bad_dates"]:
        problems.append(f"{st['bad_dates']} unparseable PaymentDate values")
    if grid_count and abs(st["rows"] - grid_count) > max(2, grid_count * 0.02):
        problems.append(f"CSV rows {st['rows']} differ from grid count {grid_count}")
    log.info("ITA FINANCE GUARD: %s rows (grid %s), PaymentDate %s..%s, window %s..%s",
             st["rows"], grid_count, st["min"], st["max"], start, end)
    if problems:
        bad = _reject(path)
        raise GuardError("ITA FINANCE GUARD FAILED - not pasting: " + "; ".join(problems) + f" (file {bad.name})")
    _save_history("ita", st["rows"], path)
    return {"rows": st["rows"], "payment_min": str(st["min"]), "payment_max": str(st["max"])}


def download_finance_daily(cfg, downloads: Path) -> dict:
    """Finance Pmts only for yesterday..today -> Inception Transaction Auth rolling update."""
    t0 = time.time()
    downloads = Path(downloads)
    bs = browser_settings(cfg, downloads)
    start, end = ita_window(cfg)
    res = _run_modes("PrivateCompany1 Finance Pmts (ITA daily)", "privatecompany1", bs, _finance_flow(cfg, bs, downloads, start, end))
    res.update(guard_finance_daily(res["file"], start, end, res.get("grid_count"), cfg))
    res.update({"kind": "ita", "start": _fmt_mdY(start), "end": _fmt_mdY(end), "seconds": round(time.time() - t0, 1)})
    return res


# ================================================================ Tagged Records (PrivateCompany1 TagDataLog) - 2026-10-31 (Owner)
# "Take off Autopay" customers must never be charged by the crons. Every full refresh pulls the TagDataLog report
# (tag "Take off Autopay", 1/1/<tag_start> .. today) so the Tagged Records tab - and the charge-list formulas that
# read it - are always current. Same bot-owned Playwright profile ("privatecompany1") as the other PrivateCompany1 pulls.
DEFAULT_TAGDATALOG_URL = "https://<tenant>.crm.privatecompany1.example.com/secure/reports/reportViewer.aspx?rptid=TagDataLog"
TAG_COLUMNS = ["Total Records", "Date Range", "Tag Name", "Customer Name", "State", "Phone1", "Phone2", "Email",
               "Tag Date", "Tagged By", "Policies", "Disposition", "Policy Number", "Description", "Effective Date",
               "Status", "Product Name", "Response Code", "Cancel Date"]


def tagged_window(cfg, as_of: date | None = None) -> tuple[date, date]:
    end = as_of or date.today()
    raw = (get(cfg, "privatecompany1", "tag_start_date") or "2026-01-01").strip()
    return datetime.strptime(raw, "%Y-%m-%d").date(), end


def _tag_prefix(cfg) -> str:
    return (get(cfg, "privatecompany1", "tag_name_prefix") or "Take off Autopay").strip()


def _tagged_flow(cfg, bs: BrowserSettings, downloads: Path, start: date, end: date):
    prefix = _tag_prefix(cfg).lower()

    def flow(page) -> dict:
        bodies: list = []

        def on_resp(r):
            try:
                if r.request.method == "POST" and r.url.endswith("/parameters"):
                    bodies.append(r.json())
            except Exception:  # noqa: BLE001
                pass

        page.on("response", on_resp)
        url = get(cfg, "privatecompany1", "tagdatalog_url") or DEFAULT_TAGDATALOG_URL
        _privatecompany1_open(page, cfg, bs, url)
        tag = None
        deadline = time.time() + max(60, bs.step_timeout_ms / 1000)
        while time.time() < deadline and tag is None:
            page.wait_for_timeout(1500)
            cands = []
            for b in list(bodies):
                if not isinstance(b, list):
                    continue
                for prm in b:
                    if isinstance(prm, dict) and (prm.get("id") == "tagIds" or prm.get("name") == "tagIds"):
                        for a in prm.get("availableValues") or []:
                            nm = str(a.get("name") or a.get("label") or "").strip()
                            if nm.lower().startswith(prefix):
                                cands.append((nm, a.get("value")))
            cands = list(dict.fromkeys(cands))
            if len(cands) > 1:
                raise DownloadError(f"TagDataLog: {len(cands)} tags start with '{_tag_prefix(cfg)}': {[c[0] for c in cands]}")
            if len(cands) == 1:
                tag = cands[0]
        if tag is None:
            raise DownloadError(f"TagDataLog: tag '{_tag_prefix(cfg)}' not found in the report's tag list")
        log.info("PrivateCompany1 TagDataLog: tag '%s' (id %s), window %s..%s", tag[0], tag[1], _fmt_mdY(start), _fmt_mdY(end))
        page.evaluate(
            """([t, s, e]) => { const v = jQuery('#ReportViewer1').data('telerik_ReportViewer'); const rs = v.reportSource();
                const p = Object.assign({}, rs.parameters);
                p.startDate = new Date(s[0], s[1] - 1, s[2]); p.endDate = new Date(e[0], e[1] - 1, e[2]); p.tagIds = [t];
                v.reportSource({report: rs.report, parameters: p}); }""",
            [tag[1], [start.year, start.month, start.day], [end.year, end.month, end.day]],
        )
        head = ""
        rdeadline = time.time() + 120
        want = f"{_fmt_mdY(start)} - {_fmt_mdY(end)}"
        while time.time() < rdeadline:
            page.wait_for_timeout(2500)
            try:
                head = page.evaluate("() => (document.querySelector('.trv-pages-area') || {innerText: ''}).innerText.slice(0, 400)")
            except Exception:  # noqa: BLE001
                head = ""
            if want in head.replace("\n", " "):
                break
        m = re.search(r"Total Records:\s*(\d+)", head or "")
        shown = int(m.group(1)) if m else None
        log.info("PrivateCompany1 TagDataLog: report shows %s records for %s", shown, want)
        t1 = time.time()
        with page.expect_download(timeout=bs.download_timeout_ms) as di:
            page.evaluate("(f) => jQuery('#ReportViewer1').data('telerik_ReportViewer').commands.export.exec(f)", "CSV")
        dest = downloads / f"TaggedRecords_TakeOffAutopay_{start:%Y%m%d}-{end:%Y%m%d}_{datetime.now():%Y%m%d_%H%M}.csv"
        _save_download(di.value, dest)
        log.info("PrivateCompany1 TagDataLog: downloaded %s (%s bytes) in %ss", dest.name, dest.stat().st_size, round(time.time() - t1, 1))
        return {"file": dest, "report_count": shown, "tag": tag[0]}

    return flow


def guard_tagged(path: Path, cfg, bs: BrowserSettings, start: date, end: date, report_count: int | None) -> dict:
    """The TagDataLog CSV must have the 19 known columns, only the autopay tag, the requested window, and a row count
    that matches the report's 'Total Records' (and no big drop vs the last good pull)."""
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        rows = [r for r in csv.reader(fh)]
    header = [h.strip() for h in (rows[0] if rows else [])]
    data = [r for r in rows[1:] if any(x.strip() for x in r)]
    problems: list[str] = []
    if header[:19] != TAG_COLUMNS:
        problems.append(f"unexpected columns {header[:19]}")
    if not data:
        problems.append("0 data rows")
    bad_tag = [r[2] for r in data if len(r) > 2 and not r[2].strip().lower().startswith(_tag_prefix(cfg).lower())]
    if bad_tag:
        problems.append(f"{len(bad_tag)} rows have another tag ({sorted(set(bad_tag))[:3]})")
    totals = {re.sub(r"[^0-9]", "", r[0]) for r in data if r}
    if len(totals) == 1 and totals != {""} and int(next(iter(totals))) != len(data):
        problems.append(f"'Total Records' says {next(iter(totals))} but the CSV has {len(data)} rows")
    if report_count is not None and report_count != len(data):
        problems.append(f"report shows {report_count} records but the CSV has {len(data)} rows")
    want = f"{_fmt_mdY(start)} - {_fmt_mdY(end)}"
    if data and want not in data[0][1]:
        problems.append(f"date range is '{data[0][1]}', expected {want}")
    no_pol = sum(1 for r in data if len(r) > 12 and not r[12].strip())
    _drop_check("tagged", len(data), get_int(cfg, "privatecompany1", "tagged_max_drop_pct", 25), problems)
    log.info("TAGGED RECORDS GUARD: %s rows (report %s), window %s, %s without a policy number",
             len(data), report_count, want, no_pol)
    if problems:
        bad = _reject(path)
        raise GuardError("TAGGED RECORDS GUARD FAILED - not pasting: " + "; ".join(problems) + f" (file {bad.name})")
    _save_history("tagged", len(data), path)
    return {"rows": len(data), "columns": len(header)}


def download_tagged_records(cfg, downloads: Path) -> dict:
    t0 = time.time()
    downloads = Path(downloads)
    bs = browser_settings(cfg, downloads)
    start, end = tagged_window(cfg)
    res = _run_modes("PrivateCompany1 TagDataLog", "privatecompany1", bs, _tagged_flow(cfg, bs, downloads, start, end))
    res.update(guard_tagged(res["file"], cfg, bs, start, end, res.get("report_count")))
    res.update({"kind": "tagged", "start": _fmt_mdY(start), "end": _fmt_mdY(end), "seconds": round(time.time() - t0, 1)})
    return res


# ================================================================ PrivateCompany4 BOB
DEFAULT_PRIVATECOMPANY4_LOGIN = "https://secure.privatecompany4.example.com/Account/Login"
PRIVATECOMPANY4_REQUIRED_COLUMNS = (
    "seller name",
    "admin code",
    "phone",
    "days past due",
    "payments made",
)


def _privatecompany4_creds(cfg) -> tuple[str, str]:
    try:
        creds = read_privatecompany4_creds(cfg)
    except Exception as exc:  # noqa: BLE001
        raise LoginError(str(exc)) from exc
    return creds["email"], creds["password"]


# 2026-12-01 (Grok, Owner OK): reCAPTCHA always keeps the bframe iframe in the page, parked hidden
# (visibility:hidden; opacity:0; top:-10000px) until a real puzzle is shown. bounding_box() alone
# still reported it full-size, so every login was wrongly stopped as "puzzle appeared".
# Count a puzzle only when the bframe is really on screen: no hidden/zero-opacity ancestor,
# rect inside the viewport, and bigger than 50x50.
_PRIVATECOMPANY4_BFRAME_ON_SCREEN_JS = """el => {
  const r = el.getBoundingClientRect();
  if (r.width <= 50 || r.height <= 50) return false;
  if (r.bottom <= 0 || r.right <= 0 || r.top >= window.innerHeight || r.left >= window.innerWidth) return false;
  for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
    const s = window.getComputedStyle(e);
    if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) === 0) return false;
  }
  return true;
}"""


def _privatecompany4_bframe_challenge_visible(page) -> bool:
    try:
        bf = page.locator("iframe[src*='recaptcha/api2/bframe']")
        for i in range(bf.count()):
            if bf.nth(i).evaluate(_PRIVATECOMPANY4_BFRAME_ON_SCREEN_JS):
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _privatecompany4_tick_captcha_once(page, step_timeout_ms: int) -> None:
    """Tick the 'I'm not a robot' reCAPTCHA checkbox once. Never loop on image challenges."""
    anchor_el = page.locator("iframe[src*='recaptcha/api2/anchor']").first
    anchor_el.wait_for(state="visible", timeout=step_timeout_ms)
    cb = page.frame_locator("iframe[src*='recaptcha/api2/anchor']").first.locator("#recaptcha-anchor")
    cb.wait_for(state="visible", timeout=step_timeout_ms)
    cb.click()
    # 2026-12-01: give Google time to answer (spins a few seconds, then ticks green on its own).
    deadline = time.time() + 30.0
    while time.time() < deadline:
        if _privatecompany4_bframe_challenge_visible(page):
            raise BlockedError(
                "PrivateCompany4: reCAPTCHA image/puzzle challenge appeared — manual verification required (stopping without retrying)"
            )
        try:
            if (cb.get_attribute("aria-checked") or "").lower() == "true":
                return
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(400)
    if _privatecompany4_bframe_challenge_visible(page):
        raise BlockedError(
            "PrivateCompany4: reCAPTCHA image/puzzle challenge appeared — manual verification required (stopping without retrying)"
        )
    raise BlockedError("PrivateCompany4: 'I'm not a robot' checkbox did not confirm — stopping without retrying")


def _privatecompany4_click_first(page, patterns: list[str], label: str, timeout_ms: int) -> None:
    for pat in patterns:
        rx = re.compile(pat, re.I)
        loc = page.locator("a, button, span.k-link, span, div[role='menuitem']").filter(has_text=rx).filter(visible=True)
        if loc.count():
            loc.first.scroll_into_view_if_needed(timeout=timeout_ms)
            loc.first.click(timeout=timeout_ms)
            return
    raise DownloadError(f"PrivateCompany4: could not find '{label}' menu/button on {page.url.split('?')[0]}")


def privatecompany4_profile_path(cfg) -> Path:
    raw = (get(cfg, "privatecompany4", "profile_dir") or ".privatecompany4_browser_profile").strip()
    p = Path(raw)
    return p if p.is_absolute() else (BOT_ROOT / p)


def _privatecompany4_tick_remember_me(page) -> None:
    rem = page.locator("#RememberMe")
    if rem.count() and rem.first.is_visible():
        try:
            if not rem.first.is_checked():
                rem.first.check()
        except Exception:  # noqa: BLE001
            rem.first.click()


def _privatecompany4_flow(cfg, bs: BrowserSettings, downloads: Path):
    def flow(page) -> dict:
        url = get(cfg, "privatecompany4", "login_url") or DEFAULT_PRIVATECOMPANY4_LOGIN
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        user_box = page.locator("#UserName")
        if user_box.count() and user_box.first.is_visible():
            email, pwd = _privatecompany4_creds(cfg)
            try:
                log.info("PrivateCompany4: signing in ([privatecompany4_login])")
                page.fill("#UserName", email)
                page.fill("#Password", pwd)
                _privatecompany4_tick_remember_me(page)
                _privatecompany4_tick_captcha_once(page, bs.step_timeout_ms)
                page.click("#kt_login_singin_form_submit_button")
                deadline = time.time() + 30
                while time.time() < deadline:
                    page.wait_for_timeout(800)
                    if "/account/login" not in page.url.lower():
                        break
                    if _privatecompany4_bframe_challenge_visible(page):
                        raise BlockedError("PrivateCompany4: reCAPTCHA challenge blocked login — stopping without retrying")
                if "/account/login" in page.url.lower():
                    errs = [
                        e.strip()
                        for e in page.locator(".validation-summary-errors, .alert-danger, .field-validation-error").all_inner_texts()
                        if e.strip()
                    ]
                    raise LoginError(f"PrivateCompany4 login failed ({'; '.join(errs) or 'still on login page'})")
            finally:
                del pwd
                del email

        page.wait_for_load_state("domcontentloaded")
        page.wait_for_timeout(1000)

        # Navigate: Reports > nonMTM Reports > RPT018 - Delinquent Account Report (/NonMTMReports/PastAccount)
        non_mtm_link = page.locator("a[href*='/NonMTMReports/PastAccount' i]")
        if non_mtm_link.count():
            try:
                _privatecompany4_click_first(page, [r"^\s*Reports\s*$"], "Reports", bs.step_timeout_ms)
                page.wait_for_timeout(400)
                non_mtm_grp = page.locator("span.k-link, a.k-link").filter(has_text=re.compile(r"non\s*MTM", re.I)).filter(visible=True)
                if non_mtm_grp.count():
                    non_mtm_grp.first.hover()
                    page.wait_for_timeout(400)
            except Exception:  # noqa: BLE001
                pass
            if non_mtm_link.first.is_visible():
                non_mtm_link.first.click(timeout=bs.step_timeout_ms)
            else:
                href = non_mtm_link.first.get_attribute("href") or "/NonMTMReports/PastAccount"
                target = href if href.startswith("http") else (url.split("/Account")[0].rstrip("/") + "/" + href.lstrip("/"))
                page.goto(target, wait_until="domcontentloaded")
        else:
            _privatecompany4_click_first(page, [r"^\s*Reports\s*$"], "Reports", bs.step_timeout_ms)
            page.wait_for_timeout(500)
            _privatecompany4_click_first(page, [r"non\s*MTM"], "nonMTM Reports", bs.step_timeout_ms)
            page.wait_for_timeout(500)
            _privatecompany4_click_first(
                page,
                [r"RPT018", r"Delinquent\s+Account\s+Reports?"],
                "RPT018 - Delinquent Account Report",
                bs.step_timeout_ms,
            )
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_timeout(1000)

        wait_ms = max(bs.step_timeout_ms, get_int(cfg, "privatecompany4", "report_wait_seconds", 180) * 1000)
        run_loc = page.locator("button, input[type='submit'], input[type='button'], a").filter(
            has_text=re.compile(r"Run\s+Report", re.I)
        ).filter(visible=True)
        if not run_loc.count():
            run_loc = page.locator("input[type='submit'][value*='Run' i], input[type='button'][value*='Run' i]").filter(visible=True)
        if not run_loc.count():
            raise DownloadError(f"PrivateCompany4: 'Run Report' button not found on {page.url.split('?')[0]}")

        dl = None
        try:
            with page.expect_download(timeout=15000) as di:
                run_loc.first.click()
            dl = di.value
        except Exception:
            pass

        if dl is None:
            dl_loc = page.locator(
                "input#btn[value*='Download' i], input[type='button'][value*='Download' i], "
                "input[type='submit'][value*='Download' i], input[type='button'][value*='Export' i]"
            ).filter(visible=True)
            if not dl_loc.count():
                dl_loc = page.locator("a, button, input[type='button'], input[type='submit']").filter(
                    has_text=re.compile(r"Download|Export|Excel|CSV", re.I)
                ).filter(visible=True)
            dl_loc.first.wait_for(state="visible", timeout=wait_ms)
            with page.expect_download(timeout=bs.download_timeout_ms) as di:
                dl_loc.first.click()
            dl = di.value

        ext = Path(dl.suggested_filename or "").suffix.lower()
        if ext not in (".xlsx", ".xls", ".csv"):
            ext = ".xlsx"
        dest = downloads / f"PrivateCompany4_BOB_{_stamp()}{ext}"
        _save_download(dl, dest)
        log.info("PrivateCompany4: downloaded %s (%s bytes)", dest.name, dest.stat().st_size)
        return {"file": dest}

    return flow


def _privatecompany4_file_stats(path: Path) -> tuple[list[str], int]:
    ext = path.suffix.lower()
    if ext == ".csv":
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
            r = csv.reader(fh)
            hdr = [h.strip() for h in next(r, [])]
            rows = sum(1 for row in r if any(str(x).strip() for x in row))
        return hdr, rows
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        first = next(it, None) or ()
        hdr = [str(v).strip() if v is not None else "" for v in first]
        rows = sum(1 for row in it if row and any(v is not None and str(v).strip() != "" for v in row))
        return hdr, rows
    finally:
        wb.close()


def guard_privatecompany4(path: Path, cfg, bs: BrowserSettings) -> dict:
    hdr, data = _privatecompany4_file_stats(path)
    low = {h.strip().lower() for h in hdr if h and h.strip()}
    lo = get_int(cfg, "privatecompany4", "min_rows", 20)
    hi = get_int(cfg, "privatecompany4", "max_rows", 20000)
    problems: list[str] = []
    missing = [req for req in PRIVATECOMPANY4_REQUIRED_COLUMNS if req not in low]
    if missing:
        problems.append(f"missing expected column(s) {missing} (got {hdr[:8]})")
    if data <= 0:
        problems.append("0 data rows")
    if data < lo:
        problems.append(f"{data} rows < min {lo}")
    if data > hi:
        problems.append(f"{data} rows > max {hi}")
    _drop_check("privatecompany4", data, bs.max_drop_pct, problems)
    log.info("PRIVATECOMPANY4 GUARD: %s data rows, %s columns (min %s, max %s)", data, len(hdr), lo, hi)
    if problems:
        bad = _reject(path)
        raise GuardError("PRIVATECOMPANY4 GUARD FAILED — not pasting: " + "; ".join(problems) + f" (file -> {bad.name})")
    _save_history("privatecompany4", data, path)
    return {"rows": data, "columns": len(hdr), "headers": hdr}


# 2026-12-01 (Grok, Owner OK): Google gives the bot's Playwright Chromium an image puzzle at PrivateCompany4 login.
# A separate browser that passes the plain tick downloads RPT018 each morning and drops it here.
# If today's drop is there, use it instead of logging in; otherwise log in exactly as before.
# 2026-12-01 9:44 (Owner OK): the drop lives in the PC2 Workbook share on Owner's PC so Ops Lead's PC (5:05 chain)
# reads the same folder. UNC first; the local path is the fallback (on Owner's PC if the share is not reachable).
# The Scripted Bots installer leaves the UNC alone and turns the local path into the same UNC on other PCs.
PRIVATECOMPANY4_DROP_DIR_SHARE = r"\\HUB-PC\PC2Workbook\PrivateCompany4 drop"
PRIVATECOMPANY4_DROP_DIR_LOCAL = r"C:\PC2 Workbook\PrivateCompany4 drop"


def _privatecompany4_drop_dir(cfg) -> Path:
    override = get(cfg, "privatecompany4", "drop_dir")
    if override:
        return Path(override)
    share = Path(PRIVATECOMPANY4_DROP_DIR_SHARE)
    try:
        if share.is_dir():
            return share
    except OSError:
        pass
    log.info("PrivateCompany4: share drop folder %s not reachable - using %s", share, PRIVATECOMPANY4_DROP_DIR_LOCAL)
    return Path(PRIVATECOMPANY4_DROP_DIR_LOCAL)


def _privatecompany4_pick_today(folder: Path, label: str):
    """Newest RPT018_*.csv in folder if it is from today and has >1 data row, else None (reason logged)."""
    try:
        cands = sorted(folder.glob("RPT018_*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        cands = []
    if not cands:
        log.info("PrivateCompany4: no %s RPT018_*.csv in %s", label, folder)
        return None
    src = cands[0]
    if datetime.fromtimestamp(src.stat().st_mtime).date() != date.today():
        log.info("PrivateCompany4: newest %s report %s is not from today", label, src.name)
        return None
    try:
        _, rows = _privatecompany4_file_stats(src)
    except Exception as exc:  # noqa: BLE001
        log.warning("PrivateCompany4: %s report %s unreadable (%s)", label, src.name, exc)
        return None
    if rows <= 1:
        log.info("PrivateCompany4: %s report %s has %s data row(s)", label, src.name, rows)
        return None
    return src, rows


def _privatecompany4_take_drop(cfg, downloads: Path):
    """Returns (src, dest, move_after) or None (then log in as before).
    2026-12-01 (Owner OK 9:41): later refreshes the same day reuse today's file from used\\."""
    drop = _privatecompany4_drop_dir(cfg)
    hit = _privatecompany4_pick_today(drop, "dropped")
    move_after = True
    if hit:
        msg = "PrivateCompany4: using dropped report %s (%s rows)"
    else:
        hit = _privatecompany4_pick_today(drop / "used", "used")
        move_after = False
        msg = "PrivateCompany4: reusing today's dropped report %s (%s rows)"
    if not hit:
        log.info("PrivateCompany4: no usable dropped report for today - logging in")
        return None
    src, rows = hit
    downloads.mkdir(parents=True, exist_ok=True)
    dest = downloads / f"PrivateCompany4_BOB_{_stamp()}.csv"
    shutil.copy2(src, dest)
    log.info(msg, src.name, rows)
    return src, dest, move_after


def _privatecompany4_mark_drop_used(src: Path) -> None:
    used = src.parent / "used"
    try:
        used.mkdir(parents=True, exist_ok=True)
        target = used / src.name
        if target.exists():
            target = used / f"{src.stem}_{_stamp()}{src.suffix}"
        shutil.move(str(src), str(target))
        log.info("PrivateCompany4: moved dropped report to %s", target)
    except OSError as exc:
        log.warning("PrivateCompany4: could not move dropped report %s to used\\ (%s)", src.name, exc)


def download_privatecompany4_bob(cfg, downloads: Path) -> dict:
    t0 = time.time()
    downloads = Path(downloads)
    prof_path = privatecompany4_profile_path(cfg)
    bs = replace(
        browser_settings(cfg, downloads),
        headless=False,
        headed_retry=False,
        network_retries=0,
        profile_root=prof_path.parent,
    )
    dropped = _privatecompany4_take_drop(cfg, downloads)
    if dropped:
        src, dest, move_after = dropped
        res = {"file": dest, "mode": "drop" if move_after else "drop_reuse", "dropped_from": str(src)}
        res.update(guard_privatecompany4(res["file"], cfg, bs))
        res.update({"kind": "privatecompany4", "seconds": round(time.time() - t0, 1)})
        if move_after:
            _privatecompany4_mark_drop_used(src)
        return res
    res = _run_modes("PrivateCompany4 Delinquent Account Report", prof_path.name, bs, _privatecompany4_flow(cfg, bs, downloads))
    res.update(guard_privatecompany4(res["file"], cfg, bs))
    res.update({"kind": "privatecompany4", "seconds": round(time.time() - t0, 1)})
    return res


DOWNLOADERS = {
    "privatecompany3": download_privatecompany3,
    "inception": download_master_saleslog,
    "privatecompany8": download_finance_pmts,
    "ita": download_finance_daily,
    "tagged": download_tagged_records,
    "privatecompany4": download_privatecompany4_bob,
}
