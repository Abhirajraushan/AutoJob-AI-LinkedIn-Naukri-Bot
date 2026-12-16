"""aiohttp API & WebSocket routes for the LinkedIn Referral Outreach Website (/referrals)."""
import re
from pathlib import Path

from aiohttp import web

from src.config import DATA_DIR, ROOT
from src.referrals.manager import referral_manager
from src.referrals.store import COMPANIES_SUMMARY_CSV_PATH, DIRECTORY_CSV_PATH, REFERRAL_CSV_PATH, ReferralStore
from src.referrals.templates import (
    load_referral_config,
    reset_default_templates,
    resolve_track_resume,
    save_referral_config,
)
from src.web.resume_parser import parse_resume
from src.web.runner_manager import runner_manager

STATIC_DIR = Path(__file__).resolve().parents[1] / "web" / "static"


async def handle_referrals_page(request):
    html_file = STATIC_DIR / "referrals.html"
    return web.FileResponse(html_file)


async def handle_referrals_status(request):
    sessions = runner_manager.check_cookie_session()
    cfg = load_referral_config()
    store = ReferralStore()
    return web.json_response({
        "success": True,
        "linkedin_logged_in": sessions.get("linkedin", False),
        "engine_status": referral_manager.status,
        "apply_bot_status": runner_manager.status,
        "stats": store.get_stats(),
        "campaign_stats": referral_manager.stats,
        "current_recipient": referral_manager.current_recipient,
        "pending_approval": referral_manager.pending_approval,
        "limits": cfg.get("limits", {}),
        "sender": cfg.get("sender", {}),
        "resumes": {
            "software_dev": resolve_track_resume(cfg, "software_dev"),
            "cybersecurity": resolve_track_resume(cfg, "cybersecurity"),
        },
    })


async def handle_get_config(request):
    cfg = load_referral_config()
    return web.json_response({
        "success": True,
        "config": cfg,
        "resumes": {
            "software_dev": resolve_track_resume(cfg, "software_dev"),
            "cybersecurity": resolve_track_resume(cfg, "cybersecurity"),
        },
    })


async def handle_save_config(request):
    data = await request.json()
    cfg = load_referral_config()

    if isinstance(data.get("sender"), dict):
        for k in ("full_name", "my_title", "my_company"):
            if k in data["sender"]:
                cfg["sender"][k] = str(data["sender"][k]).strip()
        for k in ("years", "notice_period_days"):
            if k in data["sender"]:
                cfg["sender"][k] = max(0, int(data["sender"][k] or 0))

    if isinstance(data.get("limits"), dict):
        lim = cfg["limits"]
        for k, lo, hi in (
            ("daily_cap", 1, 100),
            ("per_company", 1, 30),
            ("cooldown_days", 1, 365),
            ("min_delay_sec", 5, 300),
            ("max_delay_sec", 5, 600),
        ):
            if k in data["limits"]:
                lim[k] = max(lo, min(hi, int(data["limits"][k] or lo)))
        if lim["max_delay_sec"] < lim["min_delay_sec"]:
            lim["max_delay_sec"] = lim["min_delay_sec"]
        for b in ("skip_if_already_chatted", "skip_if_attach_fails"):
            if b in data["limits"]:
                lim[b] = bool(data["limits"][b])

    if isinstance(data.get("tracks"), dict):
        for t_key in ("software_dev", "cybersecurity"):
            if isinstance(data["tracks"].get(t_key), dict):
                target = cfg["tracks"][t_key]
                for field in ("label", "default_role", "attachment_name", "skills", "skills_short", "highlight", "resume_path"):
                    if field in data["tracks"][t_key]:
                        target[field] = str(data["tracks"][t_key][field]).strip()

    save_referral_config(cfg)
    referral_manager.log("Referral Hub settings & dual-track configuration saved.")
    return web.json_response({"success": True, "config": cfg})


async def handle_upload_track_resume(request):
    try:
        reader = await request.multipart()
        track = "software_dev"
        sync_skills = False
        uploaded_path = None
        clean_name = ""

        track_dir = DATA_DIR / "resumes" / "tracks"
        track_dir.mkdir(parents=True, exist_ok=True)

        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name == "track":
                val = (await part.text()).strip()
                if val in ("software_dev", "cybersecurity"):
                    track = val
            elif part.name == "sync_skills":
                sync_skills = (await part.text()).strip().lower() in ("true", "1", "yes")
            elif part.name == "resume":
                orig = Path(part.filename or f"{track}_resume.pdf").name
                clean_name = re.sub(r"[^A-Za-z0-9._-]", "_", orig).strip("_")
                if not clean_name.lower().endswith(".pdf"):
                    clean_name += ".pdf"
                target = track_dir / f"{track}_{clean_name}"
                with open(target, "wb") as fh:
                    while True:
                        chunk = await part.read_chunk()
                        if not chunk:
                            break
                        fh.write(chunk)
                uploaded_path = target

        if not uploaded_path:
            return web.json_response({"success": False, "error": "No PDF file received"}, status=400)

        cfg = load_referral_config()
        try:
            rel_path = uploaded_path.resolve().relative_to(ROOT.resolve()).as_posix()
        except Exception:
            rel_path = str(uploaded_path)

        cfg["tracks"][track]["resume_path"] = rel_path
        parsed = parse_resume(uploaded_path)
        if sync_skills and parsed.get("skills"):
            top_sk = parsed["skills"][:10]
            cfg["tracks"][track]["skills"] = ", ".join(top_sk)
            cfg["tracks"][track]["skills_short"] = ", ".join(top_sk[:4])

        save_referral_config(cfg)
        info = resolve_track_resume(cfg, track)
        referral_manager.log(f"Updated {track} resume PDF: {clean_name} ({info['size_kb']} KB)")
        return web.json_response({"success": True, "track": track, "resume": info})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)


async def handle_get_templates(request):
    cfg = load_referral_config()
    return web.json_response({"success": True, "templates": cfg.get("templates", [])})


async def handle_save_templates(request):
    data = await request.json()
    templates = data.get("templates")
    if not isinstance(templates, list) or not templates:
        return web.json_response({"success": False, "error": "Templates list is required"}, status=400)

    cleaned = []
    for i, t in enumerate(templates, 1):
        cleaned.append({
            "id": str(t.get("id") or f"tpl_{i}").strip(),
            "name": str(t.get("name") or f"Template {i}").strip(),
            "persona_affinity": str(t.get("persona_affinity") or "any").strip(),
            "enabled": bool(t.get("enabled", True)),
            "description": str(t.get("description") or "").strip(),
            "body": str(t.get("body") or "").strip(),
        })

    cfg = load_referral_config()
    cfg["templates"] = cleaned
    save_referral_config(cfg)
    referral_manager.log(f"Saved {len(cleaned)} referral message variants.")
    return web.json_response({"success": True, "templates": cleaned})


async def handle_reset_templates(request):
    templates = reset_default_templates()
    referral_manager.log("Reset 5 referral message templates to defaults.")
    return web.json_response({"success": True, "templates": templates})


async def handle_list_connections(request):
    store = ReferralStore()
    q = request.query.get("q", "").strip()
    company = request.query.get("company", "").strip()
    track = request.query.get("track", "all").strip()
    persona = request.query.get("persona", "all").strip()
    contacted = request.query.get("contacted", "all").strip()
    exclude_students = request.query.get("exclude_students", "true").lower() not in ("false", "0", "no")
    page = max(1, int(request.query.get("page", 1)))
    page_size = min(250, max(10, int(request.query.get("page_size", 50))))
    res = store.list_connections(
        search=q, company=company, track=track, persona=persona,
        contacted=contacted, exclude_students=exclude_students,
        page=page, page_size=page_size,
    )
    return web.json_response({"success": True, **res})


async def handle_list_companies(request):
    store = ReferralStore()
    q = request.query.get("q", "").strip()
    limit = min(1000, max(10, int(request.query.get("limit", 400))))
    exclude_students = request.query.get("exclude_students", "true").lower() not in ("false", "0", "no")
    companies = store.list_companies(search=q, limit=limit, exclude_students=exclude_students)
    return web.json_response({"success": True, "companies": companies})


async def handle_export_directory(request):
    exclude_students = request.query.get("exclude_students", "true").lower() not in ("false", "0", "no")
    ReferralStore().export_directory_csv(DIRECTORY_CSV_PATH, exclude_students=exclude_students)
    if not DIRECTORY_CSV_PATH.exists():
        return web.Response(text="No connections imported yet.", status=404)
    return web.FileResponse(
        DIRECTORY_CSV_PATH,
        headers={"Content-Disposition": 'attachment; filename="company_connections_directory.csv"'},
    )


async def handle_export_companies_summary(request):
    exclude_students = request.query.get("exclude_students", "true").lower() not in ("false", "0", "no")
    ReferralStore().export_companies_summary_csv(COMPANIES_SUMMARY_CSV_PATH, exclude_students=exclude_students)
    if not COMPANIES_SUMMARY_CSV_PATH.exists():
        return web.Response(text="No companies imported yet.", status=404)
    return web.FileResponse(
        COMPANIES_SUMMARY_CSV_PATH,
        headers={"Content-Disposition": 'attachment; filename="companies_summary.csv"'},
    )


async def handle_import_csv(request):
    try:
        store = ReferralStore()
        ctype = (request.content_type or "").lower()
        if "multipart" in ctype:
            reader = await request.multipart()
            csv_bytes = None
            while True:
                part = await reader.next()
                if part is None:
                    break
                if part.name in ("file", "csv"):
                    csv_bytes = await part.read()
                    break
            if not csv_bytes:
                return web.json_response({"success": False, "error": "No CSV file uploaded"}, status=400)
            result = store.import_connections_csv(csv_bytes)
        else:
            data = await request.json()
            raw_text = data.get("csv_text", "")
            if not raw_text.strip():
                return web.json_response({"success": False, "error": "Empty CSV text"}, status=400)
            result = store.import_connections_csv(raw_text)

        stats = store.get_stats()
        referral_manager.log(
            f"Imported CSV: +{result['inserted']} new, {result['updated']} updated "
            f"(Total connections: {stats['total_connections']} across {stats['total_companies']} companies)."
        )
        return web.json_response({"success": True, "result": result, "stats": stats})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=400)


async def handle_add_connections(request):
    data = await request.json()
    store = ReferralStore()
    rows = []

    if isinstance(data.get("connections"), list):
        rows.extend(data["connections"])

    bulk_text = (data.get("bulk_text") or "").strip()
    if bulk_text:
        for line in bulk_text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "|" in line:
                parts = [p.strip() for p in line.split("|")]
                url = next((p for p in parts if "linkedin.com/in/" in p.lower()), "")
                if not url:
                    continue
                name = parts[0] if parts[0] != url else ""
                company = parts[2] if len(parts) > 2 else ""
                position = parts[3] if len(parts) > 3 else ""
                rows.append({"full_name": name, "profile_url": url, "company": company, "position": position})
            else:
                m = re.search(r"https?://[^\s,]+linkedin\.com/in/[^\s,]+", line, re.I)
                if m:
                    rows.append({"profile_url": m.group(0)})

    if not rows:
        return web.json_response({"success": False, "error": "No valid LinkedIn /in/ profile URLs found"}, status=400)

    res = store.upsert_connections(rows, source="manual")
    stats = store.get_stats()
    referral_manager.log(f"Added/updated {res['total_processed']} manual connections.")
    return web.json_response({"success": True, "result": res, "stats": stats})


async def handle_update_track(request):
    data = await request.json()
    track = data.get("track", "auto")
    profile_urls = data.get("profile_urls") or []
    company = data.get("company", "")
    store = ReferralStore()
    count = store.update_track(track=track, profile_urls=profile_urls or None, company=company)
    return web.json_response({"success": True, "updated": count, "stats": store.get_stats()})


async def handle_delete_connections(request):
    data = await request.json()
    urls = data.get("profile_urls") or []
    count = ReferralStore().delete_connections(urls)
    return web.json_response({"success": True, "deleted": count, "stats": ReferralStore().get_stats()})


async def handle_sync_connections(request):
    if runner_manager.status != "idle":
        return web.json_response(
            {"success": False, "error": f"Main job bot is busy ({runner_manager.status}). Wait or stop it first."},
            status=409,
        )
    data = await request.json()
    mode = data.get("mode", "connections_page")  # connections_page | company_search
    companies = [c.strip() for c in (data.get("companies") or []) if c.strip()]
    max_scan = min(2000, max(10, int(data.get("max_scan", 200))))
    try:
        referral_manager.start_sync(mode=mode, companies=companies, max_scan=max_scan)
        return web.json_response({"success": True, "message": "LinkedIn connection sync started"})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=400)


async def handle_preview_batch(request):
    data = await request.json()
    try:
        plan = referral_manager.build_batch_plan(data)
        return web.json_response({"success": True, **plan})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=400)


async def handle_start_campaign(request):
    data = await request.json()
    mode = data.get("mode", "dry_run")
    if mode != "dry_run" and runner_manager.status != "idle":
        return web.json_response(
            {"success": False, "error": f"Main job bot is busy ({runner_manager.status}). Stop it before launching live LinkedIn outreach."},
            status=409,
        )
    try:
        referral_manager.start_campaign(data)
        return web.json_response({"success": True, "message": f"Referral campaign started ({mode})"})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=400)


async def handle_stop_campaign(request):
    referral_manager.stop()
    return web.json_response({"success": True})


async def handle_confirm_draft(request):
    data = await request.json()
    action = data.get("action", "send")
    referral_manager.confirm_draft(action=action)
    return web.json_response({"success": True})


async def handle_approve_step(request):
    data = await request.json()
    referral_manager.submit_approval(
        action=data.get("action", "send"),
        message=data.get("message"),
        track=data.get("track"),
        lock_same_resume=bool(data.get("lock_same_resume", False)),
    )
    return web.json_response({"success": True})


async def handle_get_logs(request):
    q = request.query.get("q", "").strip()
    status = request.query.get("status", "all").strip()
    track = request.query.get("track", "all").strip()
    limit = min(500, max(10, int(request.query.get("limit", 250))))
    logs = ReferralStore().get_logs(search=q, status=status, track=track, limit=limit)
    return web.json_response({"success": True, "logs": logs})


async def handle_export_logs(request):
    ReferralStore().export_csv(REFERRAL_CSV_PATH)
    if not REFERRAL_CSV_PATH.exists():
        return web.Response(text="No referral outreach logged yet.", status=404)
    return web.FileResponse(
        REFERRAL_CSV_PATH,
        headers={"Content-Disposition": 'attachment; filename="linkedin_referral_outreach.csv"'},
    )


async def handle_referrals_login(request):
    if referral_manager.status != "idle":
        return web.json_response({"success": False, "error": "Referral engine is busy"}, status=409)
    try:
        runner_manager.start_login("linkedin")
        return web.json_response({"success": True, "message": "LinkedIn login browser opened"})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=400)


async def handle_referrals_ws(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    referral_manager.add_ws(ws)
    await ws.send_json({
        "type": "init",
        "status": referral_manager.status,
        "stats": referral_manager.stats,
        "current": referral_manager.current_recipient,
        "pending_approval": referral_manager.pending_approval,
        "logs": referral_manager.logs[-80:],
    })
    try:
        async for _ in ws:
            pass
    finally:
        referral_manager.remove_ws(ws)
    return ws


def register_referral_routes(app: web.Application):
    app.router.add_get("/referrals", handle_referrals_page)
    app.router.add_get("/api/referrals/status", handle_referrals_status)
    app.router.add_get("/api/referrals/config", handle_get_config)
    app.router.add_post("/api/referrals/config", handle_save_config)
    app.router.add_post("/api/referrals/resumes/upload", handle_upload_track_resume)
    app.router.add_get("/api/referrals/templates", handle_get_templates)
    app.router.add_post("/api/referrals/templates", handle_save_templates)
    app.router.add_post("/api/referrals/templates/reset", handle_reset_templates)
    app.router.add_get("/api/referrals/connections", handle_list_connections)
    app.router.add_get("/api/referrals/connections/export", handle_export_directory)
    app.router.add_get("/api/referrals/companies", handle_list_companies)
    app.router.add_get("/api/referrals/companies/export", handle_export_companies_summary)
    app.router.add_post("/api/referrals/connections/import-csv", handle_import_csv)
    app.router.add_post("/api/referrals/connections/add", handle_add_connections)
    app.router.add_post("/api/referrals/connections/update-track", handle_update_track)
    app.router.add_post("/api/referrals/connections/delete", handle_delete_connections)
    app.router.add_post("/api/referrals/sync-connections", handle_sync_connections)
    app.router.add_post("/api/referrals/preview-batch", handle_preview_batch)
    app.router.add_post("/api/referrals/campaign/start", handle_start_campaign)
    app.router.add_post("/api/referrals/campaign/stop", handle_stop_campaign)
    app.router.add_post("/api/referrals/campaign/confirm-draft", handle_confirm_draft)
    app.router.add_post("/api/referrals/campaign/approve-step", handle_approve_step)
    app.router.add_get("/api/referrals/logs", handle_get_logs)
    app.router.add_get("/api/referrals/export", handle_export_logs)
    app.router.add_post("/api/referrals/login", handle_referrals_login)
    app.router.add_get("/ws/referrals", handle_referrals_ws)
