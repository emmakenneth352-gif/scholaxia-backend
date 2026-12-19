/* Safe Learners Browser Guard - MV3 service worker. */
'use strict';

importScripts('policy/policy-data.js', 'policy/policy-engine.js');

var ALL_RESOURCE_TYPES = [
  'main_frame', 'sub_frame', 'stylesheet', 'script', 'image', 'font', 'object',
  'xmlhttprequest', 'ping', 'csp_report', 'media', 'websocket', 'webbundle', 'other'
];
var DYNAMIC_RULE_ID_START = 100001;
var DEFAULT_ALLOWED = (SLPolicyEngine.data.allowedSites || []).slice();
var EMPTY_STATS = { total: 0, byCategory: { social: 0, adult: 0, ads: 0, video: 0, youtube: 0 } };
var recentDedupe = {};
var initPromise = null;

function defaultStats() {
  return { total: 0, byCategory: { social: 0, adult: 0, ads: 0, video: 0, youtube: 0 } };
}

async function ensureDefaults() {
  var stored = await chrome.storage.local.get({ allowedSites: null, stats: null, recentBlocked: null });
  var patch = {};
  if (!Array.isArray(stored.allowedSites)) patch.allowedSites = DEFAULT_ALLOWED.slice();
  if (!stored.stats || typeof stored.stats !== 'object') patch.stats = defaultStats();
  if (!Array.isArray(stored.recentBlocked)) patch.recentBlocked = [];
  if (Object.keys(patch).length) await chrome.storage.local.set(patch);
  return Object.assign({}, stored, patch);
}

var rulesQueue = Promise.resolve();

function applyAllowlistRules(sites) {
  // Serialize updates so two startup paths cannot add the same rule IDs twice.
  var run = function () { return applyAllowlistRulesNow(sites); };
  rulesQueue = rulesQueue.then(run, run);
  return rulesQueue;
}

async function applyAllowlistRulesNow(sites) {
  var clean = SLPolicyEngine.normalizeDomainList(sites || []).domains;
  var desired = clean.map(function (domain, index) {
    return {
      id: DYNAMIC_RULE_ID_START + index,
      priority: 1000,
      action: { type: 'allow' },
      condition: { requestDomains: [domain], resourceTypes: ALL_RESOURCE_TYPES }
    };
  });
  var existing = await chrome.declarativeNetRequest.getDynamicRules();
  var same = existing.length === desired.length && existing.every(function (rule, index) {
    var want = desired[index];
    return rule.id === want.id &&
      rule.priority === 1000 &&
      rule.action && rule.action.type === 'allow' &&
      rule.condition && Array.isArray(rule.condition.requestDomains) &&
      rule.condition.requestDomains.length === 1 &&
      rule.condition.requestDomains[0] === want.condition.requestDomains[0];
  });
  if (!same) {
    await chrome.declarativeNetRequest.updateDynamicRules({
      removeRuleIds: existing.map(function (rule) { return rule.id; }),
      addRules: desired
    });
  }
  return clean;
}

async function init() {
  var state = await ensureDefaults();
  await applyAllowlistRules(state.allowedSites || []);
  return state;
}

function ready() {
  if (!initPromise) initPromise = init();
  return initPromise;
}

function cleanText(value, max) {
  return String(value == null ? '' : value).replace(/\s+/g, ' ').trim().slice(0, max || 200);
}

async function logBlocked(category, detail) {
  category = cleanText(category || 'general', 32) || 'general';
  detail = detail || {};
  var dedupeKey = category + '|' + cleanText(detail.host || detail.query || detail.url || detail.title || 'page', 180);
  var now = Date.now();
  if (recentDedupe[dedupeKey] && now - recentDedupe[dedupeKey] < 2500) return;
  recentDedupe[dedupeKey] = now;
  var keys = Object.keys(recentDedupe);
  if (keys.length > 300) {
    for (var i = 0; i < keys.length; i++) {
      if (now - recentDedupe[keys[i]] > 15000) delete recentDedupe[keys[i]];
    }
  }
  var stored = await chrome.storage.local.get({ stats: null, recentBlocked: [] });
  var stats = stored.stats && typeof stored.stats === 'object' ? stored.stats : defaultStats();
  stats.byCategory = stats.byCategory || {};
  stats.total = (stats.total || 0) + 1;
  stats.byCategory[category] = (stats.byCategory[category] || 0) + 1;
  var entry = { category: category, at: now };
  if (detail.host) entry.host = cleanText(detail.host, 120);
  if (detail.url) entry.url = cleanText(detail.url, 300);
  if (detail.query) entry.query = cleanText(detail.query, 180);
  if (detail.title) entry.title = cleanText(detail.title, 180);
  if (detail.reason) entry.reason = cleanText(detail.reason, 60);
  var recent = Array.isArray(stored.recentBlocked) ? stored.recentBlocked : [];
  recent.unshift(entry);
  await chrome.storage.local.set({ stats: stats, recentBlocked: recent.slice(0, 50) });
}

chrome.runtime.onInstalled.addListener(function () {
  ready().catch(function (error) { console.warn('Safe Learners init failed', error); });
});

chrome.runtime.onStartup.addListener(function () {
  ready().catch(function (error) { console.warn('Safe Learners init failed', error); });
});

chrome.runtime.onMessage.addListener(function (message, sender, sendResponse) {
  if (!message || typeof message.type !== 'string') return undefined;

  if (message.type === 'sl:state') {
    ready().then(function () {
      return chrome.storage.local.get({ allowedSites: [], stats: null, recentBlocked: [] });
    }).then(function (stored) {
      sendResponse({
        ok: true,
        allowedSites: stored.allowedSites || [],
        stats: stored.stats || defaultStats(),
        recentBlocked: stored.recentBlocked || [],
        defaultAllowedSites: DEFAULT_ALLOWED,
        policyVersion: SLPolicyEngine.data.policyVersion || 1,
        protectedCategories: {
          adult: SLPolicyEngine.data.categories.adult.shortTitle,
          social: SLPolicyEngine.data.categories.social.shortTitle,
          ads: SLPolicyEngine.data.categories.ads.shortTitle,
          video: SLPolicyEngine.data.categories.video.shortTitle,
          youtube: SLPolicyEngine.data.youtube.category.shortTitle
        }
      });
    }).catch(function (error) {
      sendResponse({ ok: false, error: String(error && error.message || error) });
    });
    return true;
  }

  if (message.type === 'sl:reportBlocked') {
    var detail = message.detail && typeof message.detail === 'object' ? message.detail : {};
    logBlocked(message.category || 'general', detail).then(function () {
      sendResponse({ ok: true });
    }).catch(function (error) {
      sendResponse({ ok: false, error: String(error && error.message || error) });
    });
    return true;
  }

  if (message.type === 'sl:setAllowedSites') {
    var parsed = SLPolicyEngine.normalizeDomainList(message.sites || []);
    var clean = parsed.domains;
    chrome.storage.local.set({ allowedSites: clean }).then(function () {
      return applyAllowlistRules(clean);
    }).then(function () {
      sendResponse({ ok: true, allowedSites: clean, invalid: parsed.invalid });
    }).catch(function (error) {
      sendResponse({ ok: false, error: String(error && error.message || error) });
    });
    return true;
  }

  if (message.type === 'sl:resetAllowedSites') {
    var defaults = DEFAULT_ALLOWED.slice();
    chrome.storage.local.set({ allowedSites: defaults }).then(function () {
      return applyAllowlistRules(defaults);
    }).then(function () {
      sendResponse({ ok: true, allowedSites: defaults });
    }).catch(function (error) {
      sendResponse({ ok: false, error: String(error && error.message || error) });
    });
    return true;
  }

  if (message.type === 'sl:resetStats') {
    chrome.storage.local.set({ stats: defaultStats(), recentBlocked: [] }).then(function () {
      sendResponse({ ok: true });
    }).catch(function (error) {
      sendResponse({ ok: false, error: String(error && error.message || error) });
    });
    return true;
  }

  return undefined;
});

ready().catch(function (error) { console.warn('Safe Learners worker init failed', error); });
