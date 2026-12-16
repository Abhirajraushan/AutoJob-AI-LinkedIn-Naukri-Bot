"""Playwright LinkedIn 1st-degree Connection Scanner & DM + PDF Resume Sender."""
import random
import re
import time
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PWTimeout

from src.core.browser import dump_debug, update_live_view
from src.referrals.classifier import extract_slug, normalize_linkedin_url

BASE = "https://www.linkedin.com"

CHECKPOINT_URL_RE = re.compile(r"(/checkpoint/|/authwall|/login|/uas/login)", re.I)
CHECKPOINT_TEXT_RE = re.compile(
    r"(quick security check|security verification|verify you are human|unusual activity|confirm your identity|"
    r"temporarily restricted|account has been restricted|you.ve reached the .* limit)",
    re.I,
)

# Extract 1st-degree connection cards from My Network -> Connections page (2026 LazyColumn + classic fallback)
CONNECTIONS_PAGE_JS = r"""() => {
  const out = [], seen = new Set();
  const cardEls = [...document.querySelectorAll('div[componentkey^="ConnectionCard_"], li.mn-connection-card, div[data-view-name="connections-list"] > div')];
  const anchors = cardEls.length ? [] : [...document.querySelectorAll('main a[href*="/in/"]')];
  const items = cardEls.length ? cardEls : anchors;
  for (const el of items) {
    const card = cardEls.length ? el : (el.closest('div[componentkey], li, section > div') || el.parentElement?.parentElement);
    if (!card) continue;
    const a = card.querySelector('a[href*="/in/"]:not([componentkey*="ProfileImage"])') || card.querySelector('a[href*="/in/"]');
    if (!a) continue;
    const m = a.href.match(/linkedin\.com\/in\/([^/?#]+)/i);
    if (!m) continue;
    const slug = m[1];
    if (seen.has(slug)) continue;

    const ps = [...card.querySelectorAll('p')].map(p => (p.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
    let name = '';
    const nameEl = card.querySelector('.mn-connection-card__name');
    if (nameEl) name = (nameEl.innerText || '').trim();
    if (!name && ps.length) name = ps[0];
    if (!name) name = (a.innerText || '').trim().split('\n')[0].trim();
    name = name.replace(/\s*\(.*?\)\s*$/, '').trim();
    if (!name || /linkedin member/i.test(name) || name.length > 70) continue;
    seen.add(slug);

    let headline = '';
    let connectedOn = '';
    for (const line of ps.slice(1)) {
      if (/^connected\s+on\s+/i.test(line)) {
        connectedOn = line.replace(/^connected\s+on\s+/i, '').trim();
      } else if (!headline) {
        headline = line;
      }
    }
    if (!headline) {
      const occEl = card.querySelector('.mn-connection-card__occupation');
      headline = (occEl?.innerText || '').replace(/\s+/g, ' ').trim();
    }

    let company = '';
    let position = headline;
    const atMatch = headline.match(/^(.+?)\s+(?:at|@)\s+([^|•·\n]+?)(?:\s*[|•·].*)?$/i);
    if (atMatch) {
      position = atMatch[1].trim();
      company = atMatch[2].trim();
    } else if (headline.includes('|')) {
      position = headline.split('|')[0].trim();
    }

    out.push({
      profile_url: 'https://www.linkedin.com/in/' + slug + '/',
      name,
      headline: headline.slice(0, 220),
      position: position.slice(0, 160),
      company: company.slice(0, 120),
      connected_on: connectedOn.slice(0, 60),
    });
  }
  return out;
}"""

# Extract 1st-degree connection cards from People search (?network=["F"]&keywords=...)
FIRST_DEGREE_SEARCH_JS = r"""(meSlug) => {
  const out = [], seen = new Set();
  const cards = [...document.querySelectorAll(
    'div[role="listitem"], div[data-view-name="search-entity-result-universal-template"], li.reusable-search__result-container'
  )];
  for (const card of cards) {
    // Only take the primary profile link in the result card (ignore mutual-connection links)
    const links = [...card.querySelectorAll('a[href*="/in/"]')].filter(a => !/mutual/i.test(a.innerText || ''));
    const a = links.find(l => (l.innerText || '').trim().length > 1) || links[0];
    if (!a) continue;
    const m = a.href.match(/linkedin\.com\/in\/([^/?#]+)/i);
    if (!m) continue;
    const slug = m[1];
    if (seen.has(slug) || (meSlug && slug.toLowerCase() === meSlug.toLowerCase())) continue;

    const cardText = (card.innerText || '').replace(/\s+/g, ' ').trim();
    const isFirst = /\b1st\b/i.test(cardText) || !!card.querySelector('button[aria-label*="Message" i], a[aria-label*="Message" i], a[href*="/messaging/compose/"]');
    if (!isFirst) continue;

    const ps = [...card.querySelectorAll('p')].map(p => (p.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
    let name = (a.innerText || '').replace(/•\s*1st.*$/i, '').replace(/View .* profile/i, '').trim().split('\n')[0].trim();
    if (!name && ps.length) name = ps[0].replace(/•\s*1st.*$/i, '').trim();
    if (!name || /linkedin member/i.test(name) || name.length > 70) continue;
    seen.add(slug);

    // Find headline line (skip name line, "1st", location, "Current:", "Mutual connections")
    let headline = '';
    const subEl = card.querySelector('.entity-result__primary-subtitle');
    if (subEl) headline = (subEl.innerText || '').replace(/\s+/g, ' ').trim();
    if (!headline) {
      const rawLines = (card.innerText || '').split('\n').map(x => x.trim()).filter(Boolean);
      for (const ln of rawLines) {
        if (ln === name || ln.startsWith(name) || /^[•·]\s*1st$/i.test(ln) || /^1st$/i.test(ln) ||
            /^message$/i.test(ln) || /mutual connection/i.test(ln) || /^connect$/i.test(ln)) continue;
        headline = ln;
        break;
      }
    }
    headline = headline.slice(0, 220);

    let position = headline;
    let company = '';
    const atMatch = headline.match(/^(.+?)\s+(?:at\s+|@\s*)([^|•·]+?)(?:\s*[|•·].*)?$/i);
    if (atMatch) {
      position = atMatch[1].trim();
      company = atMatch[2].trim();
    } else {
      const rawLines = (card.innerText || '').split('\n').map(x => x.trim()).filter(Boolean);
      const curLine = rawLines.find(l => /^Current:/i.test(l)) || '';
      const curMatch = curLine.match(/Current:\s*(.+?)\s+(?:at\s+|@\s*)([^|•·\n]+)/i);
      if (curMatch) {
        position = position || curMatch[1].trim();
        company = curMatch[2].trim();
      }
    }

    out.push({
      profile_url: 'https://www.linkedin.com/in/' + slug + '/',
      name,
      headline,
      position: position.slice(0, 160),
      company: company.slice(0, 120),
    });
  }
  return out;
}"""


class CheckpointPaused(RuntimeError):
    """Raised when LinkedIn requests CAPTCHA or manual security verification."""


class StopRequested(RuntimeError):
    """Raised when user stops the automation task."""


class LinkedInReferralBot:
    def __init__(
        self,
        log_fn: Callable[[str], None] | None = None,
        should_stop_fn: Callable[[], bool] | None = None,
        my_slug: str = "",
    ):
        self.log = log_fn or (lambda msg: print(msg))
        self.should_stop = should_stop_fn or (lambda: False)
        self.my_slug = my_slug

    def _sleep_check(self, seconds: float):
        end = time.time() + max(0.0, seconds)
        while time.time() < end:
            if self.should_stop():
                raise StopRequested("Stop requested by user.")
            time.sleep(min(0.4, max(0.05, end - time.time())))

    def check_safety_gate(self, page):
        if self.should_stop():
            raise StopRequested("Stop requested by user.")
        try:
            url = page.url or ""
            if CHECKPOINT_URL_RE.search(url):
                raise CheckpointPaused(
                    f"LinkedIn security/login gate detected ({url}). Please complete verification manually in the browser window."
                )
            body_head = (page.locator("body").inner_text(timeout=2000) or "")[:1200]
            if CHECKPOINT_TEXT_RE.search(body_head):
                raise CheckpointPaused(
                    "LinkedIn security verification / CAPTCHA screen detected. Please verify manually in the browser and retry."
                )
        except CheckpointPaused:
            raise
        except Exception:
            pass

    # --- Syncing 1st-Degree Connections -----------------------------------

    def sync_all_connections(self, page, max_scan: int = 300) -> list[dict]:
        """Scan Connections page (/mynetwork/invite-connect/connections/) up to max_scan entries."""
        self.log(f"Navigating to LinkedIn 1st-degree Connections page (scan limit: {max_scan})...")
        page.goto(f"{BASE}/mynetwork/invite-connect/connections/", wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
        update_live_view(page)
        self.check_safety_gate(page)

        collected: dict[str, dict] = {}
        stagnant_rounds = 0
        last_count = 0

        for round_idx in range(120):
            if self.should_stop():
                raise StopRequested("Sync stopped by user.")
            self.check_safety_gate(page)

            rows = page.evaluate(CONNECTIONS_PAGE_JS)
            for row in rows:
                collected[row["profile_url"]] = row

            if len(collected) >= max_scan:
                self.log(f"Reached scan limit ({max_scan} connections).")
                break

            if len(collected) == last_count:
                stagnant_rounds += 1
            else:
                stagnant_rounds = 0
                last_count = len(collected)

            if round_idx % 3 == 0:
                self.log(f"Scanned {len(collected)} connections so far...")
                update_live_view(page)

            # Try clicking "Show more results" if LinkedIn renders a pagination button
            more_btn = page.locator("button:has-text('Show more results'):visible, button:has-text('Load more'):visible").first
            if more_btn.count():
                try:
                    more_btn.click(timeout=2000)
                    page.wait_for_timeout(1500)
                except PlaywrightError:
                    pass

            page.evaluate("""() => {
                const cards = document.querySelectorAll('div[componentkey^="ConnectionCard_"], li.mn-connection-card');
                if (cards.length) cards[cards.length - 1].scrollIntoView({block: 'end'});
                window.scrollBy(0, 2200);
            }""")
            page.mouse.wheel(0, random.randint(1800, 2600))
            self._sleep_check(random.uniform(1.4, 2.3))

            if stagnant_rounds >= 5:
                self.log(f"Reached end of scrollable connections list ({len(collected)} loaded).")
                break

        update_live_view(page)
        return list(collected.values())[:max_scan]

    def sync_company_connections(self, page, companies: list[str], max_per_company: int = 30) -> list[dict]:
        """Search LinkedIn 1st-degree connections working at specific companies."""
        all_rows: dict[str, dict] = {}
        for comp in companies:
            comp = comp.strip()
            if not comp:
                continue
            if self.should_stop():
                raise StopRequested("Sync stopped by user.")

            self.log(f"Searching 1st-degree connections at '{comp}'...")
            search_url = (
                f"{BASE}/search/results/people/"
                f"?network=%5B%22F%22%5D&keywords={quote(comp)}&origin=FACETED_SEARCH"
            )
            page.goto(search_url, wait_until="domcontentloaded")
            page.wait_for_timeout(3500)
            update_live_view(page)
            self.check_safety_gate(page)

            comp_found = 0
            for page_num in range(1, 5):
                rows = page.evaluate(FIRST_DEGREE_SEARCH_JS, self.my_slug)
                for r in rows:
                    if not r.get("company"):
                        r["company"] = comp
                    elif comp.lower() not in r["company"].lower() and comp.lower() in r.get("headline", "").lower():
                        r["company"] = comp
                    if r["profile_url"] not in all_rows:
                        comp_found += 1
                    all_rows[r["profile_url"]] = r

                if comp_found >= max_per_company:
                    break

                next_btn = page.locator("button[aria-label='Next']:visible").first
                if next_btn.count() and next_btn.is_enabled():
                    try:
                        next_btn.click(timeout=3000)
                        self._sleep_check(random.uniform(2.5, 4.0))
                        update_live_view(page)
                    except PlaywrightError:
                        break
                else:
                    break

            self.log(f"  Found {comp_found} 1st-degree connections matching '{comp}'.")
            self._sleep_check(random.uniform(1.8, 3.2))

        return list(all_rows.values())

    # --- Closing Overlays & Opening DM Composer ----------------------------

    def _close_open_chats(self, page):
        """Close any lingering bottom-right messaging overlays so every recipient gets a clean composer."""
        close_sel = (
            "button[aria-label*='Close your conversation' i]:visible, "
            "button[data-control-name='overlay.close_conversation_window']:visible, "
            ".msg-overlay-bubble-header button[aria-label*='Close' i]:visible"
        )
        for _ in range(5):
            btns = page.locator(close_sel)
            if not btns.count():
                break
            try:
                btns.last.click(timeout=1500)
                page.wait_for_timeout(300)
            except PlaywrightError:
                break

    def _find_profile_message_button(self, page, full_name: str):
        """Find the Message button in the profile top header card (not sidebar suggestions)."""
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(500)
        h1 = page.locator("main h1").first
        live_name = h1.inner_text().strip() if h1.count() else full_name
        live_name = re.sub(r"\s*\(.*?\)|\s+[•·].*$", "", live_name).strip()

        top = (
            page.locator("main section").filter(has_text=live_name).first
            if live_name
            else page.locator("main section").first
        )
        if not top.count():
            top = page.locator("main").first

        # Direct Message button or link inside profile card
        cands = top.locator("button:visible, a:visible, [role='button']:visible").filter(
            has_text=re.compile(r"^\s*Message\s*$", re.I)
        )
        if cands.count():
            return cands.first, live_name
        labeled = top.locator(
            "[aria-label^='Message ' i]:visible, "
            "[aria-label^='Send a message' i]:visible, "
            "a[href*='/messaging/compose/']:visible"
        )
        if labeled.count():
            return labeled.first, live_name
        return None, live_name

    def _active_composer(self, page):
        """Return active messaging form/overlay container and its contenteditable textbox."""
        box = page.locator(
            "form.msg-form div[role='textbox'][contenteditable='true']:visible, "
            ".msg-overlay-conversation-bubble div[role='textbox'][contenteditable='true']:visible, "
            "div.msg-form__contenteditable[contenteditable='true']:visible, "
            "div[role='textbox'][contenteditable='true']:visible"
        ).last
        box.wait_for(state="visible", timeout=8000)
        form = box.locator("xpath=ancestor::form[1]")
        if form.count():
            return form.first, box
        bubble = box.locator("xpath=ancestor::div[contains(@class,'msg-overlay-conversation-bubble') or contains(@class,'msg-convo-wrapper')][1]")
        if bubble.count():
            return bubble.first, box
        return page.locator("body"), box

    def _is_inmail_upsell(self, page, composer) -> bool:
        """Return True if LinkedIn opened an InMail / Premium prompt instead of a free 1st-degree DM."""
        try:
            subj = page.locator("input[name='subject']:visible, input[placeholder*='Subject' i]:visible")
            if subj.count():
                return True
            text = (composer.inner_text(timeout=1500) or "")
            if re.search(r"(InMail|Upgrade to Premium|InMail credit|Try Premium)", text, re.I):
                return True
            upsell = page.locator("[role='dialog']:visible").filter(
                has_text=re.compile(r"(Upgrade to Premium|InMail credit|Message with Premium)", re.I)
            )
            if upsell.count():
                return True
        except Exception:
            pass
        return False

    def _attach_resume_pdf(self, page, composer, pdf_path: Path) -> tuple[bool, str]:
        """Attach PDF resume inside the active LinkedIn messaging composer."""
        if not pdf_path or not pdf_path.is_file():
            return False, "Resume PDF file missing on disk"

        # Strategy 1: direct hidden file input inside composer (exclude image-only input)
        try:
            file_inputs = composer.locator("input[type='file']")
            for idx in range(file_inputs.count()):
                inp = file_inputs.nth(idx)
                accept = (inp.get_attribute("accept") or "").lower()
                # Skip photo-only picker if there's a document picker or general input
                if accept.startswith("image/") and "pdf" not in accept and "*" not in accept:
                    continue
                inp.set_input_files(str(pdf_path))
                if self._wait_for_attachment(page, composer, pdf_path.name):
                    return True, f"Attached {pdf_path.name}"
        except PlaywrightError:
            pass

        # Strategy 2: click the paperclip / Attach a file button using Playwright's file_chooser interceptor
        attach_btns = composer.locator(
            "button[aria-label*='Attach a file' i]:visible, "
            "button[title*='Attach a file' i]:visible, "
            "button[aria-label*='Attach file' i]:visible, "
            "button[data-control-name*='attachment' i]:visible"
        )
        for idx in range(min(attach_btns.count(), 4)):
            btn = attach_btns.nth(idx)
            try:
                with page.expect_file_chooser(timeout=4000) as fc_info:
                    btn.click(timeout=3000)
                fc_info.value.set_files(str(pdf_path))
                if self._wait_for_attachment(page, composer, pdf_path.name):
                    return True, f"Attached {pdf_path.name}"
            except PlaywrightError:
                continue

        # Strategy 3: any remaining file input in composer (last resort)
        try:
            all_inp = page.locator("form.msg-form input[type='file']")
            if all_inp.count():
                all_inp.last.set_input_files(str(pdf_path))
                if self._wait_for_attachment(page, composer, pdf_path.name):
                    return True, f"Attached {pdf_path.name}"
        except PlaywrightError:
            pass

        return False, "Could not locate LinkedIn DM file attachment control"

    @staticmethod
    def _wait_for_attachment(page, composer, filename: str, timeout_ms: int = 10000) -> bool:
        stem = Path(filename).stem.lower()[:16]
        waited = 0
        while waited < timeout_ms:
            page.wait_for_timeout(500)
            waited += 500
            try:
                text = (composer.inner_text(timeout=1000) or "").lower()
                if filename.lower() in text or stem in text or ".pdf" in text:
                    # Wait a beat for upload bar to finish
                    page.wait_for_timeout(1200)
                    return True
                pill = composer.locator(".msg-form__attachment, [class*='msg-form__attachment'], [class*='attachment-preview']")
                if pill.count():
                    page.wait_for_timeout(1200)
                    return True
            except PlaywrightError:
                pass
        return False

    def _fill_message_box(self, page, box, message: str):
        box.click()
        page.wait_for_timeout(random.randint(350, 750))
        try:
            box.fill("")
        except PlaywrightError:
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
        try:
            # Humanized keystroke cadence rather than 0ms robotic paste
            box.press_sequentially(message, delay=random.randint(12, 26))
        except PlaywrightError:
            try:
                box.fill(message)
            except PlaywrightError:
                page.keyboard.insert_text(message)
        page.wait_for_timeout(random.randint(450, 900))
        # Ensure React/Ember detects content change
        try:
            if not (box.inner_text() or "").strip():
                box.click()
                page.keyboard.insert_text(message)
        except PlaywrightError:
            pass

    def _already_chatted_in_thread(self, composer) -> bool:
        """Check if visible thread already has a sent message mentioning referral/resume."""
        try:
            events = composer.locator(".msg-s-event-listitem, .msg-s-message-list__event")
            count = events.count()
            if count == 0:
                return False
            tail_text = " ".join(
                (events.nth(i).inner_text(timeout=800) or "")
                for i in range(max(0, count - 4), count)
            ).lower()
            return ("referr" in tail_text and "resume" in tail_text) or ".pdf" in tail_text
        except Exception:
            return False

    def send_dm_with_resume(
        self,
        page,
        profile_url: str,
        full_name: str,
        message: str,
        resume_pdf: Path | None,
        mode: str = "auto",
        skip_if_already_chatted: bool = True,
        skip_if_attach_fails: bool = False,
        wait_draft_fn: Callable[[], str] | None = None,
    ) -> tuple[str, bool, str]:
        """Open connection profile -> open 1st-degree DM -> attach resume -> fill message -> send/draft.

        Returns (status, resume_attached, detail_note).
        status in: 'sent' | 'draft' | 'skipped' | 'no_free_dm' | 'failed'
        """
        url = normalize_linkedin_url(profile_url)
        self._close_open_chats(page)

        page.goto(url, wait_until="domcontentloaded")
        self._sleep_check(random.uniform(2.2, 3.8))
        try:
            page.mouse.wheel(0, random.randint(180, 360))
            self._sleep_check(random.uniform(0.6, 1.3))
            page.mouse.wheel(0, -400)
        except PlaywrightError:
            pass
        update_live_view(page)
        self.check_safety_gate(page)

        msg_btn, live_name = self._find_profile_message_button(page, full_name)
        if not msg_btn:
            dump_debug(page, "referral-no-msg-btn")
            return "no_free_dm", False, "Message button not available (may no longer be 1st-degree connection)"

        try:
            msg_btn.click(timeout=5000)
        except PlaywrightError:
            try:
                msg_btn.evaluate("e => e.click()")
            except PlaywrightError as e:
                return "failed", False, f"Could not open Message composer: {str(e)[:120]}"

        page.wait_for_timeout(2000)
        try:
            composer, box = self._active_composer(page)
        except (PWTimeout, PlaywrightError):
            # Check if an InMail modal opened instead
            if page.locator("[role='dialog']:visible").filter(has_text=re.compile(r"InMail|Premium", re.I)).count():
                page.keyboard.press("Escape")
                return "no_free_dm", False, "Skipped: LinkedIn requested Premium InMail instead of free 1st-degree DM"
            dump_debug(page, "referral-no-composer")
            return "failed", False, "DM composer did not appear"

        if self._is_inmail_upsell(page, composer):
            self._close_open_chats(page)
            page.keyboard.press("Escape")
            return "no_free_dm", False, "Skipped: InMail/Premium gate detected (protecting credits)"

        if skip_if_already_chatted and self._already_chatted_in_thread(composer):
            self._close_open_chats(page)
            return "skipped", False, "Skipped: recent referral/resume message already exists in chat thread"

        attached = False
        attach_note = "No resume provided"
        if resume_pdf:
            attached, attach_note = self._attach_resume_pdf(page, composer, resume_pdf)
            if not attached:
                self.log(f"  Attachment note for {live_name or full_name}: {attach_note}")
                if skip_if_attach_fails:
                    self._close_open_chats(page)
                    return "failed", False, f"Aborted send because attachment failed: {attach_note}"

        self._fill_message_box(page, box, message)
        update_live_view(page)

        if mode == "draft":
            self.log(f"  Draft ready for {live_name or full_name} (Resume attached: {attached}). Waiting for your confirmation...")
            decision = wait_draft_fn() if wait_draft_fn else "skip"
            if decision == "send":
                # Click Send in browser OR user already clicked Send manually
                send_btn = composer.locator("button.msg-form__send-button:visible, button[type='submit']:visible").first
                if send_btn.count() and send_btn.is_enabled():
                    try:
                        send_btn.click(timeout=4000)
                        page.wait_for_timeout(2000)
                        self._close_open_chats(page)
                        return "sent", attached, attach_note
                    except PlaywrightError:
                        pass
                self._close_open_chats(page)
                return "sent", attached, "Confirmed by user"
            self._close_open_chats(page)
            return "skipped", attached, "Skipped in draft review"

        # Auto-send mode
        send_btn = composer.locator(
            "button.msg-form__send-button:visible, "
            "button[type='submit']:visible, "
            "button[aria-label='Send']:visible"
        ).first
        if not send_btn.count():
            send_btn = composer.get_by_role("button", name=re.compile(r"^\s*send\s*$", re.I)).filter(visible=True).first

        if not send_btn.count():
            dump_debug(page, "referral-no-send")
            self._close_open_chats(page)
            return "failed", attached, "Send button not found in DM composer"

        for _ in range(10):
            if send_btn.is_enabled():
                break
            page.wait_for_timeout(400)

        if not send_btn.is_enabled():
            # Nudge React editor once
            try:
                box.click()
                page.keyboard.type(" ")
                page.keyboard.press("Backspace")
                page.wait_for_timeout(500)
            except PlaywrightError:
                pass

        if not send_btn.is_enabled():
            dump_debug(page, "referral-send-disabled")
            self._close_open_chats(page)
            return "failed", attached, "Send button remained disabled"

        try:
            send_btn.click(timeout=5000)
        except PlaywrightError:
            send_btn.evaluate("e => e.click()")

        page.wait_for_timeout(2500)
        update_live_view(page)
        self._close_open_chats(page)
        return "sent", attached, attach_note
