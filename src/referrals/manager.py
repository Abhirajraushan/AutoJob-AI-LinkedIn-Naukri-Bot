"""Background manager & WebSocket telemetry for the LinkedIn Referral Hub."""
import asyncio
import random
import re
import threading
import time
from typing import Any, Set

from src.config import DATA_DIR, load_settings
from src.core.browser import open_browser
from src.core.human import Human
from src.referrals.classifier import normalize_company
from src.referrals.linkedin_dm import CheckpointPaused, LinkedInReferralBot, StopRequested
from src.referrals.store import ReferralStore
from src.referrals.templates import (
    load_referral_config,
    prepare_attachment_file,
    render_referral_message,
    resolve_track_resume,
    select_template_for_recipient,
)
from src.sites.linkedin import LinkedInAdapter


class ReferralManager:
    def __init__(self):
        self.status: str = "idle"  # idle | syncing | running | waiting_draft | waiting_approval | stopping
        self.ws_clients: Set[Any] = set()
        self.logs: list[str] = []
        self.max_logs: int = 500
        self.stop_requested: bool = False
        self.draft_event = threading.Event()
        self.draft_decision: str = "skip"
        self.approval_event = threading.Event()
        self.approval_payload: dict[str, Any] = {"action": "skip"}
        self.pending_approval: dict[str, Any] | None = None
        self.stats: dict[str, int] = {
            "total": 0,
            "processed": 0,
            "sent": 0,
            "dry_run": 0,
            "skipped": 0,
            "failed": 0,
        }
        self.current_recipient: dict[str, Any] = {
            "name": "",
            "company": "",
            "position": "",
            "track": "",
            "template_name": "",
            "resume_name": "",
            "message_preview": "",
            "state": "Ready",
        }

    def add_ws(self, ws):
        self.ws_clients.add(ws)

    def remove_ws(self, ws):
        self.ws_clients.discard(ws)

    async def broadcast(self, payload: dict[str, Any]):
        dead = []
        for ws in list(self.ws_clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)

    def _emit(self, payload: dict[str, Any]):
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.run_coroutine_threadsafe(self.broadcast(payload), loop)
        except Exception:
            pass

    def log(self, text: str):
        clean = (text or "").strip()
        if not clean:
            return
        entry = f"[{time.strftime('%H:%M:%S')}] {clean}"
        self.logs.append(entry)
        if len(self.logs) > self.max_logs:
            self.logs.pop(0)
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with open(DATA_DIR / "referral_runner.log", "a", encoding="utf-8") as fh:
                fh.write(entry + "\n")
        except Exception:
            pass
        self._emit({"type": "log", "text": entry})

    def _notify_state(self):
        self._emit({
            "type": "state",
            "status": self.status,
            "stats": self.stats,
            "current": self.current_recipient,
            "pending_approval": self.pending_approval,
        })

    def stop(self):
        self.stop_requested = True
        if self.status == "waiting_draft":
            self.draft_decision = "skip"
            self.draft_event.set()
        if self.status == "waiting_approval":
            self.approval_payload = {"action": "skip"}
            self.approval_event.set()
        if self.status != "idle":
            self.status = "stopping"
            self.log("Stop signal sent — halting after current step...")
            self._notify_state()

    def confirm_draft(self, action: str = "send"):
        if self.status == "waiting_draft":
            self.draft_decision = "send" if action == "send" else "skip"
            self.draft_event.set()

    def submit_approval(
        self,
        action: str = "send",
        message: str | None = None,
        track: str | None = None,
        lock_same_resume: bool = False,
    ):
        if self.status == "waiting_approval":
            self.approval_payload = {
                "action": "send" if action == "send" else "skip",
                "message": message,
                "track": track,
                "lock_same_resume": bool(lock_same_resume),
            }
            self.approval_event.set()

    # --- Batch Plan Builder (Preview + Execution) --------------------------

    def build_batch_plan(self, params: dict[str, Any]) -> dict[str, Any]:
        cfg = load_referral_config()
        store = ReferralStore()

        companies = params.get("companies") or []
        profile_urls = params.get("profile_urls") or []
        track_mode = params.get("track_mode", "auto")  # auto | software_dev | cybersecurity
        track_filter = params.get("track_filter", "all")
        persona_filter = params.get("persona_filter", "all")
        role_override = (params.get("role_override") or "").strip()
        job_id = (params.get("job_id") or "").strip()
        skip_contacted = bool(params.get("skip_contacted", True))
        spread_companies = bool(params.get("spread_companies", True))
        max_companies = int(params.get("max_companies") or 0)
        custom_overrides = params.get("custom_overrides") or {}
        limits_cfg = cfg.get("limits") or {}

        per_company = int(params.get("per_company") or limits_cfg.get("per_company", 10))
        limit = int(params.get("limit") or limits_cfg.get("daily_cap", 25))
        cooldown_days = int(limits_cfg.get("cooldown_days", 30))

        sent_today = store.sent_today_count()
        daily_cap = int(limits_cfg.get("daily_cap", 25))

        candidates = store.get_connections_for_campaign(
            companies=companies if companies else None,
            profile_urls=profile_urls if profile_urls else None,
            track_filter=track_filter,
            persona_filter=persona_filter,
            skip_contacted=skip_contacted,
            cooldown_days=cooldown_days,
            per_company=per_company,
            limit=limit,
            spread_companies=spread_companies,
            max_companies=max_companies,
        )

        templates = cfg.get("templates") or []
        sw_info = resolve_track_resume(cfg, "software_dev")
        cy_info = resolve_track_resume(cfg, "cybersecurity")

        company_history_cache: dict[str, list[str]] = {}
        company_counts: dict[str, int] = {}
        plan_items = []

        for conn in candidates:
            comp_disp = (conn.get("company") or "Unknown").strip()
            comp_norm = conn.get("company_norm") or normalize_company(comp_disp)
            if comp_norm not in company_history_cache:
                company_history_cache[comp_norm] = store.company_template_history(comp_norm)
            used_list = company_history_cache[comp_norm]

            ov = custom_overrides.get(conn["profile_url"], {}) if isinstance(custom_overrides, dict) else {}
            ov_track = ov.get("track") if ov.get("track") in ("software_dev", "cybersecurity") else None
            eff_track = ov_track or (
                track_mode if track_mode in ("software_dev", "cybersecurity") else conn.get("effective_track", "software_dev")
            )
            tpl, cycle_idx = select_template_for_recipient(templates, conn.get("persona", "other"), used_list)
            used_list.append(tpl["id"])

            sw_message = render_referral_message(
                tpl, cfg, conn, "software_dev", role_override=role_override, job_id=job_id, cycle_index=cycle_idx
            )
            cy_message = render_referral_message(
                tpl, cfg, conn, "cybersecurity", role_override=role_override, job_id=job_id, cycle_index=cycle_idx
            )
            rendered = (ov.get("message") or "").strip() or (cy_message if eff_track == "cybersecurity" else sw_message)
            resume_info = cy_info if eff_track == "cybersecurity" else sw_info
            company_counts[comp_disp] = company_counts.get(comp_disp, 0) + 1

            plan_items.append({
                "profile_url": conn["profile_url"],
                "full_name": conn["full_name"],
                "first_name": conn.get("first_name") or "",
                "company": conn.get("company") or "",
                "company_norm": comp_norm,
                "position": conn.get("position") or conn.get("headline") or "",
                "persona": conn.get("persona") or "other",
                "track": eff_track,
                "track_label": resume_info["label"],
                "resume_name": resume_info["attachment_name"],
                "resume_exists": resume_info["exists"],
                "template_id": tpl["id"],
                "template_name": tpl["name"],
                "cycle_index": cycle_idx,
                "role_target": role_override or resume_info["default_role"],
                "job_id": job_id,
                "message": rendered,
                "sw_message": sw_message,
                "cy_message": cy_message,
            })

        return {
            "items": plan_items,
            "total": len(plan_items),
            "distinct_companies": len(company_counts),
            "companies_summary": company_counts,
            "sent_today": sent_today,
            "daily_cap": daily_cap,
            "remaining_daily_cap": max(0, daily_cap - sent_today),
            "resumes": {"software_dev": sw_info, "cybersecurity": cy_info},
        }

    # --- Syncing Connections Worker ----------------------------------------

    def start_sync(self, mode: str = "connections_page", companies: list[str] | None = None, max_scan: int = 250):
        if self.status != "idle":
            raise RuntimeError(f"Referral engine is busy ({self.status}).")

        self.status = "syncing"
        self.stop_requested = False
        self.pending_approval = None
        self.stats = {"total": 0, "processed": 0, "sent": 0, "dry_run": 0, "skipped": 0, "failed": 0}
        self.current_recipient = {
            "name": "LinkedIn Network Sync",
            "company": ", ".join(companies or []) or "All Connections",
            "position": mode,
            "track": "",
            "template_name": "",
            "resume_name": "",
            "message_preview": "",
            "state": "Opening LinkedIn browser...",
        }
        self._notify_state()

        def worker():
            store = ReferralStore()
            try:
                settings = load_settings()
                me_match = re.search(r"/in/([^/?#]+)", settings.profile.get("personal", {}).get("linkedin_url", "") or "")
                my_slug = me_match.group(1) if me_match else ""
                adapter = LinkedInAdapter(settings.search, Human(settings.search.get("delays", {})))
                bot = LinkedInReferralBot(
                    log_fn=self.log,
                    should_stop_fn=lambda: self.stop_requested,
                    my_slug=my_slug,
                )

                with open_browser(site="linkedin") as page:
                    adapter.ensure_logged_in(page)
                    if mode == "company_search" and companies:
                        rows = bot.sync_company_connections(page, companies, max_per_company=max(10, min(max_scan, 60)))
                    else:
                        rows = bot.sync_all_connections(page, max_scan=max_scan)

                res = store.upsert_connections(rows, source="company_search" if mode == "company_search" else "linkedin_sync")
                self.log(f"✅ Sync complete! Added {res['inserted']} new, updated {res['updated']} connections.")
            except StopRequested:
                self.log("Sync stopped by user.")
            except CheckpointPaused as e:
                self.log(f"⚠️ {e}")
            except Exception as e:
                self.log(f"❌ Sync failed: {e}")
            finally:
                self.status = "idle"
                self.stop_requested = False
                self._notify_state()
                self._emit({"type": "sync_done", "stats": store.get_stats()})

        threading.Thread(target=worker, daemon=True).start()

    # --- Campaign Execution Worker -----------------------------------------

    def start_campaign(self, params: dict[str, Any]):
        if self.status != "idle":
            raise RuntimeError(f"Referral engine is busy ({self.status}).")

        mode = params.get("mode", "approval")  # approval | dry_run | draft | auto
        plan = self.build_batch_plan(params)
        items = plan["items"]
        if not items:
            raise ValueError("No eligible connections matched your filter (all selected connections may already be contacted or none imported yet).")

        cfg = load_referral_config()
        limits_cfg = cfg.get("limits") or {}
        if mode != "dry_run":
            rem = int(plan.get("remaining_daily_cap", 0))
            if rem <= 0:
                raise ValueError(
                    f"Daily safety limit reached ({plan['sent_today']}/{plan['daily_cap']} DMs sent today). "
                    "Wait until tomorrow to protect your LinkedIn account."
                )
            if len(items) > rem:
                items = items[:rem]
                self.log(f"🛡️ Safety guardrail: capped batch to {rem} remaining DM(s) for today's {plan['daily_cap']}/day limit.")
        min_delay = max(20, int(params.get("min_delay_sec") or limits_cfg.get("min_delay_sec", 30)))
        max_delay = max(min_delay, int(params.get("max_delay_sec") or limits_cfg.get("max_delay_sec", 65)))
        skip_if_already_chatted = bool(limits_cfg.get("skip_if_already_chatted", True))
        skip_if_attach_fails = bool(limits_cfg.get("skip_if_attach_fails", False))

        self.status = "running"
        self.stop_requested = False
        self.pending_approval = None
        self.stats = {
            "total": len(items),
            "processed": 0,
            "sent": 0,
            "dry_run": 0,
            "skipped": 0,
            "failed": 0,
        }
        self._notify_state()

        def worker():
            store = ReferralStore()
            locked_track: str | None = None
            try:
                self.log(
                    f"Starting Referral Campaign ({mode.upper()}) for {len(items)} connection(s) "
                    f"across {plan['distinct_companies']} company(s)..."
                )

                if mode == "dry_run":
                    for idx, item in enumerate(items, 1):
                        if self.stop_requested:
                            break
                        self.current_recipient = {
                            "name": item["full_name"],
                            "company": item["company"],
                            "position": item["position"],
                            "track": item["track_label"],
                            "template_name": item["template_name"],
                            "resume_name": item["resume_name"],
                            "message_preview": item["message"],
                            "state": f"Dry Run {idx}/{len(items)}",
                        }
                        self._notify_state()
                        store.log_message(
                            profile_url=item["profile_url"],
                            full_name=item["full_name"],
                            company=item["company"],
                            position=item["position"],
                            track=item["track"],
                            template_id=item["template_id"],
                            template_name=item["template_name"],
                            role_target=item["role_target"],
                            job_id=item["job_id"],
                            message_text=item["message"],
                            resume_filename=item["resume_name"],
                            resume_attached=False,
                            status="dry_run",
                            error_detail="Simulated preview (no DM sent)",
                        )
                        self.stats["processed"] += 1
                        self.stats["dry_run"] += 1
                        self.log(
                            f"[DRY RUN {idx}/{len(items)}] {item['full_name']} ({item['company'] or 'N/A'}) | "
                            f"Track: {item['track']} | Template: {item['template_name']} | Resume: {item['resume_name']}"
                        )
                        self._notify_state()
                        time.sleep(0.1)
                    self.log("✅ Dry run completed. Review your Referral Ledger or switch to Ask-Before-Send / Auto-Send!")
                    return

                # Live Browser Modes: approval | draft | auto
                sw_pdf = prepare_attachment_file(cfg, "software_dev")
                cy_pdf = prepare_attachment_file(cfg, "cybersecurity")
                sw_info = resolve_track_resume(cfg, "software_dev")
                cy_info = resolve_track_resume(cfg, "cybersecurity")

                settings = load_settings()
                me_match = re.search(r"/in/([^/?#]+)", settings.profile.get("personal", {}).get("linkedin_url", "") or "")
                my_slug = me_match.group(1) if me_match else ""
                adapter = LinkedInAdapter(settings.search, Human(settings.search.get("delays", {})))
                bot = LinkedInReferralBot(
                    log_fn=self.log,
                    should_stop_fn=lambda: self.stop_requested,
                    my_slug=my_slug,
                )

                def wait_draft_decision() -> str:
                    self.draft_event.clear()
                    self.draft_decision = "skip"
                    self.status = "waiting_draft"
                    self.current_recipient["state"] = "Draft Ready in Browser — Click 'Send & Next' or 'Skip'"
                    self._notify_state()
                    while not self.draft_event.is_set():
                        if self.stop_requested:
                            return "skip"
                        self.draft_event.wait(0.3)
                    self.status = "running"
                    self._notify_state()
                    return self.draft_decision

                def wait_pre_send_approval(idx: int, item: dict[str, Any]) -> tuple[str, str, str]:
                    proposed_track = locked_track or item["track"]
                    proposed_msg = (
                        item["cy_message"]
                        if (locked_track == "cybersecurity" and item["track"] != "cybersecurity")
                        else item["sw_message"]
                        if (locked_track == "software_dev" and item["track"] != "software_dev")
                        else item["message"]
                    )
                    self.approval_event.clear()
                    self.approval_payload = {"action": "skip"}
                    self.pending_approval = {
                        "index": idx,
                        "total": len(items),
                        "profile_url": item["profile_url"],
                        "full_name": item["full_name"],
                        "company": item["company"],
                        "position": item["position"],
                        "template_name": item["template_name"],
                        "track": proposed_track,
                        "locked_track": locked_track,
                        "message": proposed_msg,
                        "sw_message": item["sw_message"],
                        "cy_message": item["cy_message"],
                        "sw_resume_name": sw_info["attachment_name"],
                        "cy_resume_name": cy_info["attachment_name"],
                    }
                    self.status = "waiting_approval"
                    self.current_recipient = {
                        "name": item["full_name"],
                        "company": item["company"],
                        "position": item["position"],
                        "track": cy_info["label"] if proposed_track == "cybersecurity" else sw_info["label"],
                        "template_name": item["template_name"],
                        "resume_name": cy_info["attachment_name"] if proposed_track == "cybersecurity" else sw_info["attachment_name"],
                        "message_preview": proposed_msg,
                        "state": f"Awaiting your approval ({idx}/{len(items)}) — review message & resume below",
                    }
                    self._notify_state()
                    while not self.approval_event.is_set():
                        if self.stop_requested:
                            self.pending_approval = None
                            return "skip", proposed_track, proposed_msg
                        self.approval_event.wait(0.3)
                    self.status = "running"
                    ans = dict(self.approval_payload)
                    self.pending_approval = None
                    self._notify_state()
                    chosen_track = ans.get("track") if ans.get("track") in ("software_dev", "cybersecurity") else proposed_track
                    chosen_msg = (ans.get("message") or "").strip() or proposed_msg
                    return ans.get("action", "skip"), chosen_track, chosen_msg

                with open_browser(site="linkedin") as page:
                    adapter.ensure_logged_in(page)

                    for idx, item in enumerate(items, 1):
                        if self.stop_requested:
                            raise StopRequested("Stopped by user.")

                        chosen_track = locked_track or item["track"]
                        chosen_message = (
                            item["cy_message"]
                            if (locked_track == "cybersecurity" and item["track"] != "cybersecurity")
                            else item["sw_message"]
                            if (locked_track == "software_dev" and item["track"] != "software_dev")
                            else item["message"]
                        )

                        if mode == "approval":
                            action, chosen_track, chosen_message = wait_pre_send_approval(idx, item)
                            if self.stop_requested:
                                raise StopRequested("Stopped by user.")
                            if self.approval_payload.get("lock_same_resume"):
                                locked_track = chosen_track
                                self.log(f"📌 Locked resume track to '{chosen_track}' for remaining recipients in this batch.")
                            if action != "send":
                                store.log_message(
                                    profile_url=item["profile_url"],
                                    full_name=item["full_name"],
                                    company=item["company"],
                                    position=item["position"],
                                    track=chosen_track,
                                    template_id=item["template_id"],
                                    template_name=item["template_name"],
                                    role_target=item["role_target"],
                                    job_id=item["job_id"],
                                    message_text=chosen_message,
                                    resume_filename="",
                                    resume_attached=False,
                                    status="skipped",
                                    error_detail="Skipped in pre-send approval",
                                )
                                self.stats["processed"] += 1
                                self.stats["skipped"] += 1
                                self.log(f"⏭️ Skipped {item['full_name']} @ {item['company']} before opening profile.")
                                self._notify_state()
                                continue

                        pdf_path = cy_pdf if chosen_track == "cybersecurity" else sw_pdf
                        track_label = cy_info["label"] if chosen_track == "cybersecurity" else sw_info["label"]
                        self.current_recipient = {
                            "name": item["full_name"],
                            "company": item["company"],
                            "position": item["position"],
                            "track": track_label,
                            "template_name": item["template_name"],
                            "resume_name": pdf_path.name if pdf_path else "None (Missing PDF)",
                            "message_preview": chosen_message,
                            "state": f"Sending {idx}/{len(items)}...",
                        }
                        self._notify_state()
                        self.log(
                            f"[{idx}/{len(items)}] Messaging {item['full_name']} @ {item['company'] or 'Unknown'} "
                            f"[{item['template_name']} | Resume: {self.current_recipient['resume_name']}]"
                        )

                        try:
                            st, attached, detail = bot.send_dm_with_resume(
                                page=page,
                                profile_url=item["profile_url"],
                                full_name=item["full_name"],
                                message=chosen_message,
                                resume_pdf=pdf_path,
                                mode="auto" if mode == "approval" else mode,
                                skip_if_already_chatted=skip_if_already_chatted,
                                skip_if_attach_fails=skip_if_attach_fails,
                                wait_draft_fn=wait_draft_decision if mode == "draft" else None,
                            )
                        except CheckpointPaused as cp:
                            store.log_message(
                                profile_url=item["profile_url"],
                                full_name=item["full_name"],
                                company=item["company"],
                                position=item["position"],
                                track=chosen_track,
                                template_id=item["template_id"],
                                template_name=item["template_name"],
                                role_target=item["role_target"],
                                job_id=item["job_id"],
                                message_text=chosen_message,
                                resume_filename=pdf_path.name if pdf_path else "",
                                resume_attached=False,
                                status="checkpoint_paused",
                                error_detail=str(cp),
                            )
                            self.log(f"🛑 PAUSED: {cp}")
                            break
                        except StopRequested:
                            raise
                        except Exception as e:
                            st, attached, detail = "failed", False, str(e)[:220]

                        store.log_message(
                            profile_url=item["profile_url"],
                            full_name=item["full_name"],
                            company=item["company"],
                            position=item["position"],
                            track=chosen_track,
                            template_id=item["template_id"],
                            template_name=item["template_name"],
                            role_target=item["role_target"],
                            job_id=item["job_id"],
                            message_text=chosen_message,
                            resume_filename=pdf_path.name if pdf_path else "",
                            resume_attached=attached,
                            status=st,
                            error_detail=detail,
                        )
                        self.stats["processed"] += 1
                        if st == "sent":
                            self.stats["sent"] += 1
                            self.log(f"  ✅ Sent DM to {item['full_name']} (Resume attached: {attached})")
                        elif st in ("skipped", "no_free_dm"):
                            self.stats["skipped"] += 1
                            self.log(f"  ⏭️ {st}: {detail}")
                        else:
                            self.stats["failed"] += 1
                            self.log(f"  ⚠️ Failed: {detail}")
                        self._notify_state()

                        if idx < len(items) and st == "sent":
                            wait_sec = random.uniform(min_delay, max_delay)
                            self.current_recipient["state"] = f"Cooling down {wait_sec:.0f}s (human pacing)..."
                            self._notify_state()
                            self.log(f"  ⏳ Waiting {wait_sec:.0f}s before next recipient (account safety)...")
                            bot._sleep_check(wait_sec)

                self.log(
                    f"Campaign finished! Sent={self.stats['sent']}, Skipped={self.stats['skipped']}, Failed={self.stats['failed']}."
                )
            except StopRequested:
                self.log("Campaign stopped safely by user.")
            except Exception as e:
                self.log(f"❌ Campaign error: {e}")
            finally:
                self.status = "idle"
                self.stop_requested = False
                self.pending_approval = None
                self._notify_state()
                self._emit({"type": "campaign_done", "stats": store.get_stats()})

        threading.Thread(target=worker, daemon=True).start()


referral_manager = ReferralManager()
