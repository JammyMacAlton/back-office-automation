"""
Clark Kent — Command Center adapter.

Full Quote ID pipeline (CK-2 finance → CK-4 remove → CK-3 card → CK-5 schedule).
Run_FinanceProgram / Run_RemoveUnprocessedPayments / Run_CCUpdate / Run_SchedulePayments
toggle each step (blank=Y). Legacy RunRem, RunCard, Term columns still read on old files.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

_BOT_ROOT = Path(__file__).resolve().parent
_SOURCE = _BOT_ROOT / "source"
_HUB_ROOT = _BOT_ROOT.parent.parent
if str(_HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(_HUB_ROOT))

from command_center.framework_bot_adapter import FrameworkBotAdapter, _job_bool  # noqa: E402

BOT_ID = "remove-processed-payments-bot"
WORKER_MAX = 16
HEADLESS_STAGGER_SECONDS = 0.2


def worker_cap_for_job(job: dict) -> int:
    """Clark Kent slider/start accept 12–16 workers (24+ overloaded PrivateCompany1)."""
    return WORKER_MAX


ANALYSIS_WORKER_CAP = 4
# PrivateCompany7 14-day report can take several minutes before the first CRM row completes.
ANALYSIS_PROGRESS_STALL_SEC = 900.0
# Normal runs: a cold-start quote (fresh Chrome + PrivateCompany1 login) takes ~95-120 s before its first
# result. The framework default (90 s) declared the job stalled and finished after 0-4 rows
# (runs 20261012_133216, 20261013_141416); the immediate rerun worked only because Chrome was warm.
PROGRESS_STALL_SEC = 600.0

_logger = logging.getLogger(__name__)


def _run_analysis_job(st: dict) -> bool:
    """True when Analysis Mode is on (manifest toggle or job dict)."""
    return _job_bool(st, "run_analysis", False) or _job_bool(
        (st.get("worker_extras") or {}),
        "run_analysis",
        False,
    )


def _run_note_scrape_job(st: dict) -> bool:
    return _job_bool(st, "run_note_scrape", False) or _job_bool(
        (st.get("worker_extras") or {}),
        "run_note_scrape",
        False,
    )


def _notes_export_dir(job_or_st: dict) -> Path:
    """Notes CSV always lives next to the input file the operator picked."""
    csv_path = Path(job_or_st["csv_path"])
    return csv_path.parent


def _notes_export_paths(job_or_st: dict) -> tuple[Path, Path]:
    stem = Path(job_or_st["csv_path"]).stem or "notes"
    parent = _notes_export_dir(job_or_st)
    return (
        parent / f"{stem}_NOTES.csv",
        parent / f"{stem}_NOTES_MANIFEST.csv",
    )


def _notes_since_job(job: dict) -> str:
    raw = job.get("notes_since")
    if raw is None:
        extras = job.get("worker_extras") or {}
        raw = extras.get("notes_since")
    return str(raw or "").strip()


class ClarkKentAdapter(FrameworkBotAdapter):
    """Prefer Excel template (Input + auto Rules) for Command Center."""

    def ensure_input_template(self) -> str:
        path, warning = self._core.ensure_input_templates(self._root)
        self._template_warning = warning
        return str(path)

    def _worker_cap(self, job: dict) -> int:
        return worker_cap_for_job(job)

    def _apply_ram_fleet_cap(self, job: dict) -> bool:
        return False

    def _stagger_seconds(self, job: dict) -> float:
        return HEADLESS_STAGGER_SECONDS

    def _extra_worker_kwargs(self, job: dict) -> dict:
        scrape = _job_bool(job, "run_note_scrape", False)
        out: dict = {
            "run_note_scrape": scrape,
            "run_analysis": _job_bool(job, "run_analysis", False),
            "notes_since": _notes_since_job(job),
        }
        if scrape and job.get("csv_path"):
            notes_path, manifest_path = _notes_export_paths(job)
            out["notes_export_path"] = str(notes_path)
            out["notes_manifest_export_path"] = str(manifest_path)
        return out

    def _remember_note_scrape_flag(self, job: dict, job_id: str) -> None:
        st = self._jobs.get(job_id)
        if st is not None:
            st["run_note_scrape"] = _job_bool(job, "run_note_scrape", False)
            st["run_analysis"] = _job_bool(job, "run_analysis", False)
            st["progress_stall_after_sec"] = (
                ANALYSIS_PROGRESS_STALL_SEC if st["run_analysis"] else PROGRESS_STALL_SEC
            )
            extras = self._extra_worker_kwargs(job)
            st["notes_since"] = extras.get("notes_since") or ""
            st["notes_export_path"] = extras.get("notes_export_path") or ""
            st["notes_manifest_export_path"] = extras.get("notes_manifest_export_path") or ""

    def _prefetch_analysis_privatecompany7(
        self,
        runs_dir: Path,
        config_path: str,
        items: list,
        *,
        headless: bool,
    ) -> None:
        """One headed PrivateCompany7 fetch in the hub process — workers reuse cache + open PrivateCompany1."""
        src = self._source
        if str(src) not in sys.path:
            sys.path.insert(0, str(src))
        from ck_a_privatecompany7 import ensure_privatecompany7_recording_cache, seed_privatecompany7_report_range_from_rows

        seed_privatecompany7_report_range_from_rows(runs_dir, items)
        _logger.info(
            "CK-A-11 Analysis — prefetching PrivateCompany7 recordings (headed) before CRM workers"
        )
        ensure_privatecompany7_recording_cache(
            runs_dir,
            config_path,
            headless=headless,
            worker_id=0,
        )

    def _before_workers_spawn(
        self,
        job: dict,
        runs_dir: Path,
        config_path: str,
        items: list,
    ) -> None:
        if not _job_bool(job, "run_analysis", False):
            return
        headless = bool(job.get("headless", False))
        try:
            self._prefetch_analysis_privatecompany7(
                runs_dir,
                config_path,
                items,
                headless=headless,
            )
            job["privatecompany7_prefetched"] = True
        except Exception as exc:
            _logger.warning("CK-A-11 Analysis PrivateCompany7 prefetch failed: %s", exc)
            job["privatecompany7_prefetched"] = False

    def _clamp_workers_for_analysis(self, job: dict) -> None:
        """Analysis Mode remains browser-heavy despite removing Smarty's browser.

        Eight concurrent workers caused every Contact navigation to be intercepted
        in a production run, silently preventing email and recording checks.
        """
        if not _job_bool(job, "run_analysis", False):
            return
        try:
            requested = int(job.get("worker_count", ANALYSIS_WORKER_CAP))
        except (TypeError, ValueError):
            return
        if requested > ANALYSIS_WORKER_CAP:
            job["worker_count"] = ANALYSIS_WORKER_CAP

    def _prepare_job_mode_flags(self, job: dict) -> None:
        """Stamp mode flags on the job before FrameworkBotAdapter builds run state."""
        job["run_analysis"] = _job_bool(job, "run_analysis", False)
        job["run_note_scrape"] = _job_bool(job, "run_note_scrape", False)
        job["progress_stall_after_sec"] = (
            ANALYSIS_PROGRESS_STALL_SEC if job["run_analysis"] else PROGRESS_STALL_SEC
        )

    def _start_manual(self, job: dict, event_queue) -> str:
        self._clamp_workers_for_analysis(job)
        self._prepare_job_mode_flags(job)
        job_id = super()._start_manual(job, event_queue)
        self._remember_note_scrape_flag(job, job_id)
        return job_id

    def _start_ram_efficiency(self, job: dict, event_queue) -> str:
        self._clamp_workers_for_analysis(job)
        self._prepare_job_mode_flags(job)
        job_id = super()._start_ram_efficiency(job, event_queue)
        self._remember_note_scrape_flag(job, job_id)
        return job_id

    def _write_results_export_options(self, st: dict) -> dict:
        if _run_note_scrape_job(st):
            return {"skip_simplified_xlsx": True, "write_simplified_csv": True}
        if _run_analysis_job(st):
            # Analysis Mode already produces the COMPLETE CSV plus the living
            # workbook (see _export_analysis_workbook below). The per-run
            # _RESULTS.xlsx is a redundant superset of the same run.
            return {"skip_simplified_xlsx": True}
        return {}

    def _format_result_for_ui(self, result: dict) -> dict:
        return self._core.format_live_result_row(result)

    def _finalize_note_scrape_progress(
        self,
        st: dict,
        notes_csv: str,
        manifest_csv: str,
        emit,
    ) -> None:
        """Merge finished run into Notes Scrub master + next Part file (8.31 campaign)."""
        try:
            bot_dir = Path(__file__).resolve().parent
            if str(bot_dir) not in sys.path:
                sys.path.insert(0, str(bot_dir))
            from note_scrape_progress import finalize_note_scrape_run

            result = finalize_note_scrape_run(
                st["csv_path"],
                notes_csv,
                manifest_csv or None,
                runs_dir=st.get("runs_dir"),
            )
            if result.get("skipped"):
                return
            next_part = result.get("next_part_number")
            next_csv = result.get("next_part_csv") or ""
            emit(
                {
                    "type": "log",
                    "message": (
                        f"Notes Scrub updated — {result.get('done_total', 0)} done, "
                        f"{result.get('remaining_total', 0)} remaining, "
                        f"{result.get('notes_total', 0)} note rows in master"
                        + (
                            f"; next: Part {next_part} ({Path(next_csv).name})"
                            if next_csv and next_part
                            else ""
                        )
                    ),
                }
            )
        except Exception as exc:  # noqa: BLE001 — reporting must not break the run
            emit(
                {
                    "type": "log",
                    "message": (
                        f"Notes Scrub progress update failed ({type(exc).__name__}: {exc}) "
                        "— notes export for this run is still on disk."
                    ),
                }
            )

    def _rehydrate_analysis_results_if_needed(self, st: dict, emit) -> None:
        if not _run_analysis_job(st):
            return
        runs_dir = st.get("runs_dir")
        if not runs_dir:
            return
        if str(_SOURCE) not in sys.path:
            sys.path.insert(0, str(_SOURCE))
        from analysis_run_merge import count_completed_quotes, rehydrate_results_from_disk

        disk_done = count_completed_quotes(runs_dir)
        mem_count = len(st.get("results") or [])
        if disk_done <= mem_count:
            return
        try:
            merged = rehydrate_results_from_disk(runs_dir, st.get("csv_path"))
        except Exception as exc:  # noqa: BLE001
            emit(
                {
                    "type": "log",
                    "message": f"Analysis disk rehydrate failed ({type(exc).__name__}: {exc})",
                }
            )
            return
        if not merged:
            return
        st["results"] = merged
        emit(
            {
                "type": "log",
                "message": (
                    f"Recovered {len(merged)} analysis result(s) from worker CSVs on disk "
                    f"(event queue had {mem_count})."
                ),
            }
        )

    def _export_analysis_workbook(self, st: dict, emit) -> None:
        """Merge this Analysis Mode run into the living agent workbook.

        Reporting only — it must never fail the run or endanger the COMPLETE
        CSV that has already been written, so every failure is logged and
        swallowed.
        """
        try:
            import sys

            bot_dir = Path(__file__).resolve().parent
            if str(bot_dir) not in sys.path:
                sys.path.insert(0, str(bot_dir))
            from _export_ck_a_results_to_excel import export_analysis_run

            # Built from the COMPLETE CSV this run just wrote, so the sheet
            # mirrors it exactly and no payment_core import is needed (eight
            # bots ship that module name and share one sys.modules).
            complete = Path(st["output_dir"]) / st["output_filename"]
            if not complete.is_file():
                return
            source = Path(st.get("csv_path") or "").name or "analysis run"
            path, stats = export_analysis_run(complete, source=source)
            emit(
                {
                    "type": "log",
                    "message": (
                        f"Analysis report updated — {stats.get('new_this_run', 0)} new "
                        f"quote(s), {stats.get('total_rows', 0)} total across "
                        f"{stats.get('agents', 0)} agent(s): {path}"
                    ),
                }
            )
        except Exception as exc:  # noqa: BLE001 - reporting must not break the run
            emit(
                {
                    "type": "log",
                    "message": (
                        f"Analysis report update failed ({type(exc).__name__}: {exc}) "
                        "— the COMPLETE CSV for this run is unaffected."
                    ),
                }
            )


    def _ensure_privatecompany7_and_apply_for_findings(self, st: dict, emit) -> bool:
        """Finish-time headed PrivateCompany7 ensure + apply. True only when cache succeeded.

        Prefetch may already have filled a good cache ? reuse it. Exhausted-error
        or skipped caches are forced to refetch once; if that still fails, run
        headed 14-day recover then apply. COMPLETE write is unaffected by callers;
        this only gates SDIR Findings email readiness.
        """
        if not _run_analysis_job(st):
            return True
        runs_dir = st.get("runs_dir")
        if not runs_dir:
            emit(
                {
                    "type": "log",
                    "message": (
                        "S.D.I.R Findings held ? no runs_dir for PrivateCompany7 recording cache."
                    ),
                }
            )
            return False
        src = self._source
        if str(src) not in sys.path:
            sys.path.insert(0, str(src))
        from ck_a_recording import apply_recording_cache_to_results
        from ck_a_privatecompany7 import (
            cache_path_for_runs_dir,
            ensure_privatecompany7_recording_cache,
            load_recording_cache,
            run_headed_privatecompany7_recover,
            privatecompany7_cache_succeeded,
        )

        runs_path = Path(runs_dir)
        cache_file = cache_path_for_runs_dir(runs_path)
        cfg_candidates = []
        if st.get("config_path"):
            cfg_candidates.append(Path(str(st.get("config_path"))))
        cfg_candidates.extend([src / "Config.txt", _BOT_ROOT / "Config.txt"])
        config_path = str(next((p for p in cfg_candidates if p.is_file()), cfg_candidates[0]))

        headless = bool(st.get("headless", False))
        already_ok = privatecompany7_cache_succeeded(cache_file)
        if already_ok:
            emit(
                {
                    "type": "log",
                    "message": (
                        "CK-A-11 Analysis ? PrivateCompany7 recording cache OK "
                        "(prefetch or prior fetch); applying to results before SDIR."
                    ),
                }
            )
        else:
            emit(
                {
                    "type": "log",
                    "message": (
                        "CK-A-11 Analysis ? PrivateCompany7 cache missing/failed; "
                        "finish-time headed ensure before SDIR Findings email."
                    ),
                }
            )
            try:
                ensure_privatecompany7_recording_cache(
                    runs_path,
                    config_path,
                    headless=headless,
                    worker_id=0,
                    force=True,
                )
            except Exception as exc:  # noqa: BLE001 ? gate send, do not fail COMPLETE
                _logger.warning(
                    "CK-A-11 Analysis finish-time PrivateCompany7 ensure failed: %s", exc
                )
                emit(
                    {
                        "type": "log",
                        "message": (
                            f"S.D.I.R Findings held ? PrivateCompany7 ensure failed "
                            f"({type(exc).__name__}: {exc})."
                        ),
                    }
                )
                return False

        if not privatecompany7_cache_succeeded(cache_file):
            emit(
                {
                    "type": "log",
                    "message": (
                        "CK-A-11 Analysis ? finish-time PrivateCompany7 ensure still failed; "
                        "starting auto headed 14-day PrivateCompany7 recover before SDIR."
                    ),
                }
            )
            try:
                recovered = run_headed_privatecompany7_recover(runs_path, config_path)
            except Exception as exc:  # noqa: BLE001 ? gate send, do not fail COMPLETE
                _logger.warning(
                    "CK-A-11 Analysis headed PrivateCompany7 recover failed: %s", exc
                )
                emit(
                    {
                        "type": "log",
                        "message": (
                            f"S.D.I.R Findings held ? PrivateCompany7 recover failed "
                            f"({type(exc).__name__}: {exc})."
                        ),
                    }
                )
                return False
            if not recovered or not privatecompany7_cache_succeeded(cache_file):
                emit(
                    {
                        "type": "log",
                        "message": (
                            "S.D.I.R Findings held ? PrivateCompany7 recordings did not succeed "
                            "after ensure+recover (failed/timeout/skipped). "
                            "COMPLETE file still written."
                        ),
                    }
                )
                return False
            emit(
                {
                    "type": "log",
                    "message": (
                        "CK-A-11 Analysis ? headed 14-day PrivateCompany7 recover succeeded; "
                        "applying cache to results before SDIR."
                    ),
                }
            )

        cache = load_recording_cache(cache_file)
        try:
            n = apply_recording_cache_to_results(st.get("results") or [], cache)
        except Exception as exc:  # noqa: BLE001
            _logger.warning("CK-A-11 apply recordings to results failed: %s", exc)
            emit(
                {
                    "type": "log",
                    "message": (
                        f"S.D.I.R Findings held ? recording apply failed "
                        f"({type(exc).__name__}: {exc})."
                    ),
                }
            )
            return False
        emit(
            {
                "type": "log",
                "message": (
                    f"CK-A-11 Analysis ? recordings applied to {n} result row(s); "
                    "SDIR Findings email may send."
                ),
            }
        )
        return True

    def _finish(self, st: dict, emit) -> None:
        notes_csv = ""
        manifest_csv = ""
        note_rows = 0
        policies = 0

        if _run_note_scrape_job(st):
            finalize = getattr(self._core, "finalize_history_notes_export", None)
            if callable(finalize):
                try:
                    csv_path = Path(st["csv_path"])
                    notes_dir = _notes_export_dir(st)
                    info = finalize(
                        st["runs_dir"],
                        notes_dir,
                        csv_path.stem,
                    )
                    notes_csv = str(info.get("notes_csv") or "")
                    manifest_csv = str(info.get("manifest_csv") or "")
                    note_rows = int(info.get("note_rows") or 0)
                    policies = int(info.get("policies") or 0)
                    st["notes_export_csv"] = notes_csv
                    st["notes_manifest_csv"] = manifest_csv
                    emit(
                        {
                            "type": "log",
                            "message": (
                                f"History note scrape export — {note_rows} note row(s) "
                                f"from {policies} quote(s)"
                                + (
                                    f"; {Path(notes_csv).name}"
                                    if notes_csv
                                    else ""
                                )
                                + (
                                    f"; manifest {Path(manifest_csv).name}"
                                    if manifest_csv
                                    else ""
                                )
                            ),
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    emit(
                        {
                            "type": "log",
                            "message": f"History note scrape export failed: {exc}",
                        }
                    )

        notes_path, manifest_path = _notes_export_paths(st)
        if not notes_csv and notes_path.is_file():
            notes_csv = str(notes_path)
        if not manifest_csv and manifest_path.is_file():
            manifest_csv = str(manifest_path)

        if _run_note_scrape_job(st) and notes_csv:
            def emit_with_notes(event: dict) -> None:
                if event.get("type") == "done":
                    complete_path = event.get("output_path") or ""
                    stem = Path(st["csv_path"]).stem
                    out_dir = Path(st["output_dir"])
                    results_csv = out_dir / f"{stem}_RESULTS.csv"
                    output_paths: dict[str, str] = {"notes_scrape": notes_csv}
                    if manifest_csv:
                        output_paths["notes_manifest"] = manifest_csv
                    if complete_path:
                        output_paths["results"] = complete_path
                    if results_csv.is_file():
                        output_paths["results_simple"] = str(results_csv)
                    event["output_path"] = notes_csv
                    event["output_paths"] = output_paths
                    stopped = bool(event.get("stopped"))
                    msg = event.get("message") or ""
                    if stopped and notes_csv and Path(notes_csv).name not in msg:
                        event["message"] = (
                            msg + f" Partial notes export: {Path(notes_csv).name}"
                        )
                emit(event)

            super()._finish(st, emit_with_notes)
            try:
                from command_center.shared_results import mirror_run

                complete = Path(st["output_dir"]) / st["output_filename"]
                extras = [p for p in (notes_csv, manifest_csv) if p and Path(p).is_file()]
                if complete.is_file() and extras:
                    mirror_run(
                        complete,
                        self.name,
                        runs_dir=st.get("runs_dir"),
                        extra=extras,
                    )
            except Exception:
                pass
            self._finalize_note_scrape_progress(st, notes_csv, manifest_csv, emit)
            return

        self._rehydrate_analysis_results_if_needed(st, emit)
        sdir_hold_reason = ""
        if _run_analysis_job(st):
            privatecompany7_ok = self._ensure_privatecompany7_and_apply_for_findings(st, emit)
            st["privatecompany7_recordings_ok"] = bool(privatecompany7_ok)
            if not privatecompany7_ok:
                # COMPLETE still writes in super._finish; only SDIR is held.
                sdir_hold_reason = "findings held: privatecompany7 failed"
                st["send_email"] = False
                st["_sdir_findings_held"] = sdir_hold_reason
        restore_sales_log = self._use_input_sales_log_slice(st, emit)
        try:
            self._finish_with_sales_log(st, emit, sdir_hold_reason)
        finally:
            if restore_sales_log:
                import os

                os.environ.pop("SDIR_SALES_LOG", None)

    def _use_input_sales_log_slice(self, st: dict, emit) -> bool:
        """2026-11-04 (Owner): a one-off Analysis batch whose input sheet already has the sales-log columns
        (AgentCode / AssignedTo / SalesRepManager) gets its SDIR_SALES_LOG slice built from that ORIGINAL
        sheet, so agent codes and teams come from the sheet (Sales Rep Manager first). Never replaces a
        slice that was handed in (the daily S.D.I.R always hands one in). True = env set here, pop after."""
        import os

        if not _run_analysis_job(st) or os.environ.get("SDIR_SALES_LOG"):
            return False
        try:
            if str(_BOT_ROOT) not in sys.path:
                sys.path.insert(0, str(_BOT_ROOT))
            from sdir_sales_log_slice import build_slice_from_input, slice_path_for

            src = Path(st.get("csv_path") or "")
            out_dir = Path(st.get("output_dir") or src.parent)
            if not src.is_file():
                return False
            log = lambda m: emit({"type": "log", "message": m})  # noqa: E731
            path = build_slice_from_input(src, slice_path_for(out_dir, src), log=log)
            if not path:
                return False
            st["sdir_sales_log_slice"] = str(path)
            os.environ["SDIR_SALES_LOG"] = str(path)
            return True
        except Exception as exc:  # noqa: BLE001 - teams fall back; never fail the run
            emit({"type": "log", "message": f"S.D.I.R slice from input skipped: {type(exc).__name__}: {exc}"})
            return False

    def _finish_with_sales_log(self, st: dict, emit, sdir_hold_reason: str) -> None:
        super()._finish(st, emit)
        if sdir_hold_reason:
            try:
                from command_center.email_report import write_email_sidecar

                out_dir = Path(st.get("output_dir") or "")
                if out_dir.is_dir():
                    write_email_sidecar(out_dir, sdir_hold_reason)
                runs_dir = st.get("runs_dir")
                if runs_dir and Path(runs_dir).is_dir() and Path(runs_dir) != out_dir:
                    write_email_sidecar(Path(runs_dir), sdir_hold_reason)
                emit(
                    {
                        "type": "log",
                        "message": (
                            "S.D.I.R Findings email not sent ? "
                            f"{sdir_hold_reason} (sidecar written)."
                        ),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                emit(
                    {
                        "type": "log",
                        "message": (
                            f"Could not write findings-held sidecar: {exc}"
                        ),
                    }
                )
        if _run_analysis_job(st):
            self._export_analysis_workbook(st, emit)


def _ck5_term_label(outcome: str) -> str:
    text = str(outcome or "")
    if not text.lower().startswith("done"):
        return ""
    label = text.replace("done — ", "", 1).replace("done - ", "", 1).strip()
    return label or "scheduled"


def _schedule_stats(results: list) -> tuple[int, int, dict[str, int]]:
    scheduled = 0
    skipped = 0
    by_term: dict[str, int] = {}
    for row in results:
        ck5 = str(row.get("ck5_outcome") or "")
        lower = ck5.lower()
        if lower.startswith("done"):
            scheduled += 1
            term = _ck5_term_label(ck5)
            by_term[term] = by_term.get(term, 0) + 1
        elif lower.startswith("skipped"):
            skipped += 1
    return scheduled, skipped, by_term


def _recording_unchecked_count(results: list[dict]) -> int:
    count = 0
    for row in results:
        result = str(row.get("Recording_Result") or "").strip().lower()
        check = str(
            row.get("Recording_Check") or row.get("Recording Check") or ""
        ).strip().lower()
        if result == "unknown" or "recording check unavailable" in check:
            count += 1
        elif not result and not check:
            count += 1
    return count


def _schedule_terms_detail(by_term: dict[str, int]) -> str:
    if not by_term:
        return "—"
    parts = [
        f"{term} ×{count}"
        for term, count in sorted(by_term.items(), key=lambda item: (-item[1], item[0]))
    ]
    return ", ".join(parts)


def _note_scrape_stats(results: list) -> tuple[int, int]:
    note_rows = 0
    errors = 0
    for row in results:
        try:
            note_rows += int(row.get("NoteCount") or 0)
        except (TypeError, ValueError):
            pass
        status = str(row.get("status") or "").lower()
        if status in ("error", "failure", "failed"):
            errors += 1
    return note_rows, errors


def _count_file_lines(path: Path | str | None) -> int:
    if not path:
        return 0
    p = Path(path)
    try:
        if not p.is_file():
            return 0
        n = 0
        with p.open(encoding="utf-8-sig", errors="replace") as handle:
            for n, _ in enumerate(handle, 1):
                pass
        return n
    except OSError:
        return 0


def _analysis_live_completed(st: dict) -> int:
    """Prefer completed_quote_ids.txt when the UI event queue lags (CK-A, QoL-N41)."""
    completed = int(st.get("queue_items_completed") or len(st.get("results") or []))
    runs_dir = st.get("runs_dir")
    if not runs_dir:
        return completed
    if str(_SOURCE) not in sys.path:
        sys.path.insert(0, str(_SOURCE))
    try:
        from analysis_run_merge import count_completed_quotes

        disk_done = count_completed_quotes(runs_dir)
        if disk_done:
            completed = max(completed, disk_done)
    except Exception:
        disk_done = _count_file_lines(Path(runs_dir) / "completed_quote_ids.txt")
        if disk_done:
            completed = max(completed, disk_done)
    return completed


def _note_scrape_live_counts(st: dict) -> tuple[int, int, int]:
    """Prefer on-disk counts — the UI event queue lags under 12–16 note-scrape workers."""
    completed = int(st.get("queue_items_completed") or len(st.get("results") or []))
    note_rows, errors = _note_scrape_stats(st.get("results") or [])
    runs_dir = st.get("runs_dir")
    if runs_dir:
        disk_done = _count_file_lines(Path(runs_dir) / "completed_quote_ids.txt")
        if disk_done:
            completed = disk_done
    notes_path = st.get("notes_export_path") or st.get("notes_export_csv")
    if notes_path:
        lines = _count_file_lines(notes_path)
        if lines:
            note_rows = max(0, lines - 1)
    return completed, note_rows, errors


def _counters(st: dict, stats: dict) -> dict:
    completed = int(st.get("queue_items_completed") or len(st["results"]))
    if _run_note_scrape_job(st):
        completed, note_rows, scrape_errors = _note_scrape_live_counts(st)
        return {
            "Total": st["total_jobs"],
            "Attempted": completed,
            "Remaining": max(0, st["total_jobs"] - completed),
            "Note rows": note_rows,
            "Errors": scrape_errors,
        }

    if _run_analysis_job(st):
        completed = _analysis_live_completed(st)
        results = st.get("results") or []
        from payment_core import analysis_counter_stats

        ok, with_issues, errors = analysis_counter_stats(results)
        unchecked = _recording_unchecked_count(results)
        out: dict[str, int | str] = {
            "Total": st["total_jobs"],
            "Attempted": completed,
            "Remaining": max(0, st["total_jobs"] - completed),
            "OK": ok,
            "With issues": with_issues,
            "Recording unchecked": unchecked,
            "Errors": errors,
        }
        return out

    results = st["results"]
    scheduled, schedule_skipped, by_term = _schedule_stats(results)
    out = {
        "Total": st["total_jobs"],
        "Attempted": completed,
        "Remaining": max(0, st["total_jobs"] - completed),
        "Scheduled": scheduled,
        "Schedule terms": _schedule_terms_detail(by_term),
        "Schedule skipped": schedule_skipped,
        "Removed": stats.get("success", 0),
        "Partial": stats.get("partial", 0),
        "Skipped": stats.get("failure", 0),
        "Errors": stats.get("error", 0),
    }
    return out


def _finish_summary(st: dict, stats: dict) -> str:
    attempted = len(st["results"])
    if _run_note_scrape_job(st):
        attempted, note_rows, scrape_errors = _note_scrape_live_counts(st)
        notes_name = Path(st.get("notes_export_csv") or st.get("notes_export_path") or "").name
        if not notes_name and st.get("csv_path"):
            notes_name = f"{Path(st['csv_path']).stem}_NOTES.csv"
        stopped = bool(st.get("user_stop"))
        prefix = "Note scrape stopped" if stopped else "Note scrape finished"
        msg = (
            f"{prefix} — {attempted}/{st['total_jobs']} quote(s), "
            f"{note_rows} History note row(s), {scrape_errors} error(s)"
        )
        if notes_name:
            msg += f". Open: {notes_name}"
        return msg

    if _run_analysis_job(st):
        attempted = _analysis_live_completed(st)
        unchecked = _recording_unchecked_count(st["results"])
        msg = (
            f"Analysis finished — {attempted}/{st['total_jobs']} attempted."
        )
        if unchecked:
            msg += (
                f" WARNING: recording checks did not complete for {unchecked} "
                "quote(s); review Recording Check in the report."
            )
        else:
            msg += " Recording checks completed."
        return msg

    scheduled, schedule_skipped, by_term = _schedule_stats(st["results"])
    terms = _schedule_terms_detail(by_term)
    return (
        f"Finished — {attempted}/{st['total_jobs']} attempted. "
        f"Scheduled {scheduled}"
        + (f" ({terms})" if scheduled else "")
        + f", schedule skipped {schedule_skipped}, "
        f"Removed {stats.get('success', 0)}, "
        f"Partial {stats.get('partial', 0)}, "
        f"Skipped {stats.get('failure', 0)}, "
        f"Errors {stats.get('error', 0)}"
    )


adapter = ClarkKentAdapter(
    bot_id=BOT_ID,
    name="Clark Kent Bot",
    bot_root=_BOT_ROOT,
    source_dir=_SOURCE,
    chain_modules=["payment_core", "twilio_notify", "email_notify"],
    chain_namespace="remove_processed_payments_bot",
    capabilities=[
        "privatecompany1_crm_login",
        "update_finance_program",
        "remove_unprocessed_payments",
        "card_on_file",
        "schedule_finance_payments",
        "csv_quoteid_input",
        "ram_efficiency_workers",
        "scrape_history_notes",
    ],
    complete_suffix="_COMPLETE_REMOVE_PROCESSED.csv",
    item_label="quote(s)",
    result_id_keys=("quote_id", "Quote ID", "QuoteId"),
    archive_names=("remove_processed_results.csv",),
    counter_builder=_counters,
    finish_summary=_finish_summary,
    csv_required_msg="Quote ID CSV is required.",
    empty_csv_msg="CSV has no Quote ID rows to process.",
)
