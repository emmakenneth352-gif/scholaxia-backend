# Safe Learners Browser Guard (Chrome extension)

Manifest V3 extension for the Safe Learners browser policy.

## What it does

| Category | Rule |
| --- | --- |
| Adult / pornographic | 186 domains blocked, plus host and explicit search-query regexes |
| Social media | 84 domains blocked: social networks, chat apps, dating apps |
| Ads | 110 ad/tracker domains blocked, plus `adservice.google.*` |
| Video sites | 72 streaming / short-video domains blocked (Netflix, Twitch, Vimeo, etc.) |
| YouTube | Allowed only for educational content. Home, feeds, Gaming, Playables, Shorts and YouTube Music are blocked. Searches, videos and playlists need an educational subject, exam or topic. Ads and Shorts shelves are hidden. |

Approved study sites (editable on the options page) are allowed overrides and
are listed on blocked pages, the popup and the study search.

## Files

* `manifest.json` — extension manifest with fixed extension ID (`ldhlkgjahehcdgonejepofgckkcghedp`)
* `policy/policy-data.json` — source policy data (edit this)
* `policy/policy-data.js` — generated copy for JS consumers
* `policy/policy-engine.js` — URL / YouTube classifier used by all pages and scripts
* `rules/*.json` — generated Declarative Net Request rulesets
* `background.js` — service worker, approved-site allow rules, counters
* `content/youtube-guard.js` + `youtube-clean.css` — YouTube guard, result filter and ad skipping
* `blocked/` — blocked pages (`adult`, `social`, `ads`, `video`, `youtube`, `general`)
* `popup/` — popup UI; `options.html` — approved study sites and counters
* `youtube-study.html` — safe YouTube study search page
* `tests/engine-test.html` — policy-engine checks run by the test script

## Load unpacked in Chrome

1. Open `chrome://extensions`.
2. Enable **Developer mode**.
3. Click **Load unpacked** and select this folder.
4. Pin **Safe Learners Browser Guard** and open its popup.

## Rebuild and test

From the repository root (`Scholaxia1-1`):

```bash
.venv/Scripts/python.exe safe-learners/scripts/build_extension_rules.py
.venv/Scripts/python.exe safe-learners/scripts/test_extension.py
```

`test_extension.py` rebuilds the generated files, validates the manifest and
DNR rules, and runs the policy engine tests in headless Chrome.

## Notes

* The extension works on its own and does not lock Windows or change policies.
* Blocked-page counters live in `chrome.storage.local`. The options page can
  clear them.
* For managed Chrome in ACTIVE mode, the extension must be packed as a CRX and
  force-installed through Chrome `ExtensionSettings` policy. That part is not
  wired into the guard yet.
