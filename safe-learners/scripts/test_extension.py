#!/usr/bin/env python3
"""Tests for the Safe Learners Chrome extension.

Checks:
  1. Rebuild generated rules/pages from policy-data.json.
  2. Manifest, referenced files, and MV3 declarativeNetRequest rule schema.
  3. Category lists, regex safety, protected YouTube domains, and sample URL matching.
  4. The shared JS policy engine in real Chrome (headless) via tests/engine-test.html.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "extension"
SCRIPTS = ROOT / "scripts"
DATA_PATH = EXT / "policy" / "policy-data.json"
MANIFEST_PATH = EXT / "manifest.json"
RULESET_NAMES = ["adult", "social", "ads", "video", "youtube"]
CATEGORY_ORDER = ["adult", "social", "ads", "video"]
ALLOWED_ACTIONS = {"block", "redirect", "allow", "allowAllRequests", "modifyHeaders", "upgradeScheme"}
ALLOWED_RESOURCE_TYPES = {
    "main_frame", "sub_frame", "stylesheet", "script", "image", "font", "object",
    "xmlhttprequest", "ping", "csp_report", "media", "websocket", "webbundle",
    "other", "webtransport",
}

failures: list[str] = []
checks = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global checks
    checks += 1
    if not condition:
        failures.append(name + (f": {detail}" if detail else ""))
        print(f"FAIL: {name}" + (f" ({detail})" if detail else ""))


def host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def find_chrome() -> Path | None:
    candidates = [
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path.home() / "AppData/Local/Google/Chrome/Application/chrome.exe",
    ]
    which = shutil.which("chrome") or shutil.which("google-chrome") or shutil.which("chromium")
    if which:
        candidates.insert(0, Path(which))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def test_build() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "build_extension_rules.py")],
        capture_output=True, text=True, cwd=str(ROOT),
    )
    check("build_extension_rules exits 0", result.returncode == 0, (result.stderr or result.stdout).strip()[:400])
    if result.returncode == 0:
        print(result.stdout.strip())


def test_manifest_files() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    check("manifest v3", manifest.get("manifest_version") == 3)
    check("manifest name", manifest.get("name") == "Safe Learners Browser Guard")
    check("manifest background service worker", manifest.get("background", {}).get("service_worker") == "background.js")
    check("manifest action popup", manifest.get("action", {}).get("default_popup") == "popup/popup.html")
    check("manifest options page", manifest.get("options_page") == "options.html")
    for perm in ("declarativeNetRequest", "storage", "tabs"):
        check(f"permission {perm}", perm in manifest.get("permissions", []))
    check("host permission all_urls", "<all_urls>" in manifest.get("host_permissions", []))
    for size in ("16", "32", "48", "128"):
        icon = manifest.get("icons", {}).get(size)
        check(f"icon {size} exists", bool(icon) and (EXT / icon).is_file())
        check(f"action icon {size} exists", bool(manifest.get("action", {}).get("default_icon", {}).get(size)))
    for script in manifest.get("content_scripts", []):
        for path in script.get("js", []) + script.get("css", []):
            check(f"content script file {path}", (EXT / path).is_file())
        check("content script runs at document_start", script.get("run_at") == "document_start")
        check("content script top frame only", script.get("all_frames") is False)
        check("content script matches youtube", any("youtube.com" in m for m in script.get("matches", [])))
    resources = manifest.get("declarative_net_request", {}).get("rule_resources", [])
    check("5 rule resources", len(resources) == 5)
    for res in resources:
        check(f"ruleset id {res.get('id')}", res.get("id") in RULESET_NAMES)
        check(f"ruleset path {res.get('path')} exists", (EXT / res.get("path", "")).is_file())
        check(f"ruleset {res.get('id')} enabled", res.get("enabled") is True)
    check("ruleset ids match generated files", sorted(r["id"] for r in resources) == sorted(RULESET_NAMES))
    for rel in (
        "background.js", "popup/popup.html", "popup/popup.css", "popup/popup.js",
        "options.html", "options.css", "options.js",
        "youtube-study.html", "youtube-study.css", "youtube-study.js",
        "policy/policy-data.json", "policy/policy-data.js", "policy/policy-engine.js",
        "blocked/blocked.css", "blocked/blocked.js", "blocked/general.html",
        "tests/engine-test.html",
    ):
        check(f"file exists: {rel}", (EXT / rel).is_file())
    for cat in CATEGORY_ORDER + ["youtube", "general"]:
        check(f"blocked page {cat}.html exists", (EXT / "blocked" / f"{cat}.html").is_file())
    for js_file in (
        "background.js", "popup/popup.js", "options.js", "youtube-study.js",
        "content/youtube-guard.js", "policy/policy-engine.js", "blocked/blocked.js",
    ):
        text = (EXT / js_file).read_text(encoding="utf-8")
        check(f"{js_file} non-empty", len(text) > 200)
        check(f"{js_file} has no merge markers", "<<<<<<<" not in text and ">>>>>>>" not in text)


def test_policy_data() -> None:
    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    check("policy version 1", data.get("policyVersion") == 1)
    check("categories exact", set(data.get("categories", {})) == set(CATEGORY_ORDER))
    protected = data["youtube"]["protectedDomains"]
    blocked_yt_hosts = set(data["youtube"]["blockedHosts"])
    check("music.youtube.com is the blocked YouTube host", blocked_yt_hosts == {"music.youtube.com"})
    seen: dict[str, str] = {}
    for key in CATEGORY_ORDER:
        cat = data["categories"][key]
        print(f"  {key}: {len(cat['domains'])} domains, {len(cat.get('urlRegexes', []))} regex(es)")
        for domain in cat["domains"]:
            check(f"domain {domain} unique", domain not in seen, f"also in {seen.get(domain)}")
            seen[domain] = key
            if domain not in blocked_yt_hosts:
                for keep in protected:
                    check(
                        f"{domain} does not overlap protected {keep}",
                        not (host_matches(domain, keep) or host_matches(keep, domain)),
                    )
        for idx, pattern in enumerate(cat.get("urlRegexes") or []):
            check(f"{key} regex {idx} compiles", bool(re.compile(pattern, re.IGNORECASE)))
    expected = {
        "pornhub.com": "adult", "xnxx.com": "adult", "onlyfans.com": "adult",
        "facebook.com": "social", "instagram.com": "social", "x.com": "social", "tiktok.com": "social", "discord.com": "social",
        "doubleclick.net": "ads", "googlesyndication.com": "ads", "taboola.com": "ads",
        "netflix.com": "video", "twitch.tv": "video", "vimeo.com": "video", "dailymotion.com": "video",
    }
    for domain, cat in expected.items():
        check(f"{domain} in {cat}", seen.get(domain) == cat, f"was {seen.get(domain)}")
    for keep in ("youtube.com", "youtu.be", "googlevideo.com", "ytimg.com"):
        check(f"{keep} not in blocked category domains", keep not in seen)
    allowed = data.get("allowedSites") or []
    check("allowedSites non-empty", len(allowed) >= 4)
    check("khanacademy.org allowed", "khanacademy.org" in allowed)
    policy = data["youtubePolicy"]
    for list_name in ("alwaysBlockedTerms", "educationalTerms", "educationalChannels"):
        terms = policy[list_name]
        check(f"{list_name} unique", len(terms) == len(set(terms)))
        check(f"{list_name} lowercase", all(t == t.lower() for t in terms))
    check("no term in both blocked and educational", not (set(policy["alwaysBlockedTerms"]) & set(policy["educationalTerms"])))
    for term in ("shorts", "tiktok", "prank*", "porn*", "math", "photosynthesis", "waec", "jamb", "programming"):
        check(f"term {term} present in youtube policy", term in policy["alwaysBlockedTerms"] or term in policy["educationalTerms"] or term in policy["educationalChannels"] or any(term in t for t in policy["educationalTerms"]))


def regex_matches(pattern: str, url: str) -> bool:
    return bool(re.search(pattern, url, re.IGNORECASE))


def test_rules() -> None:
    rulesets: dict[str, list[dict]] = {}
    all_ids: set[int] = set()
    for name in RULESET_NAMES:
        rules = json.loads((EXT / "rules" / f"{name}.json").read_text(encoding="utf-8"))
        rulesets[name] = rules
        check(f"ruleset {name} is non-empty", isinstance(rules, list) and len(rules) > 0)
        for rule in rules:
            rid = rule.get("id")
            check(f"{name} rule id {rid} unique globally", isinstance(rid, int) and rid not in all_ids)
            all_ids.add(rid)
            check(f"{name} rule {rid} priority int", isinstance(rule.get("priority"), int))
            action = rule.get("action", {})
            check(f"{name} rule {rid} action valid", action.get("type") in ALLOWED_ACTIONS)
            condition = rule.get("condition", {})
            check(f"{name} rule {rid} has condition", bool(condition))
            rtypes = condition.get("resourceTypes", [])
            check(f"{name} rule {rid} resource types valid", bool(rtypes) and all(rt in ALLOWED_RESOURCE_TYPES for rt in rtypes))
            if action.get("type") == "redirect":
                ext_path = action.get("redirect", {}).get("extensionPath", "")
                check(f"{name} rule {rid} redirect path absolute", ext_path.startswith("/"))
                target = EXT / ext_path.lstrip("/")
                check(f"{name} rule {rid} redirect target exists", target.is_file(), ext_path)
            if "regexFilter" in condition:
                pattern = condition["regexFilter"]
                check(f"{name} rule {rid} regex length <= 2000", len(pattern) <= 2000)
                check(f"{name} rule {rid} regex compiles", bool(re.compile(pattern, re.IGNORECASE)))
                for bad in ("(?<=", "(?<!", "(?=", "(?!", "\\1"):
                    check(f"{name} rule {rid} regex RE2-safe", bad not in pattern, bad)
            if "requestDomains" in condition:
                domains = condition["requestDomains"]
                check(f"{name} rule {rid} domains non-empty", isinstance(domains, list) and len(domains) > 0)
                check(f"{name} rule {rid} <= 1000 domains", len(domains) <= 1000)
    check("total static rules under 30000", len(all_ids) < 30000)

    def category_domains(cat: str) -> set[str]:
        result: set[str] = set()
        for rule in rulesets[cat]:
            result.update(rule.get("condition", {}).get("requestDomains", []))
        return result

    def category_regexes(cat: str) -> list[str]:
        return [r["condition"]["regexFilter"] for r in rulesets[cat] if "regexFilter" in r["condition"]]

    for cat in CATEGORY_ORDER:
        domains = category_domains(cat)
        for domain in domains:
            for keep in ("youtube.com", "youtu.be", "googlevideo.com", "ytimg.com"):
                check(f"{cat} rules do not block {keep}", not host_matches(keep, domain) or keep == "youtube.com" and domain == "youtube.com")
        for pattern in category_regexes(cat):
            for url in (
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "https://www.youtube.com/results?search_query=algebra+tutorial",
                "https://youtu.be/dQw4w9WgXcQ",
                "https://rr1---sn.googlevideo.com/videoplayback?id=1",
            ):
                check(f"{cat} regex does not hit {url}", not regex_matches(pattern, url), pattern)
            for url in (
                "https://www.khanacademy.org/math/algebra",
                "https://en.wikipedia.org/wiki/Photosynthesis",
                "https://www.desmos.com/calculator",
                "https://www.openstax.org/",
            ):
                check(f"{cat} regex does not hit approved {url}", not regex_matches(pattern, url), pattern)

    def yt_rules_match(url: str) -> list[dict]:
        matched = []
        for rule in rulesets["youtube"]:
            cond = rule.get("condition", {})
            if "requestDomains" in cond:
                host = re.sub(r"^https?://([^/]+).*$", r"\1", url).split(":")[0].lower()
                if any(host_matches(host, d) for d in cond["requestDomains"]):
                    matched.append(rule)
            elif "regexFilter" in cond and regex_matches(cond["regexFilter"], url):
                matched.append(rule)
        return matched

    def target_for(url: str) -> str | None:
        for rule in yt_rules_match(url):
            if rule.get("action", {}).get("type") == "redirect":
                return rule["action"]["redirect"]["extensionPath"]
        return None

    check("youtube home -> study search page", target_for("https://www.youtube.com/") == "/youtube-study.html")
    check("youtube home with query -> study search page", target_for("https://youtube.com/?app=desktop") == "/youtube-study.html")
    check("youtube shorts -> blocked page", target_for("https://www.youtube.com/shorts/abc123") == "/blocked/youtube.html")
    check("youtube shorts root -> blocked page", target_for("https://www.youtube.com/shorts") == "/blocked/youtube.html")
    check("youtube feed trending -> blocked page", target_for("https://www.youtube.com/feed/trending") == "/blocked/youtube.html")
    check("youtube subscriptions feed -> blocked page", target_for("https://www.youtube.com/feed/subscriptions") == "/blocked/youtube.html")
    check("youtube gaming -> blocked page", target_for("https://www.youtube.com/gaming") == "/blocked/youtube.html")
    check("youtube playables -> blocked page", target_for("https://www.youtube.com/playables") == "/blocked/youtube.html")
    check("youtube music host -> blocked page", target_for("https://music.youtube.com/") == "/blocked/youtube.html")
    check("youtube watch is not redirected by DNR", target_for("https://www.youtube.com/watch?v=abc123") is None)
    check("youtube search results are not redirected by DNR", target_for("https://www.youtube.com/results?search_query=algebra+tutorial") is None)
    check("youtube channel is not redirected by DNR", target_for("https://www.youtube.com/@KhanAcademy") is None)
    check("youtu.be is not redirected by DNR", target_for("https://youtu.be/abc123") is None)
    # Regex URL samples for category rules
    adult_patterns = category_regexes("adult")
    check("adult regex blocks pornhub and xnxx hosts", all(any(regex_matches(p, u) for p in adult_patterns) for u in ("https://www.pornhub.com/", "https://xnxx.com/", "https://xhamster.desi/")))
    check("adult regex blocks explicit search queries", all(any(regex_matches(p, u) for p in adult_patterns) for u in ("https://www.google.com/search?q=porn", "https://www.bing.com/search?q=nudes")))
    check("adult regex allows safe queries", all(not any(regex_matches(p, u) for p in adult_patterns) for u in ("https://www.google.com/search?q=algebra", "https://www.google.com/search?q=photosynthesis", "https://www.google.com/search?q=essex")))
    check("adult regex allows approved wikipedia article", not any(regex_matches(p, "https://en.wikipedia.org/wiki/Pornography") for p in adult_patterns))


def test_engine_in_chrome() -> None:
    chrome = find_chrome()
    check("Chrome executable found", chrome is not None)
    if chrome is None:
        return
    page = (EXT / "tests" / "engine-test.html").resolve()
    with tempfile.TemporaryDirectory(prefix="sl-chrome-ext-test-") as profile:
        cmd = [
            str(chrome),
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--allow-file-access-from-files",
            "--user-data-dir=" + profile,
            "--virtual-time-budget=3000",
            "--dump-dom",
            page.as_uri(),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        dom = result.stdout or ""
        pre_match = re.search(r'<pre id="sl-test-results">(.*?)</pre>', dom, re.DOTALL)
        check("headless Chrome produced test results", pre_match is not None, (result.stderr or "")[-300:])
        pre_text = pre_match.group(1) if pre_match else ""
        check("engine tests passed (FAIL: 0)", "FAIL: 0" in pre_text, pre_text[-1200:] or (result.stderr or "")[-500:])
        match = re.search(r"PASS: (\d+) FAIL: (\d+)", pre_text)
        if match:
            print(f"  Chrome engine tests: PASS={match.group(1)} FAIL={match.group(2)}")
        for fail_line in re.findall(r"^(FAIL .*)$", pre_text, re.MULTILINE):
            print("  " + fail_line)


def main() -> int:
    print("== Build ==")
    test_build()
    print("== Manifest and files ==")
    test_manifest_files()
    print("== Policy data ==")
    test_policy_data()
    print("== DNR rules ==")
    test_rules()
    print("== Policy engine in Chrome ==")
    test_engine_in_chrome()
    print()
    if failures:
        print(f"FAILED: {len(failures)} of {checks} checks")
        for failure in failures[:40]:
            print("  - " + failure)
        return 1
    print(f"ALL EXTENSION CHECKS PASSED ({checks} checks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
