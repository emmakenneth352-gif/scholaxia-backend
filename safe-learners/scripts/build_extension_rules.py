#!/usr/bin/env python3
"""Build generated assets for the Safe Learners Chrome extension.

Reads extension/policy/policy-data.json and generates:
  * extension/policy/policy-data.js   (policy data for JS consumers)
  * extension/rules/{adult,social,ads,video,youtube}.json  (MV3 DNR rulesets)
  * extension/blocked/{adult,social,ads,video,youtube,general}.html

Run from anywhere:
  .venv/Scripts/python.exe safe-learners/scripts/build_extension_rules.py
"""
from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "extension"
DATA_PATH = ROOT / "policy" / "policy-data.json"
CATEGORY_ORDER = ["adult", "social", "ads", "video"]
RULESET_NAMES = ["adult", "social", "ads", "video", "youtube"]
OTHER_RESOURCE_TYPES = [
    "sub_frame", "stylesheet", "script", "image", "font", "object",
    "xmlhttprequest", "ping", "csp_report", "media", "websocket", "webbundle", "other",
]
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
TERM_RE = re.compile(r"^[a-z0-9*]+( [a-z0-9*]+)*$")


class BuildError(Exception):
    pass


def host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def validate_regex(pattern: str, label: str) -> None:
    if not isinstance(pattern, str) or not pattern:
        raise BuildError(f"{label}: regex must be a non-empty string")
    if len(pattern) > 2000:
        raise BuildError(f"{label}: regex is longer than 2000 characters")
    for bad in ("(?<=", "(?<!", "(?=", "(?!", "\\1", "\\2", "\\3"):
        if bad in pattern:
            raise BuildError(f"{label}: regex uses unsupported RE2 syntax {bad!r}")
    try:
        re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise BuildError(f"{label}: invalid regex: {exc}") from exc


def validate_terms(terms: list[str], label: str) -> None:
    if not isinstance(terms, list) or not terms:
        raise BuildError(f"{label}: must be a non-empty list")
    seen: set[str] = set()
    for term in terms:
        if not isinstance(term, str) or not term:
            raise BuildError(f"{label}: empty or non-string term")
        if not TERM_RE.match(term):
            raise BuildError(f"{label}: term {term!r} is not normalised (lowercase letters, digits, spaces, optional trailing *)")
        if term in seen:
            raise BuildError(f"{label}: duplicate term {term!r}")
        seen.add(term)


def validate_data(data: dict) -> None:
    if not isinstance(data.get("policyVersion"), int) or data["policyVersion"] < 1:
        raise BuildError("policyVersion must be a positive integer")

    categories = data.get("categories")
    if not isinstance(categories, dict) or set(categories) != set(CATEGORY_ORDER):
        raise BuildError(f"categories must be exactly {CATEGORY_ORDER}")

    youtube = data.get("youtube") or {}
    protected = youtube.get("protectedDomains") or []
    if not isinstance(protected, list) or not protected:
        raise BuildError("youtube.protectedDomains must be a non-empty list")
    for domain in protected:
        if not DOMAIN_RE.match(domain):
            raise BuildError(f"youtube.protectedDomains: invalid domain {domain!r}")
    protected_set = set(protected)
    blocked_yt_hosts = set(youtube.get("blockedHosts") or [])
    for host in blocked_yt_hosts:
        if not DOMAIN_RE.match(host):
            raise BuildError(f"youtube.blockedHosts: invalid host {host!r}")
        if host in protected_set:
            raise BuildError(f"youtube.blockedHosts: {host!r} must not be a protected domain")

    seen_domains: dict[str, str] = {}
    for key in CATEGORY_ORDER:
        cat = categories[key]
        if not isinstance(cat.get("title"), str) or not isinstance(cat.get("reason"), str):
            raise BuildError(f"categories.{key}: title and reason are required")
        domains = cat.get("domains") or []
        if not isinstance(domains, list) or not domains:
            raise BuildError(f"categories.{key}.domains must be a non-empty list")
        for domain in domains:
            if not isinstance(domain, str) or not DOMAIN_RE.match(domain):
                raise BuildError(f"categories.{key}: invalid domain {domain!r}")
            if domain in seen_domains:
                raise BuildError(f"domain {domain!r} appears in both {seen_domains[domain]} and {key}")
            seen_domains[domain] = key
            if domain in blocked_yt_hosts:
                continue
            for kept in protected:
                if host_matches(domain, kept) or host_matches(kept, domain):
                    raise BuildError(f"categories.{key}: {domain!r} overlaps protected YouTube domain {kept!r}")
        regexes = cat.get("urlRegexes") or []
        if not isinstance(regexes, list):
            raise BuildError(f"categories.{key}.urlRegexes must be a list")
        for idx, pattern in enumerate(regexes):
            validate_regex(pattern, f"categories.{key}.urlRegexes[{idx}]")

    blocked_paths = youtube.get("blockedPathRegexes") or []
    if not isinstance(blocked_paths, list):
        raise BuildError("youtube.blockedPathRegexes must be a list")
    for idx, entry in enumerate(blocked_paths):
        if entry.get("action") not in {"study_search", "block"}:
            raise BuildError(f"youtube.blockedPathRegexes[{idx}]: action must be study_search or block")
        validate_regex(entry.get("pattern", ""), f"youtube.blockedPathRegexes[{idx}]")

    policy = data.get("youtubePolicy") or {}
    validate_terms(policy.get("alwaysBlockedTerms") or [], "youtubePolicy.alwaysBlockedTerms")
    validate_terms(policy.get("educationalTerms") or [], "youtubePolicy.educationalTerms")
    validate_terms(policy.get("educationalChannels") or [], "youtubePolicy.educationalChannels")
    overlap = set(policy["alwaysBlockedTerms"]) & set(policy["educationalTerms"])
    if overlap:
        raise BuildError(f"terms appear as both always blocked and educational: {sorted(overlap)}")

    allowed = data.get("allowedSites") or []
    if not isinstance(allowed, list):
        raise BuildError("allowedSites must be a list")
    seen_allowed: set[str] = set()
    for domain in allowed:
        if not isinstance(domain, str) or not DOMAIN_RE.match(domain):
            raise BuildError(f"allowedSites: invalid domain {domain!r}")
        if domain in seen_allowed:
            raise BuildError(f"allowedSites: duplicate domain {domain!r}")
        seen_allowed.add(domain)


def chunked(items: list[str], size: int) -> list[list[str]]:
    return [items[i:i + size] for i in range(0, len(items), size)]


def build_rulesets(data: dict) -> dict[str, list[dict]]:
    rulesets: dict[str, list[dict]] = {name: [] for name in RULESET_NAMES}
    next_id = 1

    def add(ruleset: str, action: dict, condition: dict, priority: int = 1) -> None:
        nonlocal next_id
        rulesets[ruleset].append({
            "id": next_id,
            "priority": priority,
            "action": action,
            "condition": condition,
        })
        next_id += 1

    for key in CATEGORY_ORDER:
        cat = data["categories"][key]
        for group in chunked(cat["domains"], 100):
            add(
                key,
                {"type": "redirect", "redirect": {"extensionPath": f"/blocked/{key}.html"}},
                {"requestDomains": group, "resourceTypes": ["main_frame"]},
            )
            add(
                key,
                {"type": "block"},
                {"requestDomains": group, "resourceTypes": OTHER_RESOURCE_TYPES},
            )
        for pattern in cat.get("urlRegexes") or []:
            add(
                key,
                {"type": "redirect", "redirect": {"extensionPath": f"/blocked/{key}.html"}},
                {"regexFilter": pattern, "resourceTypes": ["main_frame"]},
            )
            add(
                key,
                {"type": "block"},
                {"regexFilter": pattern, "resourceTypes": OTHER_RESOURCE_TYPES},
            )

    youtube = data["youtube"]
    for host in youtube.get("blockedHosts") or []:
        add(
            "youtube",
            {"type": "redirect", "redirect": {"extensionPath": "/blocked/youtube.html"}},
            {"requestDomains": [host], "resourceTypes": ["main_frame"]},
        )
        add(
            "youtube",
            {"type": "block"},
            {"requestDomains": [host], "resourceTypes": OTHER_RESOURCE_TYPES},
        )
    for entry in youtube.get("blockedPathRegexes") or []:
        target = "/youtube-study.html" if entry["action"] == "study_search" else "/blocked/youtube.html"
        add(
            "youtube",
            {"type": "redirect", "redirect": {"extensionPath": target}},
            {"regexFilter": entry["pattern"], "resourceTypes": ["main_frame"]},
            priority=5,
        )
    return rulesets


def blocked_page_html(category: str, meta: dict, show_search: bool) -> str:
    title = html.escape(meta.get("title") or "Blocked by school policy")
    reason = html.escape(meta.get("reason") or "This website is blocked on this school computer.")
    short = html.escape(meta.get("shortTitle") or "School policy")
    search_box = ""
    if show_search:
        search_box = """
      <div class="search-box" id="studySearchBox">
        <form id="blockSearchForm" class="search-form" autocomplete="off">
          <input id="blockQueryInput" type="search" maxlength="180" placeholder="Search an educational topic: algebra tutorial, photosynthesis lesson..." />
          <button type="submit">Find educational videos</button>
        </form>
        <div class="error" id="blockError" role="alert" hidden></div>
      </div>"""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title} — Safe Learners</title>
  <link rel="stylesheet" href="blocked.css" />
</head>
<body data-category="{category}">
  <main class="shell">
    <header class="top">
      <div class="brand">
        <div class="brand-mark">SL</div>
        <div><strong>Safe Learners</strong><span>Protected study browser</span></div>
      </div>
      <span class="badge"><span class="dot"></span>School policy</span>
    </header>
    <section class="card">
      <div class="shield" aria-hidden="true">!</div>
      <p class="kicker" id="catLabel">{short}</p>
      <h1 id="blockTitle">{title}</h1>
      <p class="reason" id="blockReason">{reason}</p>{search_box}
      <div class="actions">
        <button type="button" class="primary" id="backBtn">Back to study</button>
        <a class="secondary" href="../youtube-study.html">YouTube Study Search</a>
      </div>
      <section class="sites">
        <h2>Approved study sites</h2>
        <div class="chips" id="siteList"></div>
      </section>
      <p class="foot">Safe Learners Browser Guard blocks social media, adult sites, ads and video streaming. YouTube is limited to educational content.</p>
    </section>
  </main>
  <script src="../policy/policy-data.js"></script>
  <script src="../policy/policy-engine.js"></script>
  <script src="blocked.js"></script>
</body>
</html>
"""


def write_outputs(data: dict) -> dict[str, list[dict]]:
    validate_data(data)
    rulesets = build_rulesets(data)

    (ROOT / "policy").mkdir(parents=True, exist_ok=True)
    policy_js = (
        "/* Generated from policy/policy-data.json by safe-learners/scripts/build_extension_rules.py. Do not edit by hand. */\n"
        "var SL_POLICY_DATA = "
        + json.dumps(data, ensure_ascii=False, indent=2)
        + ";\nif (typeof self !== 'undefined') { self.SL_POLICY_DATA = SL_POLICY_DATA; }\n"
    )
    (ROOT / "policy" / "policy-data.js").write_text(policy_js, encoding="utf-8")

    (ROOT / "rules").mkdir(parents=True, exist_ok=True)
    for name in RULESET_NAMES:
        (ROOT / "rules" / f"{name}.json").write_text(
            json.dumps(rulesets[name], ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    (ROOT / "blocked").mkdir(parents=True, exist_ok=True)
    for key in CATEGORY_ORDER:
        page = blocked_page_html(key, data["categories"][key], show_search=False)
        (ROOT / "blocked" / f"{key}.html").write_text(page, encoding="utf-8")
    yt_page = blocked_page_html("youtube", data["youtube"]["category"], show_search=True)
    (ROOT / "blocked" / "youtube.html").write_text(yt_page, encoding="utf-8")
    general = {
        "title": "This website is blocked",
        "shortTitle": "School policy",
        "reason": "This website is not allowed on this school computer. Go back to your study work.",
    }
    (ROOT / "blocked" / "general.html").write_text(
        blocked_page_html("general", general, show_search=False), encoding="utf-8"
    )
    return rulesets


def main() -> int:
    try:
        data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        rulesets = write_outputs(data)
    except (OSError, json.JSONDecodeError, BuildError) as exc:
        print(f"BUILD FAILED: {exc}", file=sys.stderr)
        return 1
    total = sum(len(rules) for rules in rulesets.values())
    print(f"Built Chrome extension assets: {total} static rules total.")
    for name in RULESET_NAMES:
        print(f"  rules/{name}.json: {len(rulesets[name])} rule(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
